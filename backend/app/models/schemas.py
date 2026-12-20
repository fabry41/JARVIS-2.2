"""
Schemi Pydantic (request/response DTO) per Auth e Chat.
Separati dai modelli SQLModel del DB per disaccoppiare layer API e layer dati.
"""
from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field, computed_field, field_validator

from app.services.session_memory import SessionMemory


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # secondi


# ---------------------------------------------------------------------------
# Chat Sessions
# ---------------------------------------------------------------------------

class ChatSessionCreate(BaseModel):
    title: str = Field(default="Nuova Chat", max_length=255)


class ChatSessionUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    is_pinned: bool | None = None


class ChatSessionResponse(BaseModel):
    id: str
    title: str
    is_pinned: bool
    created_at: dt.datetime
    updated_at: dt.datetime
    message_count: int = 0

    model_config = {"from_attributes": True}


class ChatSearchHit(BaseModel):
    """Una chat che contiene la ricerca: nel titolo e/o in qualche messaggio (il più recente fra quelli trovati)."""

    id: str
    title: str
    is_pinned: bool
    updated_at: dt.datetime
    title_match: bool
    match_count: int = 0          # messaggi che contengono la ricerca
    snippet: str | None = None
    snippet_role: str | None = None
    message_id: str | None = None


class SourceOut(BaseModel):
    """Fonte citata da una risposta: [n] nel testo rimanda a questo passaggio di un documento."""

    n: int
    doc_id: str
    filename: str
    pagina: int
    chunk_index: int
    text: str
    similarity: float
    relevance: float | None = None  # punteggio del reranker (0..1), se attivo


class ChatMessageResponse(BaseModel):
    id: str
    role: str
    content: str
    created_at: dt.datetime
    sources: list[SourceOut] | None = None  # solo per le risposte costruite con i documenti
    images: list[str] | None = None  # data-URI JPEG allegati al messaggio dell'utente (Fase 4)
    activity: dict | None = None  # rotta + eventi dell'agente della risposta (solo assistente)

    model_config = {"from_attributes": True}


class ChatSessionDetailResponse(ChatSessionResponse):
    messages: list[ChatMessageResponse] = []
    doc_ids: list[str] = []   # documenti scelti per la chat (vuota = nessuna ricerca nei documenti)


# ---------------------------------------------------------------------------
# Chat Completions (SSE streaming verso OmniRoute)
# ---------------------------------------------------------------------------

class ChatCompletionMessage(BaseModel):
    role: str = Field(pattern=r"^(system|user|assistant)$")
    content: str


class ChatCompletionRequest(BaseModel):
    chat_id: str | None = None          # Se fornito, carica il contesto e salva la risposta
    model: str = Field(default="auto")  # Passato a OmniRoute
    messages: list[ChatCompletionMessage]
    # Fase 4: immagini (data-URI PNG/JPEG/WebP) da mostrare al modello insieme all'ultimo messaggio dell'utente.
    images: list[str] | None = None
    stream: bool = True
    system_prompt: str | None = None    # Override del system prompt di default
    use_documents: bool = True          # Fase 2: inietta i passaggi pertinenti dei documenti indicizzati
    # Fase 2: ricerca globale esplicita. Senza documenti scelti per la chat (o in questa richiesta) NON si cerca.
    search_all: bool = False
    doc_filters: SearchFiltersIn | None = None  # Fase 2: restringe i documenti consultati
    min_similarity: float | None = Field(default=None, ge=0.0, le=1.0)  # Fase 2: override della soglia
    # Interruttore "documento intero automatico" (domande globali su file scelti): False = solo passaggi + analisi.
    full_document_auto: bool = True
    # Rotta decisa dal router (solo uso interno di /chat/auto): si salva col messaggio per rileggerla dopo.
    route_info: dict | None = None


class ChatStopRequest(BaseModel):
    chat_id: str  # Identifica il task SSE da cancellare


# ---------------------------------------------------------------------------
# Scratchpad di sessione (Fase 2)
# ---------------------------------------------------------------------------

class SessionMemoryUpdate(BaseModel):
    memory: SessionMemory


