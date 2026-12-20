"""
Memoria operativa di JARVIS (Fase 6): archivio delle voci di memoria dell'utente.

Regole (blueprint «Memoria Operativa»):
- la memoria è semplice, ispezionabile e correggibile: una voce = una frase, in una categoria;
- le voci scritte dall'utente sono subito `active`; quelle dedotte dal Reflection Worker nascono
  SEMPRE `pending` e non entrano mai nel contesto del modello finché l'utente non le approva;
- niente aggiornamenti silenziosi: ogni creazione, modifica, approvazione, rifiuto o cancellazione
  scrive una riga nel registro `memory_events` (il registro sopravvive alla cancellazione della voce);
- deduplicazione: stesso testo normalizzato (esatta) o quasi identico (Jaccard sulle parole) nella
  stessa categoria = doppione; una voce rifiutata resta come «lapide» e impedisce di riproporla;
- nessun segreto: chiavi API, token e password riconoscibili vengono rifiutati.

Le funzioni lavorano su una `AsyncSession` del database della memoria e fanno commit da sole.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging_config import get_logger
from app.models.memory_models import (
    ACTION_APPROVED,
    ACTION_CREATED,
    ACTION_DELETED,
    ACTION_EDITED,
    ACTION_PROPOSED,
    ACTION_REJECTED,
    ACTION_RESTORED,
    ACTOR_REFLECTION,
    ACTOR_USER,
    CATEGORIES,
    SOURCE_MANUAL,
    SOURCE_REFLECTION,
    STATUS_ACTIVE,
    STATUS_PENDING,
    STATUS_REJECTED,
    MemoryEvent,
    MemoryItem,
)

logger = get_logger("memory_store")

MAX_TOPIC_CHARS = 120
MAX_EVIDENCE_CHARS = 300
SIMILARITY_THRESHOLD = 0.75   # Jaccard sulle parole significative sopra cui due voci sono lo stesso concetto
MIN_TOKENS_FOR_SIMILARITY = 3  # parole significative: sotto, solo il confronto esatto (frasi corte darebbero falsi positivi)
# Parole vuote (articoli, preposizioni, congiunzioni) ignorate nel confronto di somiglianza. «non» NON c'è:
# la negazione cambia il senso («preferisco X» ≠ «non preferisco X»).
_STOPWORDS = frozenset(
    "a ad al allo alla alle agli ai che ci col con da dal dallo dalla dalle dagli dai dei del dello della delle degli di "
    "e ed gli i il in la le lo ma nel nello nella nelle negli nei o per se su sul sullo sulla sulle sugli sui un uno una "
    "the an of to on and or for with".split()
)
MAX_TOMBSTONES = 500           # voci rifiutate conservate per non riproporle: oltre, si scartano le più vecchie
DEFAULT_EVENTS_LIMIT = 100
MAX_EVENTS_LIMIT = 500

# Segreti riconoscibili: la memoria entra nel prompt del modello, quindi non deve mai contenerne.
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),                         # chiavi stile OpenAI/OmniRoute
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),                     # token GitHub
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                             # chiave di accesso AWS
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}", re.IGNORECASE),   # header Authorization
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),               # chiavi private PEM
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
    re.compile(r"\b(?:password|passwd|pwd|secret|api[_\- ]?key|token)\s*[:=]\s*\S{6,}", re.IGNORECASE),
)


# Negazioni: se una frase le contiene e l'altra no, dicono cose opposte e non sono mai doppioni né affinamenti.
_NEGATIONS = frozenset({"non", "mai", "senza", "no", "not", "never", "without"})

REL_DUPLICATE = "duplicate"  # la voce esistente copre già il concetto
REL_REFINES = "refines"      # il nuovo testo contiene per intero la voce esistente e aggiunge dettagli
REL_CONFLICT = "conflict"    # una delle due frasi nega l'altra: dicono cose opposte sullo stesso argomento
REFINE_MIN_TOKENS = 2        # parole significative minime della voce esistente per essere affinata da un testo più specifico
SIBLING_MIN_TOKENS = 4       # parole significative della frase più corta per il confronto «stessa cornice, dettaglio diverso»
SIBLING_COVERAGE = 0.75      # quota della frase più corta già presente nell'altra
CONFLICT_MIN_TOKENS = 2      # parole significative (senza negazioni) per riconoscere una contraddizione: «uso python» / «non uso python»

# Come risolvere una contraddizione: `ask` = fermarsi e chiedere all'utente (predefinito), `replace` = la nuova frase
# prende il posto di quella vecchia, `keep_both` = salvare comunque entrambe (contesti diversi).
ON_CONFLICT_ASK, ON_CONFLICT_REPLACE, ON_CONFLICT_KEEP_BOTH = "ask", "replace", "keep_both"
ON_CONFLICT_CHOICES = (ON_CONFLICT_ASK, ON_CONFLICT_REPLACE, ON_CONFLICT_KEEP_BOTH)


class MemoryStoreError(Exception):
    """Errore atteso dell'archivio. `code` è stabile (per i test e il client), `message` è per l'utente."""

    def __init__(self, code: str, message: str, item: "MemoryItem | None" = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.item = item  # per `conflict`: la voce esistente che la nuova contraddice


@dataclass
class ManualResult:
    """Esito di `create_manual`: `created` (nuova), `updated` (affina una voce generica), `replaced` (sostituisce una voce contraddetta) o `restored` (era ignorata)."""

    item: MemoryItem
    outcome: str


@dataclass
class ProposalResult:
    """Esito di `propose`: il Reflection Worker non deve mai fallire per un caso previsto."""

    outcome: str  # created | duplicate | already_proposed | refinement | conflict | previously_rejected | limit_reached | invalid | secret
    item: MemoryItem | None = None


# ------------------------------------------------------------------------------------------ pezzi puri

def clean_content(text: Any, max_chars: int) -> str:
    """Testo su una riga, spazi compattati. Solleva MemoryStoreError se vuoto o troppo lungo."""
    if not isinstance(text, str):
        raise MemoryStoreError("invalid", "Il testo della memoria deve essere una stringa.")
    cleaned = " ".join(text.split())
    if not cleaned:
        raise MemoryStoreError("invalid", "Il testo della memoria non può essere vuoto.")
    if len(cleaned) > max_chars:
        raise MemoryStoreError(
            "invalid", f"Il testo della memoria è troppo lungo: il massimo è {max_chars} caratteri (ricevuti {len(cleaned)})."
        )
    return cleaned


def clean_topic(topic: Any) -> str | None:
    """Etichetta opzionale (progetto, esame…). Vuota → None. Solleva MemoryStoreError se troppo lunga."""
    if topic is None:
        return None
    if not isinstance(topic, str):
        raise MemoryStoreError("invalid", "L'argomento deve essere una stringa.")
    cleaned = " ".join(topic.split())
    if not cleaned:
        return None
    if len(cleaned) > MAX_TOPIC_CHARS:
        raise MemoryStoreError("invalid", f"L'argomento è troppo lungo: il massimo è {MAX_TOPIC_CHARS} caratteri.")
    return cleaned


def check_category(category: Any) -> str:
    if category not in CATEGORIES:
        raise MemoryStoreError("invalid", f"Categoria non valida: usa una tra {', '.join(CATEGORIES)}.")
    return category


def contains_secret(text: str) -> bool:
    return any(p.search(text) for p in _SECRET_PATTERNS)


def normalize_key(text: str) -> str:
    """Forma canonica per i doppioni: Unicode NFKC, minuscolo, senza punteggiatura, spazi compattati."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"[^\w\s]|_", " ", folded).split())


