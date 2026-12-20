"""
Retriever unico della conoscenza (Blocco R1): UNA ricerca che sa usare tutti gli strati che un documento ha.

Strati (per ogni documento nel perimetro, in base a ciò che esiste davvero):
- L0 «Base»  — i pezzi indicizzati in Qdrant (ricerca ibrida, reranker, soglie): c'è per ogni documento caricato.
- L1 «Mappa» — l'analisi del documento (indice per pagina): serve a orientarsi e a sapere DOVE guardare.
- L2 «Grafo» — entità, relazioni e brani del grafo della conoscenza, se il documento (o la fonte) è stato indicizzato.

Il perimetro è dato dal chiamante: `documents` (nomi o id dei documenti scelti), oppure `source_id` (una fonte del grafo:
documento o file di progetto), oppure niente = tutto ciò che l'utente ha. Un documento senza grafo né mappa si cerca con la
sola base, quindi con un corpus «solo L0» il comportamento è quello di sempre.

Garanzie:
- il testo restituito è di terzi: `kg_retrieve.harden` neutralizza i tag del protocollo e marca `tainted`/`suspect`;
- tutto è per utente: i documenti si leggono con `Document.user_id`, il grafo con `owner`;
- nessuna ricerca inventa: se nessun brano nomina qualcosa della domanda (e non c'è un reranker che li giudichi) il risultato è
  «non trovato», con l'invito a non rispondere a memoria (la ricerca vettoriale restituisce sempre i vicini più prossimi,
  anche se non c'entrano nulla);
- un guasto di uno strato non ferma gli altri: diventa un avviso nel risultato;
- nessuna richiesta al modello e nessun costo.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlmodel import select

from app.core.logging_config import get_logger
from app.models.database_models import DOC_STATUS_INDEXED, Document, User
from app.models.knowledge_models import KIND_DOCUMENT, STATUS_READY
from app.services import context as ctx_svc, evidence_check, kg_retrieve, kg_store, study_generate as sg
from app.services.search import SearchFilters

logger = get_logger("retrieval")

L0, L1, L2 = "L0", "L1", "L2"
ORDER = (L0, L2, L1)          # a parità, prima il testo originale, poi il grafo, poi la Mappa
MIN_QUERY_CHARS = 2
MAP_SCORE_CAP = 0.99

# Parole di una domanda che non dicono DI COSA si parla («cosa dicono i miei appunti su X»): non contano per il controllo lessicale.
_QUESTION_STOP = frozenset(
    "dicono appunti documenti documento spiega spiegami parla parlano scritto scritta scritti presente presenti sezione capitolo "
    "capitoli cerca cercami trova trovami dimmi dammi quello quella quelli quelle ultime ultimi novità cosa come quando perché "
    "confronta confrontami confrontare dicono novita ultime recenti online internet parlami descrivi descrivimi raccontami analizza analizzami puoi vorrei vuole voglio fammi mostra mostrami riassumi riassunto confronta confrontami differenza differenze tutto tutti tutta".split()
)


class RetrievalError(ValueError):
    """Perimetro non valido (documento o fonte inesistente, domanda vuota). `code` è per l'audit; il messaggio è per il modello."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class RetrievalDeps:
    """Ciò che serve alla ricerca. Nei test si sostituisce con versioni finte."""

    store: Any                 # QdrantStore dei documenti
    embedder: Any
    reranker: Any | None
    doc_factory: Any           # sessionmaker del database principale (utenti e documenti)
    kg_factory: Any | None     # sessionmaker del database del grafo (None = grafo non disponibile)
    vectors: Any | None        # vettori del grafo (None = ricerca lessicale)


@dataclass
class DocInfo:
    id: str
    filename: str
    map_text: str                 # analisi del documento ("" = nessuna Mappa)
    graph_source_id: str | None   # fonte `ready` del grafo di questo documento


# ------------------------------------------------------------------ controllo lessicale

def query_tokens(query: str, ignore: frozenset[str] = frozenset()) -> list[str]:
    """Parole che dicono di cosa tratta la domanda (≥5 lettere, senza parole vuote né da domanda né `ignore`)."""
    return [t for t in sg.topic_tokens(query) if t not in _QUESTION_STOP and t not in ignore]


