"""
Modelli SQLModel dello schema dati di JARVIS 2.2.

Nota architetturale: lo schema (utenti, sessioni di chat, messaggi) viene
fissato già in questo blocco per dare al database SQLite una base solida
e coerente. Gli endpoint che lo utilizzano (POST /auth/login, GET/PUT/DELETE
/chats) verranno implementati nei blocchi successivi del backlog Fase 1,
riusando questi stessi modelli senza modifiche allo schema.
"""
import datetime as dt
import uuid
from typing import List, Optional

from sqlalchemy import BigInteger, Column, DateTime, Integer, LargeBinary, Text, UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel

# Stati del ciclo di vita di un Document (colonna documents.status).
DOC_STATUS_PROCESSING = "processing"  # ingestione in corso
DOC_STATUS_INDEXED = "indexed"        # ✓ Indicizzato
DOC_STATUS_OCR_ERROR = "ocr_error"    # ⚠ Errore OCR (PDF senza testo estraibile)
DOC_STATUS_CORRUPTED = "corrupted"    # ✗ File Corrotto
DOC_STATUS_FAILED = "failed"          # errore generico (embedding, Qdrant, ecc.)
DOC_STATUS_STALE = "stale"            # indicizzato con un altro modello di embedding: da reindicizzare

DOC_STATUSES = (
    DOC_STATUS_PROCESSING,
    DOC_STATUS_INDEXED,
    DOC_STATUS_OCR_ERROR,
    DOC_STATUS_CORRUPTED,
    DOC_STATUS_FAILED,
    DOC_STATUS_STALE,
)

# Tipi di documento selezionabili nella modale di upload.
DOC_TYPES = ("appunti", "libro", "slide", "esercizi", "altro")


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _new_uuid() -> str:
    return str(uuid.uuid4())


class User(SQLModel, table=True):
    """Utente del sistema. JARVIS è pensato single-user, ma il modello resta generico."""

    __tablename__ = "users"

    id: str = Field(default_factory=_new_uuid, primary_key=True)
    username: str = Field(index=True, unique=True, max_length=64)
    hashed_password: str = Field(max_length=255)
    created_at: dt.datetime = Field(default_factory=_utcnow)
    last_login_at: Optional[dt.datetime] = Field(default=None)

    chats: List["ChatSession"] = Relationship(back_populates="user")


class ChatSession(SQLModel, table=True):
    """Una sessione/conversazione di chat, raggruppata per data nella sidebar."""

    __tablename__ = "chat_sessions"

    id: str = Field(default_factory=_new_uuid, primary_key=True)
    user_id: str = Field(foreign_key="users.id", index=True)
    title: str = Field(default="Nuova Chat", max_length=255)
    is_pinned: bool = Field(default=False, index=True)
    created_at: dt.datetime = Field(default_factory=_utcnow)
    updated_at: dt.datetime = Field(default_factory=_utcnow)

    # Scratchpad di sessione (Fase 2): blob JSON con decisioni, vincoli, path, porte.
    # Il server_default serve alla migrazione di DB creati prima della Fase 2.
    session_memory: str = Field(
        default="{}",
        sa_column=Column(Text, nullable=False, server_default="{}"),
    )

    # Quanti messaggi della chat sono già stati assorbiti dalla memoria (compattatore, Fase 2).
    memory_message_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )

    # Ultimo esito del compattatore (per mostrare all'utente che la memoria non si aggiorna).
    memory_last_status: Optional[str] = Field(default=None, max_length=32)
    memory_last_detail: Optional[str] = Field(default=None, max_length=500)
    memory_last_at: Optional[dt.datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    memory_failures: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    # Documenti scelti per questa chat (JSON, lista di id). NULL = mai scelti; "[]" = scelti zero (nessuna ricerca).
    selected_doc_ids: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    user: Optional[User] = Relationship(back_populates="chats")
    messages: List["ChatMessage"] = Relationship(
        back_populates="chat",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "order_by": "ChatMessage.created_at",
        },
    )