def significant_tokens(key: str) -> set[str]:
    """Parole di una chiave normalizzata, senza le parole vuote."""
    return {w for w in key.split() if w not in _STOPWORDS}


def similarity(key_a: str, key_b: str) -> float:
    """Jaccard sulle parole significative di due chiavi normalizzate (0..1)."""
    a, b = significant_tokens(key_a), significant_tokens(key_b)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def snapshot(item: MemoryItem) -> dict[str, Any]:
    """Foto della voce per il registro delle modifiche."""
    data: dict[str, Any] = {"category": item.category, "content": item.content, "topic": item.topic, "status": item.status}
    if item.supersedes_id:
        data["supersedes_id"] = item.supersedes_id
    return data


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# --------------------------------------------------------------------------------------------- registro

def _log(db: AsyncSession, owner: str, item_id: str, action: str, actor: str,
         before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
    db.add(MemoryEvent(
        owner=owner, item_id=item_id, action=action, actor=actor,
        before=json.dumps(before, ensure_ascii=False) if before is not None else None,
        after=json.dumps(after, ensure_ascii=False) if after is not None else None,
    ))


async def list_events(db: AsyncSession, owner: str, limit: int = DEFAULT_EVENTS_LIMIT) -> list[MemoryEvent]:
    limit = max(1, min(int(limit), MAX_EVENTS_LIMIT))
    rows = await db.execute(
        select(MemoryEvent).where(MemoryEvent.owner == owner).order_by(MemoryEvent.id.desc()).limit(limit)
    )
    return list(rows.scalars().all())


# ------------------------------------------------------------------------------------------- lettura

async def get_item(db: AsyncSession, owner: str, item_id: str) -> MemoryItem:
    """La voce dell'utente, o MemoryStoreError('not_found'). Le voci degli altri utenti non esistono."""
    item = (await db.execute(
        select(MemoryItem).where(MemoryItem.id == item_id, MemoryItem.owner == owner)
    )).scalars().first()
    if item is None:
        raise MemoryStoreError("not_found", "Voce di memoria non trovata.")
    return item


async def list_items(
    db: AsyncSession, owner: str, *, category: str | None = None, status: str | None = None, query: str | None = None,
) -> list[MemoryItem]:
    """Voci dell'utente, le più recenti per prime. `query` cerca (senza maiuscole) nel testo e nell'argomento."""
    stmt = select(MemoryItem).where(MemoryItem.owner == owner)
    if category is not None:
        stmt = stmt.where(MemoryItem.category == category)
    if status is not None:
        stmt = stmt.where(MemoryItem.status == status)
    items = list((await db.execute(stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.id))).scalars().all())
    needle = (query or "").strip().casefold()
    if needle:
        items = [i for i in items if needle in i.content.casefold() or needle in (i.topic or "").casefold()]
    return items