def filename_tokens(names: list[str]) -> frozenset[str]:
    """Parole dei nomi dei file nel perimetro: nominare il file («parlami del file X») non dice di cosa si parla DENTRO il file."""
    return frozenset(t for n in names for t in sg.topic_tokens(n))


def covers_query(query: str, texts: list[str], ignore: frozenset[str] = frozenset()) -> bool:
    """I testi nominano almeno un terzo (min. una) delle parole significative della domanda. Una domanda senza parole
    significative non si può giudicare: si procede."""
    tokens = query_tokens(query, ignore)
    if not tokens:
        return True
    haystack = " ".join(texts).casefold()
    hits = sum(sg.word_hit(t, haystack) for t in tokens)
    return hits >= max(1, len(tokens) // 3)


# ------------------------------------------------------------------ perimetro

def _match_documents(refs: list[str], docs: list[Document]) -> list[Document]:
    out: list[Document] = []
    for ref in refs:
        key = ref.strip().casefold()
        found = next((d for d in docs if d.id == ref.strip()), None)
        if found is None:
            exact = [d for d in docs if d.filename.casefold() == key]
            partial = [d for d in docs if key and key in d.filename.casefold()]
            if len(exact) == 1:
                found = exact[0]
            elif not exact and len(partial) == 1:
                found = partial[0]
            elif len(exact) > 1 or len(partial) > 1:
                names = ", ".join(f"«{d.filename}»" for d in (exact or partial)[:8])
                raise RetrievalError("ambiguous", f"«{ref}» corrisponde a più documenti ({names}): indica il nome completo o l'id.")
        if found is None:
            names = ", ".join(f"«{d.filename}»" for d in docs[:12]) or "nessuno"
            raise RetrievalError("not_found", f"Documento non trovato: «{ref}». Documenti caricati e consultabili: {names}.")
        if found not in out:
            out.append(found)
    return out


async def load_scope(
    owner: str, settings, deps: RetrievalDeps, refs: list[str] | None,
) -> tuple[str | None, list[DocInfo], list[str]]:
    """(id utente, documenti nel perimetro con gli strati che hanno, avvisi). Senza `refs` sono tutti i documenti consultabili."""
    notices: list[str] = []
    async with deps.doc_factory() as db:
        user = (await db.execute(select(User).where(User.username == owner))).scalars().first()
        if user is None:
            return None, [], notices
        docs = list((await db.execute(
            select(Document).where(Document.user_id == user.id, Document.status == DOC_STATUS_INDEXED, Document.source_kind.is_(None)).order_by(Document.filename)
        )).scalars().all())
    chosen = _match_documents(refs, docs) if refs else docs

    graph_by_doc: dict[str, str] = {}
    if settings.KNOWLEDGE_ENABLED and deps.kg_factory is not None and chosen:
        try:
            async with deps.kg_factory() as kdb:
                for src in await kg_store.list_sources(kdb, owner):
                    if src.kind == KIND_DOCUMENT and src.status == STATUS_READY:
                        graph_by_doc[src.ref] = src.id
        except Exception as exc:  # noqa: BLE001 - il grafo non raggiungibile non ferma la ricerca nei documenti
            logger.warning("Grafo non raggiungibile per il perimetro (%s: %s).", type(exc).__name__, exc)
            notices.append("Il grafo della conoscenza non è raggiungibile: uso gli altri strati.")
    infos = [DocInfo(d.id, d.filename, (d.analysis or "").strip(), graph_by_doc.get(d.id)) for d in chosen]
    return user.id, infos, notices


# ------------------------------------------------------------------ strati

def _evidence(layer: str, source: str, where: str, text: str, score: float) -> dict[str, Any]:
    return {"layer": layer, "source": source, "where": where, "text": text, "score": round(float(score), 3)}


async def _layer_base(
    *, owner_id: str, query: str, settings, deps: RetrievalDeps, doc_ids: list[str] | None, ignore: frozenset[str] = frozenset(),
) -> tuple[list[dict], str | None]:
    """L0: la ricerca dei documenti di sempre (`context.retrieve_sources`), con le sue soglie e il reranker."""
    top_k = settings.RETRIEVAL_L0_TOP_K or settings.CONTEXT_DOC_TOP_K
    filters = SearchFilters(doc_ids=list(doc_ids)) if doc_ids else None
    try:
        async with deps.doc_factory() as db:
            status, sources, detail = await ctx_svc.retrieve_sources(
                db=db, user_id=owner_id, query=query, filters=filters, store=deps.store, embedder=deps.embedder,
                top_k=top_k, min_similarity=settings.SEARCH_MIN_SIMILARITY, relative_margin=settings.SEARCH_RELATIVE_MARGIN,
                reranker=deps.reranker, rerank_candidates=settings.RERANK_CANDIDATES, rerank_min_score=settings.RERANKER_MIN_SCORE,
            )
    except Exception as exc:  # noqa: BLE001 - retrieve_sources non solleva, ma una sessione guasta sì
        logger.warning("Strato L0 non disponibile (%s: %s).", type(exc).__name__, exc)
        return [], "La ricerca nei documenti non è disponibile in questo momento."
    if status == ctx_svc.DOCS_UNAVAILABLE:
        return [], "La ricerca nei documenti non è disponibile in questo momento."
    out = [
        _evidence(L0, s.filename, f"pagina {s.pagina}", s.text, s.relevance if s.relevance is not None else s.similarity)
        for s in sources
    ]
    # Il reranker giudica già la pertinenza; senza, la ricerca vettoriale restituisce sempre dei vicini: si controlla il testo.
    if out and deps.reranker is None and settings.RETRIEVAL_LEXICAL_GATE and not covers_query(query, [e["text"] for e in out], ignore):
        return [], None
    return out, None


async def _layer_graph(
    *, owner: str, query: str, mode: str, hops: int | None, settings, deps: RetrievalDeps, targets: list[str | None],
    ignore: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any] | None, str | None]:
    """L2: `kg_retrieve.search` su ogni fonte indicata (None = tutto il grafo), risultati uniti per nome."""
    if not targets:
        return None, None
    merged: dict[str, Any] = {"entities": {}, "relations": {}, "evidence": [], "method": None, "sources": []}
    notices: list[str] = []
    for target in targets:
        try:
            res = await kg_retrieve.search(
                owner, query, mode=mode, hops=hops, settings=settings, factory=deps.kg_factory, vectors=deps.vectors, source_id=target,
            )
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - grafo/Qdrant guasti: si ripiega sugli altri strati
            logger.warning("Strato L2 non disponibile (%s: %s).", type(exc).__name__, exc)
            return None, "La ricerca nel grafo non è disponibile in questo momento."
        merged["method"] = merged["method"] or res.get("method")
        if res.get("notice"):
            notices.append(res["notice"])
        if res.get("source"):
            merged["sources"].append(res["source"]["title"])
        for ent in res.get("entities", []):
            old = merged["entities"].get(ent["name"])
            if old is None or ent["score"] > old["score"]:
                merged["entities"][ent["name"]] = ent
        for rel in res.get("relations", []):
            key = (rel["a"], rel["b"])
            old = merged["relations"].get(key)
            if old is None or rel["score"] > old["score"]:
                merged["relations"][key] = rel
        merged["evidence"].extend(res.get("evidence", []))
    entities = sorted(merged["entities"].values(), key=lambda e: -e["score"])
    relations = sorted(merged["relations"].values(), key=lambda r: -r["score"])
    evidence = sorted(merged["evidence"], key=lambda e: -e["score"])
    if merged["method"] == "vettoriale":
        # Per somiglianza i «vicini» ci sono sempre, anche se non c'entrano: sotto soglia sono rumore, e con loro i brani collegati.
        floor = settings.RETRIEVAL_GRAPH_MIN_SCORE
        entities = [e for e in entities if e["score"] >= floor]
        relations = [r for r in relations if r["score"] >= floor]
        if not entities:
            relations, evidence = [], []
    if not (entities or evidence):
        return None, "; ".join(dict.fromkeys(notices)) or None
    # Per le fonti i vicini vettoriali ci sono sempre: se nulla nomina la domanda, il grafo non ha niente di pertinente.
    if merged["method"] == "vettoriale" and settings.RETRIEVAL_LEXICAL_GATE:
        names = [e["name"] for e in entities] + [e.get("description", "") for e in entities] + [e["text"] for e in evidence]
        if not covers_query(query, names, ignore):
            return None, None
    return {
        "method": merged["method"], "entities": entities, "relations": relations, "evidence": evidence,
        "titles": merged["sources"],
    }, "; ".join(dict.fromkeys(notices)) or None