class CompactionInfo(BaseModel):
    """Stato del compattatore automatico: serve a mostrare 'la memoria non si aggiorna' nell'Inspector."""
    last_status: str | None = None  # updated, unchanged, failed, rejected, discarded_manual_edit
    last_detail: str | None = None
    last_at: dt.datetime | None = None
    consecutive_failures: int = 0
    pending_messages: int = 0  # messaggi non ancora assorbiti dalla memoria
    every: int = 0  # K: ogni quanti messaggi si aggiorna
    enabled: bool = True
    healthy: bool = True  # False dopo 3 fallimenti di fila


class SessionMemoryResponse(BaseModel):
    chat_id: str
    memory: SessionMemory
    size_chars: int  # dimensione attuale dello scratchpad serializzato
    max_chars: int  # tetto accettato (MEMORY_MAX_CHARS)
    compaction: CompactionInfo | None = None


class MemoryCompactResponse(SessionMemoryResponse):
    status: str  # esito del compattatore: updated, unchanged, failed, rejected, discarded_manual_edit…
    detail: str | None = None



# ---------------------------------------------------------------------------
# Documenti (Fase 2 — RAG)
# ---------------------------------------------------------------------------

class DocumentResponse(BaseModel):
    id: str
    filename: str
    file_size: int
    mime_type: str
    doc_type: str
    corso: str | None = None
    professore: str | None = None
    anno: str | None = None
    argomento: str | None = None
    status: str
    status_detail: str | None = None
    page_count: int = 0
    chunk_count: int = 0
    embedding_model: str | None = None
    ingest_mode: str = "standard"
    analysis_model: str | None = None
    analysis_at: dt.datetime | None = None
    source_kind: str | None = None  # "workspace" = file del workspace indicizzato dallo Studio
    source_path: str | None = None
    created_at: dt.datetime

    model_config = {"from_attributes": True}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_analysis(self) -> bool:
        return self.analysis_at is not None


class DocumentAnalysisResponse(BaseModel):
    document_id: str
    analysis: str | None = None
    model: str | None = None
    analyzed_at: dt.datetime | None = None
    coverage: dict | None = None             # pagine lette/saltate (None = non registrata: Mappa precedente alla copertura)


# ---------------------------------------------------------------------------
# Ricerca (Fase 2 — RAG)
# ---------------------------------------------------------------------------

class SearchFiltersIn(BaseModel):
    """Filtri a corrispondenza ESATTA (maiuscole/minuscole comprese) sui metadati del documento."""

    corso: str | None = None
    professore: str | None = None
    anno: str | None = None
    argomento: str | None = None
    doc_type: str | None = None
    doc_ids: list[str] | None = Field(default=None, max_length=200)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=8, ge=1, le=50)
    candidates: int = Field(default=50, ge=10, le=200, description="Candidati per gamba prima della fusione")
    filters: SearchFiltersIn | None = None
    min_similarity: float | None = Field(
        default=None, ge=0.0, le=1.0,
        description="Similarità coseno minima; se omessa vale SEARCH_MIN_SIMILARITY del server",
    )

    @field_validator("query")
    @classmethod
    def _strip_query(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("La domanda non può essere vuota.")
        return v


class SearchResult(BaseModel):
    doc_id: str
    filename: str
    pagina: int
    chunk_index: int
    text: str
    similarity: float
    score: float
    sources: list[str]
    corso: str | None = None
    professore: str | None = None
    anno: str | None = None
    argomento: str | None = None
    doc_type: str | None = None


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult]
    total: int
    took_ms: int
    embedding_model: str
    min_similarity: float = 0.0  # soglia effettivamente applicata


# SearchFiltersIn è definita più in alto di ChatCompletionRequest solo in ordine di lettura del file:
# il rebuild risolve il riferimento in avanti.
ChatCompletionRequest.model_rebuild()


class ChatDocumentsUpdate(BaseModel):
    """Documenti che la chat può consultare. Lista vuota = nessuna ricerca nei documenti."""

    doc_ids: list[str] = Field(default_factory=list, max_length=200)


class ChatDocumentItem(BaseModel):
    id: str
    filename: str
    status: str


class ChatDocumentsResponse(BaseModel):
    chat_id: str
    doc_ids: list[str]
    documents: list[ChatDocumentItem]
    searching: bool        # True se la prossima domanda cercherà nei documenti
    removed_ids: list[str] = Field(default_factory=list)  # scelti in passato ma non più esistenti