async def counts(db: AsyncSession, owner: str) -> dict[str, dict[str, int]]:
    """Per ogni categoria quante voci attive e in attesa (le rifiutate non si contano)."""
    result = {c: {"active": 0, "pending": 0} for c in CATEGORIES}
    rows = await db.execute(
        select(MemoryItem.category, MemoryItem.status, func.count(MemoryItem.id))
        .where(MemoryItem.owner == owner, MemoryItem.status.in_((STATUS_ACTIVE, STATUS_PENDING)))
        .group_by(MemoryItem.category, MemoryItem.status)
    )
    for category, status, n in rows.all():
        if category in result:
            result[category][status] = n
    return result


async def _live_count(db: AsyncSession, owner: str) -> int:
    return (await db.execute(
        select(func.count(MemoryItem.id)).where(
            MemoryItem.owner == owner, MemoryItem.status.in_((STATUS_ACTIVE, STATUS_PENDING)))
    )).scalar() or 0


async def find_related(
    db: AsyncSession, owner: str, category: str, content: str, *, exclude_id: str | None = None,
) -> tuple[str, MemoryItem] | None:
    """
    Voce già presente che riguarda lo stesso concetto, nella stessa categoria:
    - (`duplicate`, voce): stesso testo normalizzato; oppure il nuovo testo è contenuto in quello esistente
      (non aggiunge nulla); oppure somiglianza (Jaccard sulle parole significative) sopra soglia;
    - (`conflict`, voce): una sola delle due frasi contiene una negazione e, tolte le negazioni, parlano della stessa
      cosa (una contiene l'altra, o somiglianza sopra soglia): «uso python» / «non uso python»;
    - (`refines`, voce): le parole della voce esistente (viva, non ignorata) sono TUTTE nel nuovo testo, che ne aggiunge
      altre: il nuovo testo è la versione più specifica.
    Priorità: doppione, contraddizione, affinamento. Le voci ignorate non entrano mai in contraddizione né in
    affinamento; tra i doppioni simili si preferiscono le voci vive alle ignorate.
    """
    key = normalize_key(content)
    stmt = select(MemoryItem).where(MemoryItem.owner == owner, MemoryItem.category == category)
    if exclude_id is not None:
        stmt = stmt.where(MemoryItem.id != exclude_id)
    candidates = list((await db.execute(stmt)).scalars().all())
    for item in candidates:
        if item.content_key == key:
            return REL_DUPLICATE, item
    new = significant_tokens(key)
    new_base = new - _NEGATIONS
    if len(new) < MIN_TOKENS_FOR_SIMILARITY and len(new_base) < CONFLICT_MIN_TOKENS:
        return None
    best_dup: tuple[float, int, MemoryItem] | None = None
    best_ref: tuple[int, MemoryItem] | None = None
    best_conflict: tuple[float, MemoryItem] | None = None
    for item in candidates:
        old = significant_tokens(item.content_key)
        old_base = old - _NEGATIONS
        if bool(new & _NEGATIONS) != bool(old & _NEGATIONS):
            # Una sola delle due nega: se parlano della stessa cosa si contraddicono.
            if item.status != STATUS_REJECTED and len(new_base) >= CONFLICT_MIN_TOKENS and len(old_base) >= CONFLICT_MIN_TOKENS:
                score = len(new_base & old_base) / len(new_base | old_base)
                if (new_base <= old_base or old_base <= new_base or score >= SIMILARITY_THRESHOLD) and (
                    best_conflict is None or score > best_conflict[0]
                ):
                    best_conflict = (score, item)
            continue
        if (new & _NEGATIONS) != (old & _NEGATIONS):
            continue  # negazioni di tipo diverso («non» / «mai»): nessuna relazione affidabile
        if old < new and len(old) >= REFINE_MIN_TOKENS:  # sottoinsieme stretto: il nuovo testo è più specifico («uso frontend» → «uso come frontend next.js»)
            if item.status != STATUS_REJECTED and (best_ref is None or len(old) > best_ref[0]):
                best_ref = (len(old), item)
            continue
        if len(new) < MIN_TOKENS_FOR_SIMILARITY or len(old) < MIN_TOKENS_FOR_SIMILARITY:
            continue
        score = 1.0 if new <= old else len(new & old) / len(new | old)
        if score < SIMILARITY_THRESHOLD:
            # Stessa «cornice» con un dettaglio diverso («uso come frontend e fastapi» / «uso come frontend next.js»):
            # la parte più corta è coperta quasi per intero ma nessuna contiene l'altra → l'utente decide (sostituire o tenere).
            shorter = min(len(new), len(old))
            if (
                item.status != STATUS_REJECTED and shorter >= SIBLING_MIN_TOKENS
                and len(new & old) / shorter >= SIBLING_COVERAGE and not new <= old
                and (best_conflict is None or score > best_conflict[0])
            ):
                best_conflict = (score, item)
            continue
        rank = (score, 0 if item.status == STATUS_REJECTED else 1)
        if best_dup is None or rank > (best_dup[0], best_dup[1]):
            best_dup = (rank[0], rank[1], item)
    if best_dup is not None:
        return REL_DUPLICATE, best_dup[2]
    if best_conflict is not None:
        return REL_CONFLICT, best_conflict[1]
    if best_ref is not None:
        return REL_REFINES, best_ref[1]
    return None