def _layer_map(
    query: str, infos: list[DocInfo], settings, ignore: frozenset[str] = frozenset(), scoped: bool = False,
) -> list[dict]:
    """L1: righe dell'analisi che nominano la domanda («p. 3-5 — Argomento…»): dicono DOVE guardare.
    Domanda sul file intero («parlami del file X»: nessuna parola di argomento) su file indicati: il riassunto della mappa."""
    tokens = query_tokens(query, ignore)
    if not tokens:
        if not scoped:
            return []
        out = []
        for info in infos:
            head = [ln.strip() for ln in (info.map_text or "").splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "p.", "- p."))][:3]
            if head:
                out.append(_evidence(L1, info.filename, "Mappa", "\n".join(head), MAP_SCORE_CAP))
        return out
    out: list[dict] = []
    for info in infos:
        if not info.map_text:
            continue
        scored: list[tuple[int, int, str]] = []
        for pos, raw in enumerate(info.map_text.splitlines()):
            line = raw.strip(" -*\t")
            if len(line) < 12 or line.startswith("#"):
                continue
            hits = sum(sg.word_hit(t, line.casefold()) for t in tokens)
            if hits:
                scored.append((-hits, pos, line))
        if not scored:
            continue
        scored.sort()
        picked = sorted(scored[: settings.RETRIEVAL_MAP_MAX_LINES], key=lambda x: x[1])
        best = -scored[0][0]
        out.append(_evidence(L1, info.filename, "Mappa", "\n".join(p[2] for p in picked), min(MAP_SCORE_CAP, best / len(tokens))))
    return out


