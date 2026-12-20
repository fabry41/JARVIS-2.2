"""
Endpoint dei tool agentici (Fase 5, Blocco 5.1): policy, allowlist, kill switch, chiamata diretta e audit.

Tutti protetti da JWT. Le modifiche alla policy sono registrate in `tool_audit.log` come eventi `policy.*`.
`POST /tools/call` passa dallo stesso esecutore che userà l'agente: stessi controlli, stesso audit.

Blocco 5.2: stato del terminale sandboxato, approvazioni umane (`/tools/approvals`) e pulizia della cartella di lavoro.
Blocco 5.3: stato e aggiornamento del catalogo dei tool esterni (MCP di OmniRoute). Nessun endpoint, a parte
`POST /tools/external/refresh` e `POST /tools/call`, contatta la rete.
Fase 8, Blocco 8.2: `POST /host/selftest` esegue 4 comandi fissi sull'host (stesso kill switch, audit prima di agire); chiudere il kill switch interrompe i comandi in corso.
Fase 8, Blocco 8.1: stato e verifica del collegamento SSH verso l'host Windows (`/tools/host/*`). `GET /host/status`
non si autentica e non apre sessioni; `POST /host/check` si connette davvero (senza comandi) ed è fermato dal kill switch.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import get_settings
from app.core.dependencies import require_auth
from app.services.approvals import ApprovalError
from app.services.host_bridge import CONFIG_ERRORS, REQUEST_ERRORS, HostBridgeError
from app.services.local_tools import ToolRuntime, get_tool_runtime
from app.services import path_map
from app.services.mcp_client import McpError
from app.services.sandbox import SandboxError
from app.services.tool_audit import AuditWriteError
from app.services.tool_policy import KILL_SWITCH_NAMES, PolicyError

router = APIRouter(prefix="/tools", tags=["Tool agentici"])


class KillSwitchUpdate(BaseModel):
    """`true` = categoria BLOCCATA. I campi omessi restano invariati."""

    model_config = ConfigDict(extra="forbid")

    terminal: bool | None = None
    filesystem: bool | None = None
    external: bool | None = None
    knowledge: bool | None = None
    host_terminal: bool | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> "KillSwitchUpdate":
        if all(getattr(self, name) is None for name in KILL_SWITCH_NAMES):
            raise ValueError(f"Indica almeno uno tra: {', '.join(KILL_SWITCH_NAMES)}.")
        return self


class AllowlistAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=4096)


class ToolCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    chat_id: str | None = Field(default=None, max_length=64)


class ApprovalDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approve: bool
    note: str | None = Field(default=None, max_length=500)
    # «once» = solo questa volta; «chat» = anche i comandi dello stesso tipo, per tutta la chat (terminale host,
    # solo se la richiesta lo offre: vedi `details.remember_kind`).
    scope: Literal["once", "chat"] = "once"


def _policy_view(runtime: ToolRuntime) -> dict[str, Any]:
    snap = runtime.policy.snapshot()
    pmap = get_settings().WORKSPACE_PATH_MAP
    for root in snap.get("allowlist", []):  # percorso come lo vede il PC, se c'è una mappa (WORKSPACE_PATH_MAP)
        if isinstance(root, dict) and root.get("path"):
            root["display"] = path_map.to_display(root["path"], pmap)
    snap["limits"] = {
        "fs_max_read_bytes": runtime.settings.FS_MAX_READ_BYTES,
        "fs_max_list_entries": runtime.settings.FS_MAX_LIST_ENTRIES,
        "tool_timeout_s": runtime.settings.TOOL_TIMEOUT_S,
        "rate_limit_per_min": runtime.settings.TOOL_RATE_LIMIT_PER_MIN,
    }
    return snap


def _audit_policy_change(
    runtime: ToolRuntime, actor: str, tool: str, arguments: dict[str, Any], *, message: str
) -> None:
    """Le modifiche di policy devono lasciare traccia: se l'audit non è scrivibile la richiesta fallisce (503)."""
    try:
        runtime.auditor.record(tool=tool, outcome="ok", actor=actor, origin="api", arguments=arguments, message=message)
    except AuditWriteError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La modifica è stata applicata ma il registro di audit non è scrivibile.",
        ) from exc