async def find_duplicate(
    db: AsyncSession, owner: str, category: str, content: str, *, exclude_id: str | None = None,
) -> MemoryItem | None:
    """La voce che copre già il concetto (solo i doppioni, non gli affinamenti), oppure None."""
    related = await find_related(db, owner, category, content, exclude_id=exclude_id)
    return related[1] if related is not None and related[0] == REL_DUPLICATE else None


# ----------------------------------------------------------------------------------------- scrittura

async def _prune_tombstones(db: AsyncSession, owner: str) -> None:
    total = (await db.execute(
        select(func.count(MemoryItem.id)).where(MemoryItem.owner == owner, MemoryItem.status == STATUS_REJECTED)
    )).scalar() or 0
    excess = total - MAX_TOMBSTONES
    if excess <= 0:
        return
    old_ids = (await db.execute(
        select(MemoryItem.id)
        .where(MemoryItem.owner == owner, MemoryItem.status == STATUS_REJECTED)
        .order_by(MemoryItem.updated_at.asc(), MemoryItem.id)
        .limit(excess)
    )).scalars().all()
    await db.execute(delete(MemoryItem).where(MemoryItem.id.in_(old_ids)))
    logger.info("Memoria: scartate %d voci rifiutate più vecchie (tetto %d).", len(old_ids), MAX_TOMBSTONES)


