"""
Domande posizionali (Fase 2): "il primo giorno", "il secondo", "l'ultimo", "quali giorni ci sono".

La ricerca per somiglianza non le trova: "il secondo giorno del cronoprogramma" non assomiglia a
nessun passaggio in particolare (nei tuoi log: rilevanza 0.16, sotto la soglia, e il modello ha
inventato). Per queste domande i passaggi si leggono per POSIZIONE nel documento, senza embedding:
- ordinale n   → i primi passaggi del file (head);
- ultimo/finale → gli ultimi passaggi (tail);
- panoramica ("quali giorni", "tutti", "altri", "elenco") → un campione distribuito su tutto il file.

Si applica solo quando l'utente ha scelto pochi file (MAX_POSITIONAL_DOCS): su tutto il database
"l'inizio di ogni documento" non avrebbe senso.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from app.services.search import SearchHit

MAX_POSITIONAL_DOCS = 3
MAX_HEAD_CHUNKS = 6          # oltre il 5° elemento l'inizio del file non basta più
TAIL_CHUNKS = 3
OVERVIEW_CHUNKS = 6
MAX_POSITIONAL_TOTAL = 8     # tetto assoluto di passaggi posizionali nel contesto

HEAD, TAIL, OVERVIEW = "head", "tail", "overview"

_ORDINALS = {
    "primo": 1, "prima": 1, "secondo": 2, "seconda": 2, "terzo": 3, "terza": 3, "quarto": 4, "quarta": 4,
    "quinto": 5, "quinta": 5, "sesto": 6, "sesta": 6, "settimo": 7, "settima": 7, "ottavo": 8, "ottava": 8,
    "nono": 9, "nona": 9, "decimo": 10, "decima": 10,
}
# Il sostantivo evita falsi positivi come "secondo te", "secondo il documento", "prima di tutto".
_NOUNS = (
    r"giorn\w*|lezion\w*|capitol\w*|sezion\w*|paragraf\w*|pagin\w*|rig[ah]\w*|voc[ei]|punt[oi]|argoment\w*|"
    r"task|obiettiv\w*|esercizi\w*|domand\w*|settiman\w*|mes[ei]|fas[ei]|step|slide|esam\w*|appell\w*|"
    r"modul\w*|unit[àa]|part[ei]|element\w*|dat[ae]|event\w*|attivit[àa]|riunion\w*|incontr\w*|"
    r"programm\w*|cronoprogramm\w*|calendari\w*|pian[oi]"
)
_ORDINAL_RE = re.compile(rf"\b({'|'.join(_ORDINALS)})\s+(?:{_NOUNS})\b", re.IGNORECASE)
# "i primi 5 giorni", "le prime 3 lezioni", "i primi giorni" (senza numero: 3)
_PLURAL_HEAD_RE = re.compile(rf"\b(?:primi|prime)\s+(?:(\d{{1,2}})\s+)?(?:{_NOUNS})\b", re.IGNORECASE)
# "il 4 giorno", "la 3 lezione"
_ARTICLE_NUMBER_RE = re.compile(rf"\b(?:il|la|lo|l')\s*(\d{{1,2}})\s*[°ºª]?\s+(?:{_NOUNS})\b", re.IGNORECASE)
# "giorno 4", "giorno numero 4", "lezione n. 3" (NON "giorno 2 ottobre", che è una data; niente pagine)
_NOUN_NUMBER_RE = re.compile(
    r"\b(?:giorno|giornata|lezione|capitolo|sezione|paragrafo|esercizio|domanda|settimana|fase|step|modulo|punto)"
    r"\s*(?:numero|n\.?|nr\.?)?\s*(\d{1,2})\b(?!\s*(?:/|[a-zà-ù]{3,}\b))",
    re.IGNORECASE,
)
_NUMBERED_RE = re.compile(rf"\b(\d{{1,2}})\s*[°ºª]\s*(?:{_NOUNS})\b", re.IGNORECASE)
_TAIL_RE = re.compile(rf"\b(ultim[oiae]|final[ei]|conclusiv\w+|alla\s+fine)\b(?:\s+\w+){{0,2}}?\s*(?:{_NOUNS})?", re.IGNORECASE)
_OVERVIEW_WORD = re.compile(
    r"\b(quali|quanti|quante|elenc\w+|tutti|tutte|indice|riassum\w+|riassunto|panoramica|struttura|"
    r"altri|altre|restanti|rimanenti|successiv\w+|complet[oiae]|inter[oiae])\b", re.IGNORECASE,
)
# "e il terzo?" (domanda breve di seguito a un'altra): l'ordinale basta, se non è "secondo te/il/me...".
_BARE_ORDINAL_RE = re.compile(
    rf"\b({'|'.join(_ORDINALS)})\b(?!\s+(?:me|te|lui|lei|noi|voi|loro|il|lo|la|l'|i|gli|le|un|una|quanto|quello|questo|questa|cui|\w+ando)\b)",
    re.IGNORECASE,
)
_NOUN_RE = re.compile(rf"\b(?:{_NOUNS})\b", re.IGNORECASE)


@dataclass(frozen=True)
class PositionalIntent:
    kind: str       # HEAD | TAIL | OVERVIEW
    ordinal: int = 1  # solo per HEAD


def parse_positional(query: str) -> PositionalIntent | None:
    """Riconosce una domanda posizionale; None se è una domanda normale (si cerca per somiglianza)."""
    text = query.strip().lower()
    if not text:
        return None
    if _TAIL_RE.search(text) and _NOUN_RE.search(text):
        return PositionalIntent(TAIL)
    plural = _PLURAL_HEAD_RE.search(text)
    if plural:
        return PositionalIntent(HEAD, max(1, int(plural.group(1))) if plural.group(1) else 3)
    match = _ORDINAL_RE.search(text)
    if match:
        return PositionalIntent(HEAD, _ORDINALS[match.group(1).lower()])
    for pattern in (_ARTICLE_NUMBER_RE, _NOUN_NUMBER_RE):
        found = pattern.search(text)
        if found and int(found.group(1)) >= 1:
            return PositionalIntent(HEAD, int(found.group(1)))
    numbered = _NUMBERED_RE.search(text)
    if numbered and int(numbered.group(1)) >= 1:
        return PositionalIntent(HEAD, int(numbered.group(1)))
    if _OVERVIEW_WORD.search(text) and _NOUN_RE.search(text):
        return PositionalIntent(OVERVIEW)
    bare = _BARE_ORDINAL_RE.search(text)
    if bare and len(text.split()) <= 4:
        return PositionalIntent(HEAD, _ORDINALS[bare.group(1).lower()])
    return None


def plan_indexes(intent: PositionalIntent, total: int) -> list[int]:
    """Indici dei chunk da leggere in un file di `total` chunk (ordinati, senza duplicati)."""
    if total <= 0:
        return []
    if intent.kind == HEAD:
        count = min(intent.ordinal + 1, MAX_HEAD_CHUNKS, total)
        return list(range(count))
    if intent.kind == TAIL:
        return list(range(max(0, total - TAIL_CHUNKS), total))
    if total <= OVERVIEW_CHUNKS:
        return list(range(total))
    step = (total - 1) / (OVERVIEW_CHUNKS - 1)       # campione equidistante, con primo e ultimo
    return sorted({round(i * step) for i in range(OVERVIEW_CHUNKS)})


def _hit_from_record(record) -> SearchHit:
    payload = record.payload or {}
    return SearchHit(
        point_id=str(record.id),
        doc_id=payload.get("doc_id", ""),
        filename=payload.get("filename", ""),
        pagina=int(payload.get("pagina", 0)),
        chunk_index=int(payload.get("chunk_index", 0)),
        text=payload.get("text", ""),
        similarity=0.0,          # letto per posizione: nessun punteggio di somiglianza
        score=0.0,
        sources=["posizione"],
        corso=payload.get("corso"),
        professore=payload.get("professore"),
        anno=payload.get("anno"),
        argomento=payload.get("argomento"),
        doc_type=payload.get("doc_type"),
    )


async def fetch_positional(store, doc_ids: list[str], intent: PositionalIntent) -> list[SearchHit]:
    """Passaggi letti per posizione, in ordine di documento. Mai solleva per un file senza chunk."""
    hits: list[SearchHit] = []
    for doc_id in doc_ids[:MAX_POSITIONAL_DOCS]:
        total = await store.count_document_chunks(doc_id)
        for record in await store.get_chunks(doc_id, plan_indexes(intent, total)):
            hits.append(_hit_from_record(record))
    return hits[:MAX_POSITIONAL_TOTAL]


def describe(intent: PositionalIntent) -> str:
    """Istruzione per il modello: come leggere i passaggi posizionali (e cosa NON può affermare)."""
    if intent.kind == HEAD:
        return (
            "Per questa domanda sono stati letti i passaggi INIZIALI del file, in ordine di documento "
            "(pagina e posizione crescenti): qui puoi contare gli elementi dall'inizio ('il primo', 'il "
            "secondo'...) e per questa domanda fai eccezione al divieto su 'primo'. Se l'elemento chiesto "
            "non compare nei passaggi, dillo senza indovinare."
        )
    if intent.kind == TAIL:
        return (
            "Per questa domanda sono stati letti i passaggi FINALI del file, in ordine di documento: "
            "l'ultimo elemento è l'ultimo che compare nell'ultimo passaggio. Per questa domanda fai "
            "eccezione al divieto su 'ultimo'."
        )
    return (
        "Per questa domanda i passaggi sono un CAMPIONE distribuito su tutto il file, in ordine di "
        "documento: NON sono tutti gli elementi. Non dare conteggi totali né elenchi che sembrino "
        "completi: dichiara che stai vedendo solo una parte."
    )


# ------------------------------------------------------------------ date ("il 2 ottobre", "02/10")
#
# Nel PDF la data è "02/10/2026": la somiglianza non collega "2 ottobre" a quella riga (rilevanza 0.19,
# sotto la soglia). Le date si cercano quindi nel testo dei file scelti, in modo esatto.

_MONTHS = {
    "gennaio": 1, "gen": 1, "febbraio": 2, "feb": 2, "marzo": 3, "mar": 3, "aprile": 4, "apr": 4,
    "maggio": 5, "mag": 5, "giugno": 6, "giu": 6, "luglio": 7, "lug": 7, "agosto": 8, "ago": 8,
    "settembre": 9, "set": 9, "sett": 9, "ottobre": 10, "ott": 10, "novembre": 11, "nov": 11,
    "dicembre": 12, "dic": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
MAX_DATES = 4
MAX_DATE_CHUNKS_PER_DATE = 2
_DATE_NUMERIC_RE = re.compile(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*\d{2,4})?(?![\d/])")
_DATE_TEXT_RE = re.compile(rf"(?<!\d)(\d{{1,2}})\s*[°ºª]?\s+({_MONTH_ALT})\b\.?", re.IGNORECASE)
# "... 25 settembre e del 29": il giorno senza mese eredita il mese della data precedente
_BARE_DAY_RE = re.compile(rf"\b(?:e|ed|poi|anche|oltre\s+a)\s+(?:del|dal|al|il|di|per)?\s*(\d{{1,2}})\b(?!\s*(?:/|{_NOUNS}|{_MONTH_ALT}))", re.IGNORECASE)


def parse_dates(query: str) -> list[tuple[int, int]]:
    """(giorno, mese) citati nella domanda, in ordine, senza duplicati e validi (max MAX_DATES)."""
    text = query.lower()
    found: list[tuple[int, int, int]] = []          # (posizione, giorno, mese)
    for m in _DATE_NUMERIC_RE.finditer(text):
        found.append((m.start(), int(m.group(1)), int(m.group(2))))
    for m in _DATE_TEXT_RE.finditer(text):
        found.append((m.start(), int(m.group(1)), _MONTHS[m.group(2).lower()]))
    found.sort()
    for m in _BARE_DAY_RE.finditer(text):
        before = [f for f in found if f[0] < m.start()]
        if before:
            found.append((m.start(), int(m.group(1)), before[-1][2]))
    found.sort()
    out: list[tuple[int, int]] = []
    for _, day, month in found:
        if 1 <= day <= 31 and 1 <= month <= 12 and (day, month) not in out:
            out.append((day, month))
    return out[:MAX_DATES]


def text_has_date(text: str, day: int, month: int) -> bool:
    """True se il testo contiene quella data come 02/10[/2026] oppure '2 ottobre' (nomi e abbreviazioni)."""
    numeric = re.compile(rf"(?<![\d/])0?{day}\s*/\s*0?{month}(?!\d)")      # dopo ci può essere /2026
    if numeric.search(text):
        return True
    names = "|".join(sorted((n for n, v in _MONTHS.items() if v == month), key=len, reverse=True))
    return re.search(rf"(?<!\d)0?{day}\s*[°ºª]?\s+(?:{names})\b", text, re.IGNORECASE) is not None


async def fetch_by_dates(store, doc_ids: list[str], dates: list[tuple[int, int]]) -> list[SearchHit]:
    """Passaggi dei file scelti che contengono una delle date, in ordine di documento."""
    hits: list[SearchHit] = []
    for doc_id in doc_ids[:MAX_POSITIONAL_DOCS]:
        records = await store.scan_document_chunks(doc_id)
        for day, month in dates:
            matching = [r for r in records if text_has_date((r.payload or {}).get("text", ""), day, month)]
            hits.extend(_hit_from_record(r) for r in matching[:MAX_DATE_CHUNKS_PER_DATE])
    unique = {h.point_id: h for h in hits}
    return sorted(unique.values(), key=lambda h: (h.doc_id, h.chunk_index))[:MAX_POSITIONAL_TOTAL]


def describe_dates(dates: list[tuple[int, int]]) -> str:
    label = ", ".join(f"{d:02d}/{m:02d}" for d, m in dates)
    return (
        f"Per questa domanda sono stati letti i passaggi che contengono la data cercata ({label}), anche se la "
        "ricerca per somiglianza non li trovava: cerca la riga con quella data e riportane i dati. Se per una "
        "data non compare nessuna riga nei passaggi, di' che quel giorno non c'è nel file, senza indovinare."
    )


# ------------------------------------------------------------------ testo integrale ("mandami tutto il testo")
#
# "Mandami tutto il testo del file" non assomiglia a nessun passaggio: la somiglianza non può servire.
# Si legge il file in ordine, una voce per pagina (i chunk della stessa pagina vengono ricuciti), fino a
# un tetto di caratteri. Se il file non entra, il modello dice fino a che pagina è arrivato e l'utente
# può chiedere "continua dalla pagina N".

_FULL_TEXT_RE = re.compile(
    r"\b(?:tutto|tutta|intero|intera|integrale|integralmente|completo|completa)\s+(?:il\s+|lo\s+|la\s+|del\s+|dello\s+|della\s+)?"
    r"(?:testo|contenuto|file|documento|pdf|dispensa|appunti)\b"
    r"|\b(?:testo|contenuto)\s+(?:intero|integrale|completo)\b"
    r"|\bper\s+(?:intero|esteso)\b|\bdalla?\s+(?:prima\s+all'ultima|inizio\s+alla\s+fine)\b"
    r"|\b(?:trascriv\w+|ricopia\w*|riporta\w*\s+tutto)\b",
    re.IGNORECASE,
)
_START_PAGE_RE = re.compile(r"\b(?:da|dalla|a\s+partire\s+da(?:lla)?)\s+(?:pagina|pag\.?|p\.)\s*(\d{1,4})\b", re.IGNORECASE)
# Domande che riguardano TUTTO il documento: riassunti, panoramiche, conteggi, "quali argomenti"...
_GLOBAL_RE = re.compile(
    r"\b(?:riassum\w+|riassunto|sintesi|sintetizz\w+|panoramica|in\s+generale|nel\s+complesso|di\s+cosa\s+(?:parla|tratta)"
    r"|(?:cosa|che\s+cosa)\s+(?:c'è|contiene|tratta)|quali\s+(?:sono\s+)?(?:gli\s+|le\s+|i\s+)?(?:argoment|temi|punt|capitol|sezion|esercizi)\w*"
    r"|quanti\s+(?:argoment|capitol|esercizi|pagin|punt|sezion)\w*|elenc\w+\s+(?:tutt|gli|le|i)\w*|indice|struttura|mappa|scaletta"
    r"|(?:tutti|tutte)\s+(?:gli|le|i)\s+\w+|spiegami\s+tutto|spiega\s+tutto)\b",
    re.IGNORECASE,
)
_CONTINUE_RE = re.compile(r"^\s*(?:continua|prosegui|vai\s+avanti|avanti|segue|il\s+resto|poi\??)\b", re.IGNORECASE)
_CONTINUE_PAGE_RE = re.compile(r"continua\s+dalla\s+pagina\s+(\d{1,4})", re.IGNORECASE)


@dataclass(frozen=True)
class FullTextInfo:
    start_page: int            # prima pagina inviata
    last_page: int             # ultima pagina inviata (0 se pagine non indicate)
    total_pages: int           # pagine del file presenti nell'indice
    truncated: bool            # True: il file non è entrato per intero nel tetto
    next_page: int = 0         # da dove riprendere ("continua dalla pagina N"), solo se truncated
    purpose: str = "text"      # "text" = l'utente voleva il testo; "whole" = domanda globale, file letto per intero


_SUMMARY_VERB_RE = re.compile(r"\b(?:riassum\w+|riassunto|sintesi|sintetizz\w+|spieg\w+|analizz\w+|commenta\w*|descriv\w+)\b", re.IGNORECASE)


def wants_full_text(text: str) -> bool:
    """True se l'utente chiede il testo intero del file (non un riassunto o una domanda sul contenuto)."""
    return bool(_FULL_TEXT_RE.search(text or "")) and not _SUMMARY_VERB_RE.search(text or "")