class ChatMessage(SQLModel, table=True):
    """Un singolo messaggio (utente, assistente, sistema o tool) in una ChatSession."""

    __tablename__ = "chat_messages"

    id: str = Field(default_factory=_new_uuid, primary_key=True)
    chat_id: str = Field(foreign_key="chat_sessions.id", index=True)
    role: str = Field(max_length=16)  # "user" | "assistant" | "system" | "tool"
    content: str
    created_at: dt.datetime = Field(default_factory=_utcnow)
    # Fonti citate dalla risposta (Fase 2): JSON [{"n":1,"doc_id":…,"filename":…,"pagina":…,…}].
    # None per i messaggi senza documenti e per quelli precedenti alla Fase 2.
    sources: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    # Immagini allegate al messaggio dell'utente (Fase 4): JSON [data-URI JPEG…]; None se non ce ne sono.
    images: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    # Modello a cui sono state inviate: le immagini si rimandano nelle domande successive solo allo stesso modello.
    image_model: Optional[str] = Field(default=None, max_length=255)
    # Attività della risposta (rotta + eventi dell'agente), JSON di sola presentazione: vedi services/activity.py.
    activity: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    chat: Optional[ChatSession] = Relationship(back_populates="messages")



class Document(SQLModel, table=True):
    """
    Metadati di un documento caricato (Fase 2 — RAG).

    Il file originale vive su disco in UPLOAD_DIR (stored_path); i chunk vettoriali
    vivono in Qdrant e sono collegati a questa riga tramite payload.doc_id == id.
    """

    __tablename__ = "documents"

    id: str = Field(default_factory=_new_uuid, primary_key=True)
    user_id: str = Field(foreign_key="users.id", index=True)

    filename: str = Field(max_length=255)
    stored_path: str = Field(max_length=512)
    file_size: int = Field(default=0)
    mime_type: str = Field(default="application/pdf", max_length=127)
    content_hash: str = Field(index=True, max_length=64)  # SHA-256 esadecimale

    doc_type: str = Field(default="altro", max_length=16)
    corso: Optional[str] = Field(default=None, max_length=255)
    professore: Optional[str] = Field(default=None, max_length=255)
    anno: Optional[str] = Field(default=None, max_length=32)  # es. "2024" o "2024/2025"
    argomento: Optional[str] = Field(default=None, max_length=255)

    status: str = Field(default=DOC_STATUS_PROCESSING, max_length=16, index=True)
    status_detail: Optional[str] = Field(default=None, max_length=1000)
    page_count: int = Field(default=0)
    chunk_count: int = Field(default=0)
    # Modello di embedding con cui i chunk sono stati indicizzati (None = prima della Fase 2 locale).
    embedding_model: Optional[str] = Field(default=None, max_length=255)

    # Come è stato letto: "standard" (parser + OCR locale) oppure "vision" (modello di visione via OmniRoute,
    # scelto dall'utente con POST /upload/vision). Serve alla reindicizzazione per riusare le trascrizioni.
    ingest_mode: str = Field(default="standard", max_length=16)

    # Analisi del documento (indice degli argomenti per pagina), generata su richiesta dal modello della chat.
    analysis: Optional[str] = Field(default=None)
    analysis_model: Optional[str] = Field(default=None, max_length=255)
    analysis_at: Optional[dt.datetime] = Field(default=None)

    # File del workspace indicizzato per lo Studio (L0 locale): `source_kind="workspace"`, `source_path` = percorso reale,
    # `source_mtime_ns` = data di modifica vista all'indicizzazione (per l'avviso «modificato»). I documenti caricati
    # hanno tutti e tre None. Un documento «workspace» NON possiede il file originale: eliminarlo non lo tocca mai.
    source_kind: Optional[str] = Field(default=None, max_length=16, index=True)
    source_path: Optional[str] = Field(default=None, max_length=1024)
    source_mtime_ns: Optional[int] = Field(default=None, sa_column=Column(BigInteger, nullable=True))

    created_at: dt.datetime = Field(default_factory=_utcnow)
    updated_at: dt.datetime = Field(default_factory=_utcnow)