async def _commit_or_duplicate(db: AsyncSession) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:  # due richieste contemporanee con lo stesso testo: il vincolo unico vince
        await db.rollback()
        raise MemoryStoreError("duplicate", "Esiste già una voce di memoria con questo testo.") from exc


def _duplicate_error(existing: MemoryItem) -> MemoryStoreError:
    where = {"active": "tra le voci attive", "pending": "tra le proposte in attesa"}.get(existing.status, "")
    return MemoryStoreError(
        "duplicate",
        f"Esiste già una voce uguale o molto simile {where}: «{existing.content}».".replace("  ", " "),
    )


def _conflict_error(existing: MemoryItem) -> MemoryStoreError:
    return MemoryStoreError(
        "conflict",
        f"Questa voce sembra contraddire una già presente: «{existing.content}». "
        "Scegli se sostituirla con la nuova, tenerle entrambe o annullare.",
        existing,
    )


def _check_on_conflict(on_conflict: str) -> str:
    if on_conflict not in ON_CONFLICT_CHOICES:
        raise MemoryStoreError("invalid", f"Valore non valido per on_conflict: usa uno tra {', '.join(ON_CONFLICT_CHOICES)}.")
    return on_conflict


def _overwrite(db: AsyncSession, owner: str, item: MemoryItem, text: str, topic: str | None, action: str) -> None:
    """La voce esistente prende il testo nuovo (scritto dall'utente: torna attiva, senza i dati della proposta)."""
    before = snapshot(item)
    item.content, item.content_key = text, normalize_key(text)
    item.topic = topic if topic is not None else item.topic
    item.status, item.source = STATUS_ACTIVE, SOURCE_MANUAL
    item.confidence = item.evidence = item.source_chat_id = item.supersedes_id = None
    item.updated_at = _utcnow()
    _log(db, owner, item.id, action, ACTOR_USER, before, snapshot(item))