@router.get("", summary="Catalogo dei tool locali (forma MCP) con stato del kill switch")
async def list_tools(
    _: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    return {"tools": runtime.list_tools()}


@router.get("/policy", summary="Kill switch, cartelle autorizzate e limiti")
async def get_policy(
    _: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    return _policy_view(runtime)


@router.put("/kill-switches", summary="Blocca o sblocca categorie di tool (true = bloccata)")
async def update_kill_switches(
    body: KillSwitchUpdate,
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    changes = {name: getattr(body, name) for name in KILL_SWITCH_NAMES if getattr(body, name) is not None}
    try:
        for name, blocked in changes.items():
            runtime.policy.set_blocked(name, blocked)
    except PolicyError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
    note = ""
    if changes.get("host_terminal") is True:
        # Blocco istantaneo: i comandi già in corso sull'host vengono interrotti chiudendo la connessione SSH.
        aborted = runtime.host.abort_all()
        if aborted:
            note = f" {aborted} comando/i sull'host interrotto/i."
        revoked = runtime.host_grants.revoke()      # i permessi «per tutta la chat» non sopravvivono a un blocco
        if revoked:
            note += f" {revoked} permesso/i per chat revocato/i."
    _audit_policy_change(runtime, actor, "policy.kill_switch", changes, message="Kill switch aggiornato." + note)
    return _policy_view(runtime)


@router.post("/allowlist", summary="Autorizza una cartella", status_code=status.HTTP_201_CREATED)
async def add_allowed_root(
    body: AllowlistAdd,
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    try:
        root, created = runtime.policy.add_root(path_map.to_container(body.path, get_settings().WORKSPACE_PATH_MAP))
    except PolicyError as exc:
        # Il tentativo rifiutato va comunque tracciato.
        try:
            runtime.auditor.record(
                tool="policy.allowlist_add", outcome="denied", actor=actor, origin="api",
                arguments={"path": body.path}, code="root_rejected", message=str(exc),
            )
        except AuditWriteError:
            pass
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    if created:
        _audit_policy_change(
            runtime, actor, "policy.allowlist_add", {"path": body.path, "resolved": root.path},
            message="Cartella autorizzata.",
        )
    view = _policy_view(runtime)
    view["root"] = {"path": root.path, "added_at": root.added_at, "created": created}
    return view


@router.delete("/allowlist", summary="Revoca una cartella autorizzata")
async def remove_allowed_root(
    path: str = Query(min_length=1, max_length=4096),
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    try:
        removed = runtime.policy.remove_root(path_map.to_container(path, get_settings().WORKSPACE_PATH_MAP))
    except PolicyError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cartella non presente nell'allowlist.")
    _audit_policy_change(runtime, actor, "policy.allowlist_remove", {"path": path}, message="Cartella revocata.")
    return _policy_view(runtime)


@router.post("/call", summary="Esegue un tool locale (stesso percorso controllato dell'agente)")
async def call_tool(
    body: ToolCallRequest,
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    result = await runtime.call(body.tool, body.arguments, actor=actor, origin="api", chat_id=body.chat_id)
    return result.to_dict()


@router.get("/audit", summary="Ultimi eventi di tool_audit.log (dal più recente)")
async def get_audit(
    limit: int = Query(default=50, ge=1, le=500),
    _: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    return {"events": runtime.auditor.tail(limit)}


# --------------------------------------------------------------------------- terminale sandboxato (5.2)

@router.get("/terminal/status", summary="Capacità del sandbox, limiti e cartelle di lavoro")
async def terminal_status(
    _: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    caps = await runtime.sandbox.capabilities()
    view = runtime.sandbox.status()
    view["capabilities"] = caps.to_dict()
    view["blocked"] = runtime.policy.is_blocked("terminal")
    # «ready» dice se una esecuzione standard (senza rete) partirebbe davvero con le impostazioni correnti.
    s = runtime.settings
    view["ready"] = (
        not view["blocked"]
        and (caps.uid_drop or not s.TERMINAL_REQUIRE_UID_DROP)
        and (caps.seccomp_net or not s.TERMINAL_REQUIRE_NET_ISOLATION)
    )
    return view


@router.delete("/terminal/workdir", summary="Svuota la cartella di lavoro del terminale di una chat")
async def wipe_terminal_workdir(
    chat_id: str | None = Query(default=None, max_length=128),
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    try:
        existed = runtime.sandbox.wipe(chat_id)
    except SandboxError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except OSError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Pulizia non riuscita: {exc.strerror or exc}") from exc
    if not existed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nessuna cartella di lavoro per questa chat.")
    _audit_policy_change(runtime, actor, "policy.terminal_wipe", {"chat_id": chat_id}, message="Cartella di lavoro svuotata.")
    return {"wiped": True, "chat_id": chat_id}


# ------------------------------------------------------------------------------- approvazioni umane (5.2)

@router.get("/approvals", summary="Richieste di approvazione in attesa e recenti")
async def list_approvals(
    _: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    return {"pending": runtime.approvals.pending(), "recent": runtime.approvals.recent()}


@router.post("/approvals/{approval_id}", summary="Approva o rifiuta una richiesta in attesa")
async def decide_approval(
    approval_id: str,
    body: ApprovalDecisionIn,
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    if len(approval_id) > 64:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Richiesta di approvazione non trovata.")
    known = runtime.approvals.get(approval_id)
    if known is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Richiesta di approvazione non trovata.")
    if known["status"] != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"La richiesta è già stata chiusa ({known['status']}).")
    if body.scope == "chat" and not (body.approve and (known.get("details") or {}).get("remember_kind")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Questa richiesta si può approvare solo per questa volta."
        )
    # Prima la traccia, poi l'effetto: se l'audit non è scrivibile la decisione NON viene applicata.
    # (Nessun await tra controllo, audit e decisione: nel loop asincrono il blocco è atomico.)
    try:
        runtime.auditor.record(
            tool="policy.approval", outcome="ok", actor=actor, origin="api",
            arguments={"approval_id": approval_id, "approve": body.approve, "note": body.note, "scope": body.scope},
            message="Approvazione concessa." if body.approve else "Approvazione negata.",
            summary={"for_tool": known["tool"], "chat_id": known["chat_id"]},
        )
    except AuditWriteError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registro di audit non scrivibile: la decisione non è stata applicata.",
        ) from exc
    try:
        decided = runtime.approvals.decide(approval_id, body.approve, actor, body.note, body.scope)
    except ApprovalError as exc:
        code = {"not_found": status.HTTP_404_NOT_FOUND, "invalid_scope": status.HTTP_400_BAD_REQUEST}.get(
            exc.code, status.HTTP_409_CONFLICT
        )
        raise HTTPException(status_code=code, detail=exc.message) from exc
    return decided.to_dict()


# ------------------------------------------------------------------------ tool esterni via OmniRoute (5.3)

def _external_view(runtime: ToolRuntime) -> dict[str, Any]:
    view = runtime.external.status()
    view["blocked"] = runtime.policy.is_blocked("external")
    view["limits"] = {
        "timeout_s": runtime.settings.EXTERNAL_MCP_TIMEOUT_S,
        "max_result_chars": runtime.settings.EXTERNAL_MCP_MAX_RESULT_CHARS,
        "max_response_bytes": runtime.settings.EXTERNAL_MCP_MAX_RESPONSE_BYTES,
        "catalog_ttl_s": runtime.settings.EXTERNAL_MCP_CATALOG_TTL_S,
    }
    return view


@router.get("/external/status", summary="Stato dei tool esterni (MCP di OmniRoute), senza contattare la rete")
async def external_status(
    _: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    return _external_view(runtime)


@router.post("/external/refresh", summary="Rilegge il catalogo dei tool da OmniRoute")
async def external_refresh(
    actor: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    if runtime.policy.is_blocked("external"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Il kill switch dei tool esterni è attivo: nessuna connessione a OmniRoute.",
        )
    try:
        await runtime.external.catalog(refresh=True)
    except McpError as exc:
        try:
            runtime.auditor.record(
                tool="policy.external_refresh", outcome="error", actor=actor, origin="api", code=exc.code, message=exc.message,
            )
        except AuditWriteError:
            pass
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=exc.message) from exc
    view = _external_view(runtime)
    _audit_policy_change(
        runtime, actor, "policy.external_refresh",
        {"available": len(view["available"]), "missing": len(view["missing"])}, message="Catalogo esterno aggiornato.",
    )
    return view


# ------------------------------------------------------------------------------ host Windows via SSH (8.1)

@router.get("/host/status", summary="Stato del collegamento all'host Windows (file, DNS, porta; nessun login SSH)")
async def host_status(
    _: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    view = await runtime.host.status()
    view["blocked"] = runtime.policy.is_blocked("host_terminal")
    return view


@router.post("/host/check", summary="Prova la connessione SSH all'host (login senza comandi)")
async def host_check(
    actor: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    if runtime.policy.is_blocked("host_terminal"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Il kill switch del Terminale Host è attivo: nessuna connessione SSH.",
        )
    if not runtime.limiter.allow():
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Troppe richieste ai tool: riprova tra poco.")
    # Nessun tentativo di accesso all'host senza traccia: se l'audit non è scrivibile non ci si connette.
    try:
        runtime.auditor.record(
            tool="policy.host_check", outcome="started", actor=actor, origin="api",
            arguments={"host": runtime.settings.HOST_BRIDGE_HOST, "port": runtime.settings.HOST_BRIDGE_PORT},
            message="Prova di connessione SSH all'host avviata.",
        )
    except AuditWriteError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registro di audit non scrivibile: la connessione non è stata tentata.",
        ) from exc
    try:
        result = await runtime.host.check()
    except HostBridgeError as exc:
        try:
            runtime.auditor.record(
                tool="policy.host_check", outcome="error", actor=actor, origin="api", code=exc.code, message=exc.message,
            )
        except AuditWriteError:
            pass
        code = status.HTTP_409_CONFLICT if exc.code in CONFIG_ERRORS else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail=exc.message) from exc
    try:
        runtime.auditor.record(
            tool="policy.host_check", outcome="ok", actor=actor, origin="api",
            message="Connessione SSH all'host riuscita (nessun comando eseguito).",
            summary={"latency_ms": result["latency_ms"], "server_version": result["server_version"]},
        )
    except AuditWriteError:
        pass
    return result


@router.get("/host/grants", summary="Tipi di comando approvati «per tutta la chat» sul terminale host")
async def host_grants(
    chat_id: str | None = Query(default=None, max_length=128),
    _: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    return {"grants": runtime.host_grants.list(chat_id)}


@router.delete("/host/grants", summary="Revoca i permessi «per tutta la chat» del terminale host")
async def revoke_host_grants(
    chat_id: str | None = Query(default=None, max_length=128),
    kind: str | None = Query(default=None, max_length=200),
    actor: str = Depends(require_auth),
    runtime: ToolRuntime = Depends(get_tool_runtime),
) -> dict[str, Any]:
    if kind is not None and chat_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Per revocare un solo tipo serve anche chat_id.")
    # Revocare restringe i permessi: si applica subito, anche se poi l'audit non fosse scrivibile (503 lo segnala).
    revoked = runtime.host_grants.revoke(chat_id, kind)
    _audit_policy_change(
        runtime, actor, "policy.host_grants_revoke", {"chat_id": chat_id, "kind": kind, "revoked": revoked},
        message="Permessi del terminale host revocati.",
    )
    return {"revoked": revoked}


@router.post("/host/selftest", summary="Collaudo dell'esecuzione sull'host con comandi fissi e innocui")
async def host_selftest(
    actor: str = Depends(require_auth), runtime: ToolRuntime = Depends(get_tool_runtime)
) -> dict[str, Any]:
    """Esegue 4 comandi fissi (accenti, stderr, codici di uscita di PowerShell e cmd). Nulla è scelto dal chiamante."""
    if runtime.policy.is_blocked("host_terminal"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Il kill switch del Terminale Host è attivo: nessun comando sull'host.",
        )
    if not runtime.limiter.allow():
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Troppe richieste ai tool: riprova tra poco.")
    try:
        runtime.auditor.record(
            tool="policy.host_selftest", outcome="started", actor=actor, origin="api",
            message="Collaudo dell'esecuzione sull'host avviato (comandi fissi).",
        )
    except AuditWriteError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registro di audit non scrivibile: nessun comando eseguito sull'host.",
        ) from exc
    try:
        result = await runtime.host.selftest()
    except HostBridgeError as exc:
        try:
            runtime.auditor.record(
                tool="policy.host_selftest", outcome="error", actor=actor, origin="api", code=exc.code, message=exc.message,
            )
        except AuditWriteError:
            pass
        if exc.code in CONFIG_ERRORS or exc.code in REQUEST_ERRORS:
            code = status.HTTP_409_CONFLICT
        else:
            code = status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail=exc.message) from exc
    try:
        runtime.auditor.record(
            tool="policy.host_selftest", outcome="ok" if result["ok"] else "error", actor=actor, origin="api",
            message="Collaudo dell'esecuzione sull'host terminato.",
            summary={c["name"]: c["ok"] for c in result["checks"]},
        )
    except AuditWriteError:
        pass
    return result