class DocumentLayer(SQLModel, table=True):
    """
    Stato dei livelli di conoscenza di un documento: L0 «Base» (testo cercabile), L1 «Mappa» (analisi), L2 «Grafo».

    È un RIEPILOGO dello stato, mai la fonte dei dati: il contenuto vive dove viveva (chunk in Qdrant, `documents.analysis`,
    grafo nel suo database). Ogni riga si ricostruisce da quei dati (`services/layers.py`): se la tabella manca o è
    sbagliata, JARVIS funziona come prima e la riga si corregge alla prima lettura.
    """

    __tablename__ = "document_layers"
    __table_args__ = (UniqueConstraint("document_id", "layer", name="uq_document_layer"),)

    id: str = Field(default_factory=_new_uuid, primary_key=True)
    document_id: str = Field(foreign_key="documents.id", index=True)
    user_id: str = Field(foreign_key="users.id", index=True)
    layer: str = Field(max_length=2)                      # «L0» | «L1» | «L2»
    status: str = Field(default="none", max_length=16)    # none | running | ready | failed | stale
    version: int = Field(default=0)                       # sale a ogni nuova generazione riuscita del livello
    model: Optional[str] = Field(default=None, max_length=255)
    llm_calls: int = Field(default=0)                     # costo reale dell'ultima generazione (se noto)
    tokens_in: int = Field(default=0)
    tokens_out: int = Field(default=0)
    detail: Optional[str] = Field(default=None, max_length=1000)
    coverage: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))   # L1: JSON pagine lette/saltate
    generated_at: Optional[dt.datetime] = Field(default=None)   # quando il contenuto del livello è stato prodotto
    updated_at: dt.datetime = Field(default_factory=_utcnow)


class AnalysisCache(SQLModel, table=True):
    """
    Copia di sicurezza e cache delle Mappe (L1) già pagate, per utente e per contenuto del file (SHA-256).

    Serve a due cose: se lo stesso file viene eliminato e ricaricato la Mappa si recupera senza spendere nulla; e in caso di
    problemi sulla tabella dei documenti esiste una seconda copia di ogni analisi. Non sostituisce `documents.analysis`,
    che resta il dato letto dalla chat. Nessuna riga viene mai cancellata da JARVIS.
    """

    __tablename__ = "analysis_cache"
    __table_args__ = (UniqueConstraint("user_id", "content_hash", name="uq_analysis_cache_user_hash"),)

    id: str = Field(default_factory=_new_uuid, primary_key=True)
    user_id: str = Field(foreign_key="users.id", index=True)
    content_hash: str = Field(index=True, max_length=64)
    filename: str = Field(default="", max_length=255)
    analysis: str = Field(sa_column=Column(Text, nullable=False))
    model: Optional[str] = Field(default=None, max_length=255)
    llm_calls: int = Field(default=0)
    tokens_in: int = Field(default=0)
    tokens_out: int = Field(default=0)
    generated_at: Optional[dt.datetime] = Field(default=None)
    coverage: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))   # JSON: pagine lette/saltate
    updated_at: dt.datetime = Field(default_factory=_utcnow)


class EmbeddingCacheEntry(SQLModel, table=True):
    """
    Cache degli embedding già calcolati (Fase 2).

    Chiave = SHA-256 di (modello, dimensione, testo): cambiare modello o dimensione non
    riusa mai vettori incompatibili. Serve a non pagare due volte la quota del provider
    quando un'ingestione fallisce a metà e viene ripetuta, o quando lo stesso testo compare
    in più documenti. Il vettore è salvato come float32 (dim * 4 byte).
    """

    __tablename__ = "embedding_cache"

    key: str = Field(primary_key=True, max_length=64)
    model: str = Field(max_length=127)
    dim: int
    vector: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    created_at: dt.datetime = Field(default_factory=_utcnow)