async def create_manual(
    db: AsyncSession, owner: str, *, category: str, content: str, topic: str | None, max_items: int, max_chars: int,
    on_conflict: str = ON_CONFLICT_ASK,
) -> ManualResult:
    """
    Aggiunge una voce scritta dall'utente (subito attiva).
    - voce uguale o già coperta da una esistente → errore `duplicate`;
    - contraddice una voce viva (una nega l'altra) → con `ask` errore `conflict` (la voce in conflitto è in `exc.item`);
      con `replace` la voce vecchia prende il testo nuovo (`replaced`); con `keep_both` si salva comunque (`created`);
    - il testo è la versione più specifica di una voce generica già presente (la contiene per intero) → quella voce
      viene aggiornata col nuovo testo (`updated`, registrato come modifica; se era in attesa diventa attiva);
    - voce ignorata in passato che l'utente richiede esplicitamente → ripristinata (`restored`).
    """
    check_category(category)
    on_conflict = _check_on_conflict(on_conflict)
    text = clean_content(content, max_chars)
    topic = clean_topic(topic)
    if contains_secret(text):
        raise MemoryStoreError("secret", "Il testo sembra contenere una chiave, un token o una password: non lo salvo in memoria.")
    related = await find_related(db, owner, category, text)
    kind, existing = related if related is not None else (None, None)
    if kind == REL_DUPLICATE and existing.status != STATUS_REJECTED:
        raise _duplicate_error(existing)
    if kind == REL_CONFLICT:
        if on_conflict == ON_CONFLICT_ASK:
            raise _conflict_error(existing)
        if on_conflict == ON_CONFLICT_REPLACE:
            _overwrite(db, owner, existing, text, topic, ACTION_EDITED)
            await _commit_or_duplicate(db)
            return ManualResult(existing, "replaced")
        kind = existing = None  # keep_both: si salva come voce nuova
    if kind == REL_REFINES:
        _overwrite(db, owner, existing, text, topic, ACTION_EDITED)
        await _commit_or_duplicate(db)
        return ManualResult(existing, "updated")
    if await _live_count(db, owner) >= max_items:
        raise MemoryStoreError("limit_reached", f"Hai raggiunto il limite di {max_items} voci di memoria: eliminane qualcuna.")
    if existing is not None:  # lapide: l'utente cambia idea → torna attiva col testo appena scritto
        item = existing
        item.topic = None  # una lapide non porta con sé l'argomento vecchio: vale quello appena indicato
        _overwrite(db, owner, item, text, topic, ACTION_RESTORED)
        await _commit_or_duplicate(db)
        return ManualResult(item, "restored")
    item = MemoryItem(
        owner=owner, category=category, content=text, content_key=normalize_key(text), topic=topic,
        status=STATUS_ACTIVE, source=SOURCE_MANUAL,
    )
    db.add(item)
    await db.flush()
    _log(db, owner, item.id, ACTION_CREATED, ACTOR_USER, None, snapshot(item))
    await _commit_or_duplicate(db)
    return ManualResult(item, "created")


async def propose(
    db: AsyncSession, owner: str, *, category: str, content: str, topic: str | None = None,
    confidence: float | None = None, evidence: str | None = None, source_chat_id: str | None = None,
    max_items: int, max_chars: int,
) -> ProposalResult:
    """
    Proposta del Reflection Worker: nasce SEMPRE `pending`. Non solleva per i casi previsti (doppione,
    già rifiutata, limite, testo non valido o con segreti): restituisce l'esito.
    """
    try:
        check_category(category)
        text = clean_content(content, max_chars)
        topic = clean_topic(topic)
    except MemoryStoreError:
        return ProposalResult("invalid")
    if contains_secret(text):
        return ProposalResult("secret")
    related = await find_related(db, owner, category, text)
    if related is not None:
        kind, existing = related
        if kind == REL_CONFLICT:  # contraddice una voce viva: non si scrive nulla, decide l'utente (mai in silenzio)
            return ProposalResult("conflict", existing)
        if kind == REL_REFINES:  # più specifica di una voce viva: non si scrive nulla, decide chi chiama (mai in silenzio)
            return ProposalResult("refinement", existing)
        return ProposalResult("previously_rejected" if existing.status == STATUS_REJECTED else "duplicate", existing)
    if await _live_count(db, owner) >= max_items:
        return ProposalResult("limit_reached")
    note = " ".join(evidence.split())[:MAX_EVIDENCE_CHARS] if isinstance(evidence, str) and evidence.strip() else None
    score = None if confidence is None else max(0.0, min(1.0, float(confidence)))
    item = MemoryItem(
        owner=owner, category=category, content=text, content_key=normalize_key(text), topic=topic,
        status=STATUS_PENDING, source=SOURCE_REFLECTION, confidence=score, evidence=note, source_chat_id=source_chat_id,
    )
    db.add(item)
    await db.flush()
    _log(db, owner, item.id, ACTION_PROPOSED, ACTOR_REFLECTION, None, snapshot(item))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return ProposalResult("duplicate")
    return ProposalResult("created", item)


