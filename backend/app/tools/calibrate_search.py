"""
Calibra la soglia di pertinenza (SEARCH_MIN_SIMILARITY) sui TUOI documenti.

    docker compose exec backend python -m app.tools.calibrate_search domande.txt

Il file contiene una domanda per riga. Le righe vuote e i commenti ("# ...") sono ignorati.
Le domande sono "in tema" (la risposta è nei documenti) fino alla riga "# fuori contesto":
da lì in poi sono domande a cui i documenti NON rispondono. Esempio:

    Cos'è un autovalore?
    Qual è il primo giorno del cronoprogramma?
    # fuori contesto
    Quanti pesci ci sono in mare?
    Chi ha scritto il codice napoleonico?

Per ogni domanda stampa la similarità del primo risultato (la stessa che vedi in /search),
il documento e la pagina. Alla fine propone una soglia: separa i due gruppi favorendo la
sensibilità (è peggio perdere una risposta vera che mostrare un passaggio in più).

Se RERANKER_MODEL è impostato, misura anche il punteggio di pertinenza del reranker (0..1) e
propone RERANKER_MIN_SCORE; con --no-rerank lo salta. Le domande si misurano intere: nella chat le
domande composte vengono anche scomposte, quindi lì i risultati possono essere migliori.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from dataclasses import dataclass

IN_TOPIC = "in tema"
OFF_TOPIC = "fuori"
_OFF_MARKER = re.compile(r"^#\s*fuori\s+contesto\b", re.IGNORECASE)
RECALL_BIAS = 1 / 3  # la soglia sta a 1/3 dello scarto sopra il miglior caso fuori contesto
MIN_RELIABLE_MARGIN = 0.05  # sotto questo scarto i due gruppi sono "separati" solo per rumore
WEAK_MARGIN_SAFETY = 0.05  # in quel caso la soglia sta così sotto la peggiore domanda in tema


@dataclass(frozen=True)
class Question:
    text: str
    kind: str  # IN_TOPIC | OFF_TOPIC


@dataclass(frozen=True)
class Measurement:
    question: Question
    similarity: float | None  # None: nessun risultato
    where: str  # "file.pdf p.3"
    relevance: float | None = None  # punteggio del reranker del miglior candidato (se usato)
    where_relevance: str = ""  # passaggio scelto dal reranker


@dataclass(frozen=True)
class Recommendation:
    threshold: float | None
    separated: bool
    message: str
    weak: bool = False  # separati, ma con scarto troppo piccolo per fidarsi


def parse_questions(text: str) -> list[Question]:
    kind = IN_TOPIC
    questions: list[Question] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        if _OFF_MARKER.match(line):
            kind = OFF_TOPIC
            continue
        if line.startswith("#"):
            continue
        questions.append(Question(line, kind))
    return questions


def recommend_threshold(measurements: list[Measurement], attr: str = "similarity") -> Recommendation:
    """Soglia consigliata sulla colonna `attr` ("similarity" = coseno, "relevance" = reranker)."""
    inside = [getattr(m, attr) for m in measurements if m.question.kind == IN_TOPIC and getattr(m, attr) is not None]
    outside = [getattr(m, attr) for m in measurements if m.question.kind == OFF_TOPIC and getattr(m, attr) is not None]
    if not inside:
        return Recommendation(None, False, "Servono almeno una domanda in tema con un risultato.")
    if not outside:
        return Recommendation(
            None, False,
            "Servono anche domande fuori contesto (dopo la riga '# fuori contesto') per fissare una soglia.",
        )
    worst_in, best_off = min(inside), max(outside)
    if worst_in > best_off and worst_in - best_off < MIN_RELIABLE_MARGIN:
        threshold = round(max(worst_in - WEAK_MARGIN_SAFETY, 0.0), 3)
        leaked = sum(1 for s in outside if s >= threshold)
        return Recommendation(
            threshold, True,
            f"ATTENZIONE: scarto minimo ({worst_in - best_off:.3f}): peggiore in tema {worst_in:.3f}, migliore "
            f"fuori contesto {best_off:.3f}. Una soglia al punto di separazione sarebbe instabile (basta "
            f"riformulare una domanda). Soglia prudente: {threshold}, che non perde le risposte vere ma lascia "
            f"passare {leaked} domande su {len(outside)} fuori contesto: la soglia da sola non basta, il modello "
            f"deve poter dire 'non è nei documenti'.",
            weak=True,
        )
    if worst_in > best_off:
        threshold = round(best_off + (worst_in - best_off) * RECALL_BIAS, 3)
        return Recommendation(
            threshold, True,
            f"I gruppi sono separati (scarto {worst_in - best_off:.3f}): peggiore in tema {worst_in:.3f}, "
            f"migliore fuori contesto {best_off:.3f}. Soglia consigliata: {threshold}",
        )
    threshold = round(max(worst_in - 0.005, 0.0), 3)
    leaked = sum(1 for s in outside if s >= threshold)
    return Recommendation(
        threshold, False,
        f"ATTENZIONE: i gruppi si sovrappongono (peggiore in tema {worst_in:.3f} <= migliore fuori contesto "
        f"{best_off:.3f}). Una soglia che non perde nessuna risposta vera ({threshold}) lascia passare "
        f"{leaked} domande su {len(outside)} fuori contesto. Valuta se bastano più domande o riformularle.",
    )


def format_report(
    measurements: list[Measurement],
    recommendation: Recommendation,
    rerank_recommendation: Recommendation | None = None,
) -> str:
    with_rerank = any(m.relevance is not None for m in measurements)
    head = f"{'#':>2}  {'tipo':<8} {'similarity':>10}  "
    if with_rerank:
        head += f"{'rilevanza':>9}  "
    lines = [head + f"{'primo risultato':<34} domanda"]
    for i, m in enumerate(measurements, start=1):
        sim = "—" if m.similarity is None else f"{m.similarity:.3f}"
        question = m.question.text if len(m.question.text) <= 60 else m.question.text[:57] + "..."
        row = f"{i:>2}  {m.question.kind:<8} {sim:>10}  "
        if with_rerank:
            row += f"{'—' if m.relevance is None else format(m.relevance, '.3f'):>9}  "
        where = m.where_relevance if with_rerank and m.where_relevance else m.where
        lines.append(row + f"{where[:34]:<34} {question}")
    lines.append("")
    lines.append("Coseno (SEARCH_MIN_SIMILARITY): " + recommendation.message)
    if recommendation.threshold is not None:
        lines.append(f"Imposta nel .env:  SEARCH_MIN_SIMILARITY={recommendation.threshold}")
    if rerank_recommendation is not None:
        lines.append("")
        lines.append("Reranker (RERANKER_MIN_SCORE): " + rerank_recommendation.message)
        if rerank_recommendation.threshold is not None:
            lines.append(f"Imposta nel .env:  RERANKER_MIN_SCORE={rerank_recommendation.threshold}")
    return "\n".join(lines)


async def measure(questions: list[Question], username: str | None, use_reranker: bool = True) -> list[Measurement]:
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.database import async_session_factory
    from app.models.database_models import DOC_STATUS_INDEXED, Document, User
    from app.services.embeddings import get_embedder
    from app.services.qdrant_store import get_qdrant_store
    from app.services.reranker import get_reranker
    from app.services.search import hybrid_search

    async with async_session_factory() as db:
        user_stmt = select(User).where(User.username == username) if username else select(User)
        user = (await db.execute(user_stmt)).scalars().first()
        if user is None:
            raise SystemExit("Utente non trovato nel database.")
        doc_ids = list(
            (await db.execute(
                select(Document.id).where(Document.user_id == user.id, Document.status == DOC_STATUS_INDEXED)
            )).scalars().all()
        )
    if not doc_ids:
        raise SystemExit("Nessun documento indicizzato: carica o reindicizza i PDF prima di calibrare.")

    settings = get_settings()
    store, embedder = get_qdrant_store(), get_embedder()
    reranker = get_reranker() if use_reranker else None
    print(f"Modello {settings.EMBEDDING_MODEL}, {len(doc_ids)} documenti indicizzati. Carico il modello…")
    if reranker is not None:
        print(f"Reranker {settings.RERANKER_MODEL}: lo carico (al primo uso scarica ~1 GB).")
    elif use_reranker:
        print("Reranker non configurato (RERANKER_MODEL vuoto): misuro solo il coseno.")
    results: list[Measurement] = []
    for question in questions:
        # La soglia agisce sul coseno di OGNI candidato, non solo del primo per RRF: si misura
        # quindi il massimo coseno tra tutti i candidati fusi.
        top = await hybrid_search(
            store=store, embedder=embedder, query=question.text, user_id=user.id,
            allowed_doc_ids=doc_ids, top_k=50, candidates=50, min_similarity=0.0,
        )
        if not top:
            results.append(Measurement(question, None, "—"))
            continue
        best = max(top, key=lambda h: h.similarity)
        where = f"{best.filename} p.{best.pagina}"
        if reranker is None:
            results.append(Measurement(question, best.similarity, where))
            continue
        # Stessi candidati che il reranker vedrebbe nella chat: i primi per ricerca ibrida.
        candidates = sorted(top, key=lambda h: -h.score)[: max(settings.RERANK_CANDIDATES, settings.CONTEXT_DOC_TOP_K)]
        scores = await reranker.score(question.text, [h.text for h in candidates])
        pick = max(range(len(candidates)), key=lambda i: scores[i])
        results.append(Measurement(
            question, best.similarity, where, relevance=scores[pick],
            where_relevance=f"{candidates[pick].filename} p.{candidates[pick].pagina}",
        ))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Calibra SEARCH_MIN_SIMILARITY sui tuoi documenti.")
    parser.add_argument("file", help="file di testo con le domande (una per riga)")
    parser.add_argument("--username", help="utente (default: il primo)")
    parser.add_argument("--no-rerank", action="store_true", help="non misurare il reranker, anche se configurato")
    args = parser.parse_args(argv)
    try:
        with open(args.file, encoding="utf-8") as fh:
            questions = parse_questions(fh.read())
    except OSError as exc:
        print(f"Impossibile leggere {args.file}: {exc}", file=sys.stderr)
        return 2
    if not questions:
        print("Il file non contiene domande.", file=sys.stderr)
        return 2
    measurements = asyncio.run(measure(questions, args.username, use_reranker=not args.no_rerank))
    rerank_rec = (
        recommend_threshold(measurements, "relevance") if any(m.relevance is not None for m in measurements) else None
    )
    print()
    print(format_report(measurements, recommend_threshold(measurements), rerank_rec))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
