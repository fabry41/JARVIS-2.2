"use client";

import React from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { Button, Card, SectionLabel } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { formatBytes, formatWhen, outcomeInfo } from "@/lib/tools";
import { useToolsStore } from "@/store/tools";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-xs">
      <dt className="text-text-muted">{label}</dt>
      <dd className="text-right font-mono text-text-primary">{children}</dd>
    </div>
  );
}

function Flag({ ok, yes, no }: { ok: boolean | undefined; yes: string; no: string }) {
  if (ok === undefined) return <span className="text-text-muted">—</span>;
  return <span className={ok ? "text-status-ok" : "text-status-warn"}>{ok ? yes : no}</span>;
}

export function SandboxCard() {
  const terminal = useToolsStore((s) => s.terminal);
  const error = useToolsStore((s) => s.terminalError);
  return (
    <Card className="flex flex-col gap-3 p-4" data-testid="sandbox-card">
      <SectionLabel>Sandbox del terminale</SectionLabel>
      {error && (
        <p role="alert" className="text-xs text-status-error">
          {error}
        </p>
      )}
      {!terminal ? (
        !error && <p className="text-xs text-text-muted">Caricamento…</p>
      ) : (
        <>
          <p
            data-testid="sandbox-ready"
            className={cn("text-sm font-medium", terminal.ready ? "text-status-ok" : "text-status-warn")}
          >
            {terminal.blocked ? "Bloccata dal kill switch" : terminal.ready ? "Pronta" : "Non pronta: isolamento incompleto"}
          </p>
          <dl className="flex flex-col gap-1.5">
            <Row label="Cambio utente (non root)">
              <Flag ok={terminal.capabilities?.uid_drop} yes="sì" no="no" />
            </Row>
            <Row label="Rete bloccata (seccomp)">
              <Flag ok={terminal.capabilities?.seccomp_net} yes="sì" no="no" />
            </Row>
            <Row label="Esecuzioni attive">{terminal.active_runs}</Row>
            <Row label="Processi zombie">{terminal.zombies}</Row>
            <Row label="Timeout / massimo">
              {terminal.limits?.timeout_s ?? "—"} s / {terminal.limits?.max_timeout_s ?? "—"} s
            </Row>
            <Row label="Memoria per script">{terminal.limits?.memory_mb ?? "—"} MiB</Row>
            <Row label="Cartelle di lavoro">
              {terminal.sessions.length} ({formatBytes(terminal.sessions.reduce((a, s) => a + (s.bytes || 0), 0))})
            </Row>
          </dl>
        </>
      )}
    </Card>
  );
}

export function ExternalCard() {
  const external = useToolsStore((s) => s.external);
  const error = useToolsStore((s) => s.externalError);
  const busy = useToolsStore((s) => s.busy["external:refresh"]);
  const refresh = useToolsStore((s) => s.refreshExternal);
  return (
    <Card className="flex flex-col gap-3 p-4" data-testid="external-card">
      <div className="flex items-center justify-between gap-2">
        <SectionLabel>Strumenti esterni (OmniRoute)</SectionLabel>
        <Button
          size="sm"
          variant="outline"
          onClick={() => void refresh()}
          disabled={!!busy || external?.blocked === true}
          aria-label="Aggiorna il catalogo degli strumenti esterni"
          title={external?.blocked ? "Il kill switch è attivo: nessuna connessione a OmniRoute" : undefined}
        >
          {busy ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> : <RefreshCw className="h-3 w-3" aria-hidden />}
          Aggiorna
        </Button>
      </div>
      {error && (
        <p role="alert" className="text-xs text-status-error">
          {error}
        </p>
      )}
      {!external ? (
        !error && <p className="text-xs text-text-muted">Caricamento…</p>
      ) : (
        <>
          <p data-testid="external-state" className={cn("text-sm font-medium", external.configured ? "text-text-primary" : "text-status-warn")}>
            {!external.configured ? "Non configurati" : external.blocked ? "Bloccati dal kill switch" : external.catalog_loaded ? "Catalogo caricato" : "Catalogo non ancora caricato"}
          </p>
          <dl className="flex flex-col gap-1.5">
            <Row label="Chiave API">{external.has_api_key ? "presente" : "assente"}</Row>
            <Row label="Disponibili">{external.available.length ? external.available.join(", ") : "—"}</Row>
            {external.missing.length > 0 && <Row label="Attesi ma assenti">{external.missing.join(", ")}</Row>}
          </dl>
          {external.last_error && (
            <p className="break-words text-xs text-status-warn" data-testid="external-last-error">
              Ultimo errore: {external.last_error}
            </p>
          )}
        </>
      )}
    </Card>
  );
}