async def propose_replacement(
    db: AsyncSession, owner: str, *, target_id: str, content: str, topic: str | None = None,
    confidence: float | None = None, evidence: str | None = None, source_chat_id: str | None = None,
    max_items: int, max_chars: int,
) -> ProposalResult:
    """
    Proposta del Reflection Worker che SOSTITUISCE una voce attiva (fusione di due informazioni, aggiornamento di una
    voce superata, correzione di una contraddizione). Nasce `pending` con `supersedes_id`: la voce attiva resta
    com'è (e resta nel contesto del modello) finché l'utente non approva; all'approvazione viene eliminata.
    Non solleva per i casi previsti: restituisce l'esito (`invalid` se il bersaglio non esiste o non è attivo).
    """
    target = (await db.execute(
        select(MemoryItem).where(MemoryItem.id == target_id, MemoryItem.owner == owner)
    )).scalars().first()
    if target is None or target.status != STATUS_ACTIVE:
        return ProposalResult("invalid")
    try:
        text = clean_content(content, max_chars)
        topic = clean_topic(topic)
    except MemoryStoreError:
        return ProposalResult("invalid")
    if contains_secret(text):
        return ProposalResult("secret")
    if normalize_key(text) == target.content_key:
        return ProposalResult("duplicate", target)
    other = await find_duplicate(db, owner, target.category, text, exclude_id=target.id)
    if other is not None:
        return ProposalResult("previously_rejected" if other.status == STATUS_REJECTED else "duplicate", other)
    already = (await db.execute(
        select(MemoryItem).where(
            MemoryItem.owner == owner, MemoryItem.supersedes_id == target.id, MemoryItem.status == STATUS_PENDING)
    )).scalars().first()
    if already is not None:
        return ProposalResult("already_proposed", already)
    if await _live_count(db, owner) >= max_items:
        return ProposalResult("limit_reached")
    note = " ".join(evidence.split())[:MAX_EVIDENCE_CHARS] if isinstance(evidence, str) and evidence.strip() else None
    score = None if confidence is None else max(0.0, min(1.0, float(confidence)))
    item = MemoryItem(
        owner=owner, category=target.category, content=text, content_key=normalize_key(text),
        topic=topic if topic is not None else target.topic, status=STATUS_PENDING, source=SOURCE_REFLECTION,
        confidence=score, evidence=note, source_chat_id=source_chat_id, supersedes_id=target.id,
    )
    db.add(item)
    await db.flush()
    _log(db, owner, item.id, ACTION_PROPOSED, ACTOR_REFLECTION, None, snapshot(item))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return ProposalResult("duplicate")
    return ProposalResult("created", item)


async def supersede_targets(db: AsyncSession, owner: str, items: list[MemoryItem]) -> dict[str, str]:
    """Testo delle voci che le proposte sostitutive indicate in `items` sostituirebbero (id → testo)."""
    ids = {i.supersedes_id for i in items if i.supersedes_id}
    if not ids:
        return {}
    rows = await db.execute(select(MemoryItem.id, MemoryItem.content).where(MemoryItem.owner == owner, MemoryItem.id.in_(ids)))
    return {row[0]: row[1] for row in rows.all()}