class PushSubscription(SQLModel, table=True):
    """
    Sottoscrizione Web Push di un dispositivo (Blocco 11.3): l'iPhone con JARVIS installato sulla Home.

    `endpoint` identifica il dispositivo presso il servizio push (Apple/Google): unico. `p256dh` e `auth` sono le chiavi con cui il
    messaggio viene cifrato: senza di esse nessun altro può leggere la notifica. Si cancella da sola quando il servizio push
    risponde 404/410 (sottoscrizione scaduta o app disinstallata).
    """

    __tablename__ = "push_subscriptions"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    username: str = Field(index=True, max_length=255)
    endpoint: str = Field(sa_column=Column(Text, nullable=False, unique=True))
    p256dh: str = Field(max_length=255)
    auth: str = Field(max_length=255)
    label: str = Field(default="", max_length=120)          # es. «iPhone», per riconoscerlo nell'elenco
    created_at: dt.datetime = Field(default_factory=_utcnow)
    last_ok_at: Optional[dt.datetime] = Field(default=None)


class SavedTool(SQLModel, table=True):
    """
    Strumento riutilizzabile salvato dall'agente (Blocco 11.4), sempre con l'approvazione dell'utente.

    `kind`: «sandbox» (script bash/python per il sandbox Linux), «host» (comando PowerShell/cmd verificato sul PC Windows) o
    «recipe» (ricetta di prompt/flusso: testo da seguire, non codice). Il codice NON ha corsie speciali: alla riesecuzione passa dagli
    stessi controlli di rischio, approvazioni, kill switch e audit di un comando nuovo. `body_sha256` rileva modifiche al database.
    """

    __tablename__ = "saved_tools"
    __table_args__ = (UniqueConstraint("username", "name", name="uq_saved_tools_user_name"),)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    username: str = Field(index=True, max_length=255)
    name: str = Field(max_length=48)
    kind: str = Field(max_length=16)
    description: str = Field(sa_column=Column(Text, nullable=False))
    language: str | None = Field(default=None, max_length=16)
    body: str = Field(sa_column=Column(Text, nullable=False))
    body_sha256: str = Field(max_length=64)
    enabled: bool = Field(default=True)
    use_count: int = Field(default=0)
    created_chat_id: str | None = Field(default=None, max_length=64)
    created_at: dt.datetime = Field(default_factory=lambda: dt.datetime.now(dt.timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
    last_used_at: dt.datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class Automation(SQLModel, table=True):
    """
    Automazione (Blocco 12.2): un compito che JARVIS esegue da solo, a orario o quando succede qualcosa.

    `kind`: «prompt» (testo da dare all'agente) o «saved_tool» (rilancia uno strumento salvato e riferisce).
    `trigger`: «schedule» (`schedule_json`: giornaliera a un'ora, con giorni facoltativi, oppure ogni N minuti) o «event»
    (`event`: oggi «document_uploaded»). Ogni esecuzione è una chat nuova «⚙ nome · data» e passa dagli stessi controlli, permessi,
    approvazioni, kill switch e audit di una chat normale. `notify`: «always» | «problems» | «never».
    """

    __tablename__ = "automations"
    __table_args__ = (UniqueConstraint("username", "name", name="uq_automations_user_name"),)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    username: str = Field(index=True, max_length=255)
    name: str = Field(max_length=60)
    kind: str = Field(max_length=16)
    prompt: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    tool_name: str | None = Field(default=None, max_length=48)
    model: str = Field(default="auto", max_length=200)
    trigger: str = Field(max_length=16)
    schedule_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    event: str | None = Field(default=None, max_length=32)
    notify: str = Field(default="problems", max_length=16)
    enabled: bool = Field(default=True)
    next_run_at: dt.datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True))
    last_run_at: dt.datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_status: str | None = Field(default=None, max_length=24)
    last_chat_id: str | None = Field(default=None, max_length=64)
    run_count: int = Field(default=0)
    created_at: dt.datetime = Field(default_factory=lambda: dt.datetime.now(dt.timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