export function AuditList() {
  const audit = useToolsStore((s) => s.audit);
  const error = useToolsStore((s) => s.auditError);
  return (
    <section aria-labelledby="audit-title" className="flex flex-col gap-3">
      <SectionLabel>
        <span id="audit-title">Ultime azioni degli strumenti</span>
      </SectionLabel>
      <Card className="p-2">
        {error && (
          <p role="alert" className="px-2 py-2 text-xs text-status-error">
            {error}
          </p>
        )}
        {audit.length === 0 && !error ? (
          <p className="px-2 py-4 text-center text-xs text-text-muted" data-testid="audit-empty">
            Nessuna azione registrata.
          </p>
        ) : (
          <ul className="flex flex-col divide-y divide-white/5" data-testid="audit-list">
            {audit.map((ev) => {
              const info = outcomeInfo(ev.outcome);
              return (
                <li key={ev.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 px-2 py-1.5 text-xs">
                  <span className="text-2xs text-text-muted">{formatWhen(ev.ts)}</span>
                  <code className="font-mono text-text-primary">{ev.tool}</code>
                  <span
                    className={cn(
                      "text-2xs font-medium",
                      info.level === "ok" && "text-status-ok",
                      info.level === "warn" && "text-status-warn",
                      info.level === "error" && "text-status-error",
                      info.level === "unknown" && "text-text-muted"
                    )}
                  >
                    {info.label}
                  </span>
                  <span className="text-2xs text-text-muted">da {ev.origin}</span>
                  {ev.message && <span className="min-w-0 flex-1 break-words text-2xs text-text-secondary">{ev.message}</span>}
                </li>
              );
            })}
          </ul>
        )}
      </Card>
    </section>
  );
}

export function HostCard() {
  const host = useToolsStore((s) => s.host);
  const error = useToolsStore((s) => s.hostError);
  const check = useToolsStore((s) => s.hostCheck);
  const selftest = useToolsStore((s) => s.hostSelftest);
  const grants = useToolsStore((s) => s.hostGrants);
  const busy = useToolsStore((s) => s.busy);
  const checkHost = useToolsStore((s) => s.checkHost);
  const selftestHost = useToolsStore((s) => s.selftestHost);
  const revoke = useToolsStore((s) => s.revokeHostGrants);
  const blocked = host?.blocked ?? true;
  const grantEntries = Object.entries(grants ?? {}).filter(([, kinds]) => kinds.length > 0);
  return (
    <Card className="flex flex-col gap-3 p-4" data-testid="host-card">
      <SectionLabel>Terminale Host (Windows)</SectionLabel>
      {error && (
        <p role="alert" className="text-xs text-status-error">
          {error}
        </p>
      )}
      {!host ? (
        !error && <p className="text-xs text-text-muted">Caricamento…</p>
      ) : (
        <>
          <p data-testid="host-ready" className={cn("text-sm font-medium", host.ready && !host.blocked ? "text-status-ok" : "text-status-warn")}>
            {host.blocked ? "Bloccato dal kill switch" : host.ready ? "Pronto" : host.configured ? "Non pronto" : "Non configurato"}
          </p>
          <dl className="flex flex-col gap-1.5">
            <Row label="Host">
              {host.host}:{host.port}
            </Row>
            <Row label="Utente">{host.user ?? "—"}</Row>
            <Row label="Chiave">
              {host.key.exists ? `${host.key.algorithm ?? "?"}${host.key.encrypted ? " (con passphrase)" : ""}` : "assente"}
            </Row>
            <Row label="Impronta">{host.key.fingerprint ?? "—"}</Row>
            <Row label="known_hosts">
              {host.known_hosts.exists ? `${host.known_hosts.entries} voci` : "assente"}
            </Row>
            <Row label="DNS">
              <Flag ok={host.dns.checked ? host.dns.ok ?? undefined : undefined} yes="ok" no="fallito" />
            </Row>
            <Row label="TCP">
              {host.tcp.checked ? (
                <>
                  <Flag ok={host.tcp.ok ?? undefined} yes="raggiungibile" no="non raggiungibile" />
                  {host.tcp.latency_ms !== null && ` · ${Math.round(host.tcp.latency_ms)} ms`}
                </>
              ) : (
                "—"
              )}
            </Row>
          </dl>
          {host.problems.length > 0 && (
            <ul className="flex flex-col gap-1 text-xs" data-testid="host-problems">
              {host.problems.map((p) => (
                <li key={p.code} className={p.severity === "error" ? "text-status-error" : "text-status-warn"}>
                  {p.message}
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={blocked || !!busy["host:check"]}
              onClick={() => void checkHost()}
              data-testid="host-check"
              title={blocked ? "Sblocca il Terminale Host per provare il collegamento" : undefined}
            >
              {busy["host:check"] && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
              Verifica connessione
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={blocked || !!busy["host:selftest"]}
              onClick={() => void selftestHost()}
              data-testid="host-selftest"
              title="Esegue pochi comandi fissi e innocui sul PC reale"
            >
              {busy["host:selftest"] && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
              Autotest
            </Button>
          </div>
          {check && (
            <p className={cn("text-xs", check.ok ? "text-status-ok" : "text-status-error")} data-testid="host-check-result">
              {check.ok ? "Connessione riuscita" : "Connessione non riuscita"} · {check.server_version ?? "versione sconosciuta"} · {Math.round(check.latency_ms)} ms
            </p>
          )}
          {selftest && (
            <div data-testid="host-selftest-result" className="flex flex-col gap-1">
              <p className={cn("text-xs font-medium", selftest.ok ? "text-status-ok" : "text-status-error")}>
                {selftest.ok ? "Autotest superato" : "Autotest fallito"}
              </p>
              <ul className="flex flex-col gap-0.5 text-xs">
                {selftest.checks.map((c) => (
                  <li key={c.name} className={c.ok ? "text-text-secondary" : "text-status-error"}>
                    {c.ok ? "✓" : "✗"} {c.name} <span className="text-text-muted">— {c.detail}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div data-testid="host-grants">
            <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-text-muted">Permessi «per tutta la chat»</div>
            {grantEntries.length === 0 ? (
              <p className="text-xs text-text-muted">Nessuno.</p>
            ) : (
              <ul className="flex flex-col gap-1 text-xs">
                {grantEntries.map(([chat, kinds]) => (
                  <li key={chat} className="flex items-center justify-between gap-2">
                    <span className="min-w-0 truncate text-text-secondary">
                      <span className="font-mono text-text-muted">{chat.slice(0, 8)}</span> · {kinds.join(", ")}
                    </span>
                    <Button size="sm" variant="outline" disabled={!!busy["host:grants"]} onClick={() => void revoke(chat)}>
                      Revoca
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </Card>
  );
}