def is_global_question(text: str) -> bool:
    """True se la domanda riguarda l'intero documento (non un punto preciso)."""
    return bool(_GLOBAL_RE.search(text or ""))


def parse_start_page(text: str) -> int | None:
    match = _START_PAGE_RE.search(text or "")
    return int(match.group(1)) if match and int(match.group(1)) >= 1 else None


def is_continue_request(text: str) -> bool:
    """'continua', 'vai avanti'...: messaggio breve che riprende l'invio del testo."""
    return len(text.split()) <= 4 and bool(_CONTINUE_RE.search(text or ""))


def infer_continue_page(history: list[dict]) -> int | None:
    """Pagina da cui riprendere, letta dall'ultima risposta dell'assistente ('continua dalla pagina N')."""
    for m in reversed(history):
        if m.get("role") == "assistant":
            found = _CONTINUE_PAGE_RE.findall(m.get("content", ""))
            return int(found[-1]) if found else None
    return None


def join_overlap(a: str, b: str, max_overlap: int = 400) -> str:
    """Unisce due chunk consecutivi togliendo la sovrapposizione del chunker (suffisso di a = prefisso di b)."""
    for k in range(min(len(a), len(b), max_overlap), 19, -1):
        if a.endswith(b[:k]):
            return a + b[k:]
    return a + "\n" + b