# ------------------------------------------------------------------ unione

def _merge(layers: dict[str, list[dict]], limit: int) -> list[dict]:
    """Prende a turno un brano per strato (L0, L2, L1) fino a `limit`, senza doppioni."""
    queues = {name: list(items) for name, items in layers.items()}
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    while len(out) < limit and any(queues.values()):
        for name in ORDER:
            q = queues.get(name)
            while q:
                item = q.pop(0)
                key = (item["source"], item["where"], item["text"][:80])
                if key in seen:
                    continue
                seen.add(key)
                out.append(item)
                break
            if len(out) >= limit:
                break
    return out


# ------------------------------------------------------------------ API

MAX_SCOPE_SOURCES = 10      # fonti del grafo al massimo in un perimetro scelto dall'utente


async def retrieve(
    *, owner: str, query: str, settings, deps: RetrievalDeps,
    documents: list[str] | None = None, source_id: str | None = None, mode: str = "hybrid", hops: int | None = None,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    """Risultato completo, già neutralizzato (`harden`) ma NON ridotto al budget (vedi `kg_retrieve.fit_budget`).
    Solleva `RetrievalError` per un perimetro non valido; ogni altro guasto diventa un avviso."""
    query = (query or "").strip()
    if len(query) < MIN_QUERY_CHARS:
        raise RetrievalError("invalid_arguments", "La domanda di ricerca è vuota.")
    if mode not in kg_retrieve.MODES:
        raise RetrievalError("invalid_arguments", f"Modalità sconosciuta: {mode!r} (ammesse: {', '.join(kg_retrieve.MODES)}).")
    if documents and source_id:
        raise RetrievalError("invalid_arguments", "Indica i documenti OPPURE una fonte del grafo, non entrambi.")

    if sources and source_id:
        raise RetrievalError("invalid_arguments", "Indica `source_id` (una fonte) OPPURE `sources` (più fonti), non entrambi.")
    graph_enabled = bool(settings.KNOWLEDGE_ENABLED and deps.kg_factory is not None)

    # Più fonti del grafo scelte dall'utente (file/cartelle di progetto): si cerca solo nel loro grafo. Una fonte che è un
    # documento caricato si tratta come «documento scelto» (così anche L0 e L1 si limitano a lui).
    scope_sources: list[Any] = []
    extra_targets: list[str] = []
    if sources:
        if not graph_enabled:
            raise RetrievalError("knowledge_disabled", "Il grafo della conoscenza è disattivato: le fonti del grafo non si possono cercare.")
        for ref in list(dict.fromkeys(sources))[:MAX_SCOPE_SOURCES]:
            try:
                found = await kg_retrieve.resolve_source(owner, ref, deps.kg_factory)
            except ValueError as exc:
                raise RetrievalError("source_not_found", str(exc)) from exc
            scope_sources.append(found)
            if found.kind == KIND_DOCUMENT:
                documents = [*(documents or []), found.ref]
            else:
                extra_targets.append(found.id)

    owner_id, infos, notices = await load_scope(owner, settings, deps, documents)
    if extra_targets and not documents:
        infos = []                                    # solo fonti di progetto: nessun documento nel perimetro

    named_in_query = False
    if not documents and not source_id and not scope_sources:
        # «parlami del file X.txt»: se la domanda nomina un documento per nome, la ricerca si limita a quello.
        qcf = query.casefold()
        named = [i for i in infos if len(i.filename) >= 4 and (
            i.filename.casefold() in qcf or (len(i.filename.rsplit(".", 1)[0]) >= 8 and i.filename.rsplit(".", 1)[0].casefold() in qcf))]
        if named:
            infos, documents, named_in_query = named, [i.filename for i in named], True

    source = None
    if source_id:
        if not graph_enabled:
            raise RetrievalError("knowledge_disabled", "Il grafo della conoscenza è disattivato: una fonte del grafo non si può cercare.")
        try:
            source = await kg_retrieve.resolve_source(owner, source_id, deps.kg_factory)
        except ValueError as exc:
            raise RetrievalError("source_not_found", str(exc)) from exc
        if source.kind == KIND_DOCUMENT:
            infos = [i for i in infos if i.id == source.ref]      # la fonte è un documento: anche L0 e L1 si limitano a lui
        else:
            infos = []                                            # file di progetto: solo il grafo

    scoped = bool(documents) or source is not None or bool(scope_sources)
    available = {
        L0: len(infos), L1: sum(1 for i in infos if i.map_text), L2: sum(1 for i in infos if i.graph_source_id),
    }

    # --- L2: quali fonti del grafo
    targets: list[str | None] = []
    if graph_enabled:
        if source is not None:
            targets = [source.id]
        elif documents or extra_targets:
            targets = [i.graph_source_id for i in infos if i.graph_source_id][: settings.RETRIEVAL_MAX_GRAPH_SOURCES] if documents else []
            targets += [t for t in extra_targets if t not in targets]
        else:
            try:
                async with deps.kg_factory() as kdb:
                    has_ready = any(s.status == STATUS_READY for s in await kg_store.list_sources(kdb, owner))
            except Exception:  # noqa: BLE001
                has_ready = False
            targets = [None] if has_ready else []
        if source is None and not documents and not extra_targets:
            available[L2] = max(available[L2], 1 if targets else 0)
        elif extra_targets:
            available[L2] += len(extra_targets)

    layers: dict[str, list[dict]] = {L0: [], L1: [], L2: []}
    graph: dict[str, Any] | None = None
    ignore = filename_tokens([i.filename for i in infos]) if scoped else frozenset()

    if infos and owner_id is not None:
        l0, note = await _layer_base(
            owner_id=owner_id, query=query, settings=settings, deps=deps, doc_ids=[i.id for i in infos] if scoped else None, ignore=ignore,
        )
        layers[L0] = l0
        if note:
            notices.append(note)
        layers[L1] = _layer_map(query, infos, settings, ignore, scoped)
        if layers[L1] and settings.RETRIEVAL_LEXICAL_GATE and not covers_query(query, [e["text"] for e in layers[L1]], ignore):
            layers[L1] = []

    if targets:
        try:
            graph, note = await _layer_graph(
                owner=owner, query=query, mode=mode, hops=hops, settings=settings, deps=deps, targets=targets, ignore=ignore,
            )
        except ValueError as exc:
            raise RetrievalError("invalid_arguments", str(exc)) from exc
        if note:
            notices.append(note)
        if graph:
            layers[L2] = [_evidence(L2, e["source"], e["where"], e["text"], e["score"]) for e in graph["evidence"]]

    evidence = _merge(layers, settings.RETRIEVAL_MAX_EVIDENCE)
    # 10.4 — «i passaggi bastano?»: solo cautela (un avviso), mai scarto; fail-open (nessuna chiave/errore → nessun avviso).
    sufficiency = await evidence_check.check(settings, query, evidence) if evidence else None
    if sufficiency is not None and sufficiency.warn:
        notices.append(evidence_check.NOTICE)
    used = [name for name in (L0, L2, L1) if any(e["layer"] == name for e in evidence)]
    if graph and graph["entities"] and L2 not in used:
        used.append(L2)

    result: dict[str, Any] = {
        "query": query,
        "found": bool(evidence or (graph and graph["entities"])),
        "scope": {
            "documents": [i.filename for i in infos] if scoped else "tutti",
            "graph_source": (source.title if source is not None else None),
            **({"graph_sources": [x.title for x in scope_sources]} if scope_sources else {}),
        },
        "layers": {"available": available, "used": used},
    }
    if named_in_query:
        result["scope"]["matched_by_name"] = True   # il perimetro viene dal nome del file scritto nella domanda
    if graph:
        result["method"] = graph["method"]
        result["entities"] = graph["entities"][: settings.KG_SEARCH_TOP_ENTITIES]
        result["relations"] = graph["relations"][: settings.KG_SEARCH_TOP_RELATIONS]
    result["evidence"] = evidence
    if sufficiency is not None and sufficiency.checked:
        result["sufficiency"] = sufficiency.as_dict()
    if notices:
        result["notice"] = " ".join(dict.fromkeys(n for n in notices if n))
    if not result["found"]:
        if not infos and not targets:
            result["message"] = "Non ci sono documenti consultabili né fonti del grafo nel perimetro indicato."
        else:
            result["message"] = (
                "Nessun passaggio pertinente per questa domanda nei documenti e nel grafo. Non rispondere a memoria come se "
                "fosse nei file dell'utente: dillo chiaramente, oppure prova con altre parole chiave."
            )
    return kg_retrieve.harden(result)


async def chat_graph(
    *, owner: str, query: str, settings, deps: RetrievalDeps, doc_ids: list[str] | None,
) -> dict[str, Any] | None:
    """L2 per la rotta RAG: il grafo dei documenti che la chat consulta (`doc_ids`; None = tutta la raccolta).
    Stesse regole dell'agente (soglia, controllo lessicale, `harden`). Mai un'eccezione: senza grafo pertinente restituisce None."""
    query = (query or "").strip()
    if len(query) < MIN_QUERY_CHARS or not (settings.KNOWLEDGE_ENABLED and settings.RETRIEVAL_UNIFIED and settings.RETRIEVAL_RAG_GRAPH):
        return None
    if deps.kg_factory is None:
        return None
    try:
        _owner_id, infos, _notices = await load_scope(owner, settings, deps, doc_ids or None)
        if doc_ids:
            targets: list[str | None] = [i.graph_source_id for i in infos if i.graph_source_id][: settings.RETRIEVAL_MAX_GRAPH_SOURCES]
            ignore = filename_tokens([i.filename for i in infos])
        else:
            async with deps.kg_factory() as kdb:
                has_ready = any(s.status == STATUS_READY for s in await kg_store.list_sources(kdb, owner))
            targets, ignore = ([None] if has_ready else []), frozenset()
        graph, _note = await _layer_graph(
            owner=owner, query=query, mode="hybrid", hops=None, settings=settings, deps=deps, targets=targets, ignore=ignore,
        )
    except Exception as exc:  # noqa: BLE001 - il grafo è un di più: la chat prosegue con i passaggi
        logger.warning("Grafo non disponibile per la rotta RAG (%s: %s).", type(exc).__name__, exc)
        return None
    if not graph:
        return None
    graph["entities"] = graph["entities"][: settings.KG_SEARCH_TOP_ENTITIES]
    graph["relations"] = graph["relations"][: settings.KG_SEARCH_TOP_RELATIONS]
    graph["evidence"] = graph["evidence"][: settings.RETRIEVAL_MAX_EVIDENCE]
    return kg_retrieve.harden(graph)