async def update_item(
    db: AsyncSession, owner: str, item_id: str, fields: dict[str, Any], *, max_chars: int,
    on_conflict: str = ON_CONFLICT_ASK,
) -> MemoryItem:
    """
    Modifica testo, categoria e/o argomento di una voce attiva o in attesa (lo stato cambia solo con
    approva/rifiuta). `fields` contiene SOLO le chiavi da cambiare: `topic: None` cancella l'argomento.
    Se il nuovo testo contraddice un'altra voce viva: con `ask` errore `conflict`; con `replace` l'altra voce viene
    eliminata (registrato) e questa resta; con `keep_both` si salva comunque.
    """
    on_conflict = _check_on_conflict(on_conflict)
    item = await get_item(db, owner, item_id)
    if item.status == STATUS_REJECTED:
        raise MemoryStoreError("not_editable", "Una voce ignorata non si modifica: eliminala o aggiungila di nuovo.")
    before = snapshot(item)
    category = check_category(fields["category"]) if "category" in fields else item.category
    text = clean_content(fields["content"], max_chars) if "content" in fields else item.content
    topic = clean_topic(fields["topic"]) if "topic" in fields else item.topic
    if contains_secret(text):
        raise MemoryStoreError("secret", "Il testo sembra contenere una chiave, un token o una password: non lo salvo in memoria.")
    related = await find_related(db, owner, category, text, exclude_id=item.id)
    if related is not None and related[0] == REL_DUPLICATE:
        raise _duplicate_error(related[1])
    if (category, text, topic) == (item.category, item.content, item.topic):
        return item  # niente è cambiato: nessuna riga nel registro
    if related is not None and related[0] == REL_CONFLICT:
        if on_conflict == ON_CONFLICT_ASK:
            raise _conflict_error(related[1])
        if on_conflict == ON_CONFLICT_REPLACE:
            other = related[1]
            _log(db, owner, other.id, ACTION_DELETED, ACTOR_USER, snapshot(other), None)
            await db.execute(
                update(MemoryItem).where(MemoryItem.owner == owner, MemoryItem.supersedes_id == other.id).values(supersedes_id=None)
            )
            await db.delete(other)
    item.category, item.content, item.content_key, item.topic = category, text, normalize_key(text), topic
    item.updated_at = _utcnow()
    _log(db, owner, item.id, ACTION_EDITED, ACTOR_USER, before, snapshot(item))
    await _commit_or_duplicate(db)
    return item


async def approve(db: AsyncSession, owner: str, item_id: str) -> MemoryItem:
    """Una proposta in attesa diventa attiva (da qui entra nel contesto del modello)."""
    item = await get_item(db, owner, item_id)
    if item.status != STATUS_PENDING:
        raise MemoryStoreError("not_pending", "Questa voce non è in attesa di approvazione.")
    before = snapshot(item)
    if item.supersedes_id:  # proposta sostitutiva: la voce vecchia esce di scena (registrato), se c'è ancora
        target = (await db.execute(
            select(MemoryItem).where(MemoryItem.id == item.supersedes_id, MemoryItem.owner == owner)
        )).scalars().first()
        if target is not None:
            _log(db, owner, target.id, ACTION_DELETED, ACTOR_USER, snapshot(target), None)
            await db.delete(target)
        item.supersedes_id = None
    item.status = STATUS_ACTIVE
    item.updated_at = _utcnow()
    _log(db, owner, item.id, ACTION_APPROVED, ACTOR_USER, before, snapshot(item))
    await db.commit()
    return item


async def reject(db: AsyncSession, owner: str, item_id: str) -> MemoryItem:
    """Una proposta in attesa viene ignorata: resta come lapide e non verrà riproposta."""
    item = await get_item(db, owner, item_id)
    if item.status != STATUS_PENDING:
        raise MemoryStoreError("not_pending", "Questa voce non è in attesa di approvazione.")
    before = snapshot(item)
    item.status = STATUS_REJECTED
    item.supersedes_id = None  # la lapide non punta più a nulla: la voce attiva resta com'è
    item.updated_at = _utcnow()
    _log(db, owner, item.id, ACTION_REJECTED, ACTOR_USER, before, snapshot(item))
    await db.flush()
    await _prune_tombstones(db, owner)
    await db.commit()
    return item


async def delete_item(db: AsyncSession, owner: str, item_id: str) -> None:
    """Cancella definitivamente la voce (anche una lapide: la frase potrà essere riproposta). Il registro resta."""
    item = await get_item(db, owner, item_id)
    _log(db, owner, item.id, ACTION_DELETED, ACTOR_USER, snapshot(item), None)
    # Le proposte che volevano sostituire questa voce restano come proposte normali (non puntano più a nulla).
    await db.execute(
        update(MemoryItem).where(MemoryItem.owner == owner, MemoryItem.supersedes_id == item.id).values(supersedes_id=None)
    )
    await db.delete(item)
    await db.commit()