async def fetch_full_text(
    store, doc_ids: list[str], max_chars: int, start_page: int | None = None, max_chunks: int = 3000,
) -> tuple[list[SearchHit], FullTextInfo | None]:
    """
    Testo del file in ordine, una voce per pagina, fino a `max_chars` in tutto (diviso tra i file scelti).
    Restituisce (passaggi, info); info riguarda il primo file se sono più d'uno.
    """
    docs = doc_ids[:MAX_POSITIONAL_DOCS]
    if not docs:
        return [], None
    budget = max(1, max_chars // len(docs))
    hits: list[SearchHit] = []
    info: FullTextInfo | None = None
    for doc_id in docs:
        records = await store.scan_document_chunks(doc_id, max_chunks)
        by_page: dict[int, list] = {}
        for r in records:
            by_page.setdefault(int((r.payload or {}).get("pagina", 0)), []).append(r)
        pages = sorted(by_page)
        wanted = [p for p in pages if p >= (start_page or 0)] or pages
        used, sent = 0, []
        for page in wanted:
            recs = sorted(by_page[page], key=lambda r: int((r.payload or {}).get("chunk_index", 0)))
            text = ""
            for r in recs:
                piece = (r.payload or {}).get("text", "")
                text = piece if not text else join_overlap(text, piece)
            if sent and used + len(text) > budget:
                break
            first = _hit_from_record(recs[0])
            hits.append(replace(first, text=text))
            used += len(text)
            sent.append(page)
        if info is None and sent:
            rest = [p for p in wanted if p not in sent]
            info = FullTextInfo(
                start_page=sent[0], last_page=sent[-1], total_pages=len(pages),
                truncated=bool(rest), next_page=rest[0] if rest else 0,
            )
        elif info is not None and any(p not in sent for p in wanted):
            info = replace(info, truncated=True)         # un altro file non è entrato per intero
    return hits, info


def describe_full_text(info: FullTextInfo) -> str:
    """Istruzione per il modello quando ha ricevuto il testo del file in ordine."""
    if info.purpose == "whole":
        return (
            f"Per questa domanda sul documento il sistema ti ha dato l'INTERO testo ({info.total_pages} pagine, una voce "
            "per pagina, in ordine): NON sono estratti parziali. Per questa domanda fai eccezione ai divieti su "
            "'primo', 'ultimo', 'quanti', 'tutti': puoi contare ed elencare in modo completo basandoti sul testo che "
            "vedi. Indica sempre file e pagina di ciò che affermi."
        )
    where = f"dalla pagina {info.start_page} alla pagina {info.last_page}" if info.last_page else "in ordine"
    text = (
        f"L'utente ha chiesto il TESTO del file e il sistema te lo ha dato in ordine, una voce per pagina ({where}). "
        "Questa volta i passaggi NON sono estratti parziali: sono il testo del file. Se te lo chiede, riporta il "
        "testo fedelmente, pagina per pagina, senza riassumerlo né aggiungere nulla. Se la risposta è troppo lunga "
        "per te, scrivi fin dove arrivi e termina con una riga «Per proseguire scrivi: continua dalla pagina N» "
        "con la pagina giusta. "
    )
    if info.truncated:
        text += (
            f"ATTENZIONE: il file ha più testo di quello che entra nel contesto: hai le pagine {info.start_page}-"
            f"{info.last_page} su {info.total_pages}; dillo e indica che l'utente può chiedere «continua dalla "
            f"pagina {info.next_page}»."
        )
    else:
        text += "Hai tutte le pagine richieste del file."
    return text
