"""
Configurazione centralizzata di JARVIS 2.2.
Carica e valida tutte le variabili d'ambiente tramite pydantic-settings.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.embedding_models import EmbeddingSpec, collection_name, get_spec


class Settings(BaseSettings):
    """Impostazioni applicative lette da variabili d'ambiente / file .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # --- Ambiente ---
    ENVIRONMENT: str = Field(default="development")
    LOG_LEVEL: str = Field(default="INFO")

    # --- Sicurezza / Auth ---
    JWT_SECRET_KEY: str = Field(default="INSECURE_DEV_KEY_CHANGE_ME")
    JWT_ALGORITHM: str = Field(default="HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=1440)

    ADMIN_USERNAME: str = Field(default="admin")
    ADMIN_PASSWORD_HASH: str = Field(default="")

    # --- Backend ---
    BACKEND_PORT: int = Field(default=8000)
    CORS_ORIGINS: str = Field(default="http://localhost:3000")
    # Origini accettate in più per REGEX: di base localhost, reti private (LAN) e Tailscale (100.64.0.0/10, *.ts.net, nomi corti
    # MagicDNS), su qualunque porta, così il telefono nella stessa tailnet raggiunge il backend. L'accesso resta protetto dal login (token
    # nell'header, niente cookie). Vuota = solo CORS_ORIGINS.
    CORS_ORIGIN_REGEX: str = Field(
        default=(
            r"^https?://(localhost|127\.0\.0\.1|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}"
            r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
            r"|[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.ts\.net|[A-Za-z0-9-]+)(:\d{1,5})?$"
        )
    )

    # --- Database ---
    DATABASE_URL: str = Field(default="sqlite+aiosqlite:///./data/jarvis.db")

    # --- Qdrant ---
    QDRANT_HOST: str = Field(default="localhost")
    QDRANT_HTTP_PORT: int = Field(default=6333)
    QDRANT_GRPC_PORT: int = Field(default=6334)
    QDRANT_COLLECTION: str = Field(default="jarvis_documents")
    QDRANT_TIMEOUT_SECONDS: float = Field(default=10.0)
    # --- Embedding locale (fastembed, ONNX su CPU) ---
    # Il modello deve stare in app/services/embedding_models.py (dimensione e prefissi corretti).
    # Cambiare modello = nuova collection Qdrant + reindicizzazione dei documenti.
    EMBEDDING_MODEL: str = Field(default="google/embeddinggemma-300m")
    # Opzionale: la dimensione si deduce dal modello. Se impostata deve coincidere.
    EMBEDDING_DIM: int | None = Field(default=None)
    EMBEDDING_CACHE_DIR: str = Field(default="./data/models")  # pesi del modello (persistenti)
    EMBEDDING_THREADS: int = Field(default=0)  # 0 = automatico (tutti i core fisici)
    EMBEDDING_BATCH_SIZE: int = Field(default=8)  # lotti piccoli: contengono il picco di RAM

    # --- Ricerca ---
    # Similarità coseno minima per considerare pertinente un risultato (0 = nessuna soglia).
    # Va calibrata sui propri documenti: python -m app.tools.calibrate_search domande.txt
    SEARCH_MIN_SIMILARITY: float = Field(default=0.0)
    # Nella chat si tengono solo i passaggi con coseno >= (miglior coseno - questo margine): evita di
    # accodare al passaggio giusto altri appena sopra soglia ma di altri argomenti. 0 = disattivato.
    SEARCH_RELATIVE_MARGIN: float = Field(default=0.06)

    # --- Reranker (cross-encoder locale, opt-in) ---
    # Vuoto = disattivato. Consigliato: jinaai/jina-reranker-v2-base-multilingual (~1.1 GB, multilingue).
    RERANKER_MODEL: str = Field(default="")
    RERANK_CANDIDATES: int = Field(default=10)  # candidati della ricerca ibrida che il reranker rilegge
    # Punteggio 0..1 sotto cui un passaggio non è pertinente (0 = nessuna soglia): va calibrato con
    # python -m app.tools.calibrate_search data/domande.txt
    RERANKER_MIN_SCORE: float = Field(default=0.0)
    RERANKER_BATCH_SIZE: int = Field(default=8)

    # --- Contesto della chat (Context Window Builder) ---
    CONTEXT_LAST_MESSAGES: int = Field(default=30)  # ultimi N messaggi inviati integralmente al modello
    CONTEXT_HISTORY_MAX_CHARS: int = Field(default=60000)  # tetto in caratteri della cronologia inviata
    CONTEXT_DOC_TOP_K: int = Field(default=15)  # passaggi dei documenti iniettati nel contesto
    # Catalogo dei documenti nel prompt (solo metadati: ~150 caratteri per file, indipendentemente dalle pagine).
    CATALOG_MAX_DOCS: int = Field(default=200)
    CATALOG_MAX_CHARS: int = Field(default=30000)  # ~8000 token nel caso peggiore
    # Analisi del documento (tasto "Analizza"): si usa il modello della chat.
    ANALYSIS_SINGLE_MAX_CHARS: int = Field(default=240000)  # fino a qui un solo prompt (~60k token)
    ANALYSIS_BLOCK_CHARS: int = Field(default=120000)       # oltre: blocchi di questa dimensione, poi unione
    ANALYSIS_MAX_OUTPUT_TOKENS: int = Field(default=16000)  # 0 = nessun limite inviato
    ANALYSIS_STORE_MAX_CHARS: int = Field(default=20000)    # tetto dell'analisi salvata
    ANALYSIS_PROMPT_MAX_CHARS: int = Field(default=12000)   # quanto delle analisi entra nel prompt della chat
    ANALYSIS_MAX_CHUNKS: int = Field(default=3000)          # tetto di sicurezza alla lettura dei chunk
    # Parole chiave generate dall'IA: prima di cercare nei documenti un modello veloce riformula la richiesta
    # (usando conversazione e analisi dei file) in 2-4 ricerche brevi. Se fallisce si cerca col testo dell'utente.
    QUERY_EXPANSION_ENABLED: bool = Field(default=True)
    # Modello che scrive le parole chiave: un nome di OmniRoute (es. jarvis-worker, Ultimate-fast) oppure
    # "chat" = lo stesso modello scelto nella conversazione (più informato, ma più lento).
    QUERY_EXPANDER_MODEL: str = Field(default="jarvis-worker")
    QUERY_EXPANSION_TIMEOUT_S: int = Field(default=30)
    QUERY_EXPANSION_MAX_QUERIES: int = Field(default=12)  # tetto di sicurezza: il modello ne scrive quante gli servono
    EXPANSION_MAX_PASSAGES: int = Field(default=30)  # passaggi massimi nel contesto quando le ricerche sono tante
    # "Mandami tutto il testo del file": testo integrale (per pagina) fino a questo tetto di caratteri.
    FULLTEXT_MAX_CHARS: int = Field(default=120000)  # ~30k token
    # Domande sull'intero documento (riassunto, panoramica, "quanti...") con file scelti: se tutto il testo entra
    # in questo tetto lo legge per intero il modello della chat, altrimenti restano passaggi + analisi.
    FULLDOC_AUTO_ENABLED: bool = Field(default=True)
    FULLDOC_MAX_CHARS: int = Field(default=160000)  # ~40k token
    MEMORY_MAX_CHARS: int = Field(default=6000)  # dimensione massima dello scratchpad di sessione
    # Tetto di token di OUTPUT per ogni risposta della chat. Senza un limite esplicito alcuni provider usano un
    # default bassissimo (es. 256 token su Cloudflare Workers AI): i modelli che ragionano lo finiscono mentre
    # pensano e non scrivono mai la risposta. 0 = non inviare nessun limite (decide il provider).
    CHAT_MAX_TOKENS: int = Field(default=8192)

    # --- Compattatore dello scratchpad (Fase 2, task in background) ---
    MEMORY_COMPACT_ENABLED: bool = Field(default=True)
    MEMORY_COMPACT_EVERY: int = Field(default=6)  # K: ogni quanti nuovi messaggi si aggiorna la memoria
    MEMORY_COMPACTOR_MODEL: str = Field(default="jarvis-worker")  # modello veloce/economico di OmniRoute

    # --- Memoria operativa (Fase 6): database separato users_memory.db ---
    USER_MEMORY_DATABASE_URL: str = Field(default="sqlite+aiosqlite:///./data/users_memory.db")
    USER_MEMORY_MAX_ITEMS: int = Field(default=300)       # voci attive + in attesa per utente
    USER_MEMORY_MAX_ITEM_CHARS: int = Field(default=500)  # lunghezza massima di una voce
    USER_MEMORY_INJECT: bool = Field(default=True)         # Fase 6.3: le voci attive entrano nel contesto di chat, agente e auto
    USER_MEMORY_PROMPT_MAX_CHARS: int = Field(default=3000)  # tetto del blocco di memoria nel prompt (restano le voci più recenti)

    # --- Reflection Worker (Fase 6.2): deduce in background nuove voci di memoria e le PROPONE all'utente ---
    REFLECTION_ENABLED: bool = Field(default=True)
    REFLECTION_EVERY: int = Field(default=8)               # ogni quanti nuovi messaggi (utente + assistente) di una chat si riflette
    REFLECTION_MODEL: str = Field(default="jarvis-worker")  # modello veloce/economico di OmniRoute
    REFLECTION_TIMEOUT_S: int = Field(default=60)
    REFLECTION_MAX_PROPOSALS: int = Field(default=5)       # proposte massime per ogni riflessione
    REFLECTION_MIN_CONFIDENCE: float = Field(default=0.6)  # sotto questa fiducia (0..1) una proposta viene scartata

    # --- Grafo della conoscenza (Fase 7, stile LightRAG): database separato knowledge_graph.db ---
    # L'estrazione di entità e relazioni costa richieste al modello (OmniRoute): il costo si dichiara SEMPRE prima
    # (POST /knowledge/estimate) e parte solo con il consenso dell'utente (POST /knowledge/index, `consent` + `max_calls`).
    KNOWLEDGE_ENABLED: bool = Field(default=True)
    KNOWLEDGE_DATABASE_URL: str = Field(default="sqlite+aiosqlite:///./data/knowledge_graph.db")
    KG_EXTRACT_MODEL: str = Field(default="jarvis-worker")  # modello veloce/economico di OmniRoute
    KG_EXTRACT_TIMEOUT_S: int = Field(default=120)          # tetto di UNA richiesta di estrazione
    KG_EXTRACT_MAX_OUTPUT_TOKENS: int = Field(default=4000)
    KG_EXTRACT_CONCURRENCY: int = Field(default=2)          # richieste in parallelo (i provider gratuiti hanno limiti stretti)
    KG_SEGMENT_CHARS: int = Field(default=6000)             # testo massimo di un segmento = una richiesta di estrazione
    KG_MAX_SEGMENTS_PER_SOURCE: int = Field(default=400)    # oltre, la fonte è troppo grande: si rifiuta (stima compresa)
    KG_MAX_ENTITIES_PER_SEGMENT: int = Field(default=25)
    KG_MAX_RELATIONS_PER_SEGMENT: int = Field(default=30)
    KG_MAX_CONCURRENT_JOBS: int = Field(default=1)          # indicizzazioni di fonti contemporanee
    KG_MAX_FAILED_RATIO: float = Field(default=0.25)        # oltre questa quota di segmenti falliti la fonte NON si pubblica
    KG_CACHE_MAX_ENTRIES: int = Field(default=20000)        # risultati di estrazione conservati (i più vecchi si eliminano)
    # Fonti `workspace` (Blocco 7.2): file di testo/codice dentro le cartelle autorizzate (allowlist) con FileSystem sbloccato.
    KG_WORKSPACE_MAX_FILES: int = Field(default=200)         # file al massimo per una cartella (oltre: elenco troncato)
    KG_WORKSPACE_MAX_FILE_BYTES: int = Field(default=300000)  # file più grandi si saltano (e si segnalano)
    # --- Handoff e lettura dell'originale (Blocco 8.1) ---
    HANDOFF_MAX_BYTES: int = Field(default=3_000_000, ge=10_000)        # dimensione massima del documento da analizzare
    HANDOFF_MAX_FILES_PER_CALL: int = Field(default=60, ge=1)           # file estratti con una sola chiamata
    HANDOFF_MAX_EXTRACT_BYTES: int = Field(default=5_000_000, ge=1000)  # byte totali scritti con una sola chiamata
    # --- Snapshot, differenze e applicazione sugli originali (Blocco 8.2) ---
    SNAPSHOT_DIR: str = Field(default="./data/snapshots")                # fuori dalla cartella di lavoro: il sandbox non la tocca
    SNAPSHOT_KEEP: int = Field(default=30, ge=2)                          # snapshot conservati per chat (i più vecchi si ripuliscono)
    SNAPSHOT_MAX_FILES: int = Field(default=2000, ge=1)                   # file al massimo in uno snapshot
    SNAPSHOT_MAX_FILE_BYTES: int = Field(default=2_000_000, ge=1000)      # file più grandi si saltano (e si segnalano)
    APPLY_MAX_BYTES: int = Field(default=2_000_000, ge=1000)              # dimensione massima di un file applicato sull'originale
    DIFF_MAX_CHARS: int = Field(default=20000, ge=500)                    # lunghezza massima delle differenze mostrate
    # --- Digest per file (Blocco 8.4) ---
    DIGEST_DIR: str = Field(default="./data/digests")                    # riassunti salvati, fuori dalla cartella di lavoro
    DIGEST_MODEL: str = Field(default="")                                 # vuoto = MEMORY_COMPACTOR_MODEL (modello veloce)
    DIGEST_MAX_FILE_BYTES: int = Field(default=400_000, ge=1000)          # file più grandi non si riassumono (si segnalano)
    DIGEST_MAX_FILES_PER_RUN: int = Field(default=150, ge=1)              # file al massimo per esecuzione (si riprende dopo)
    DIGEST_SEGMENT_CHARS: int = Field(default=30000, ge=2000)             # un file più lungo si legge a segmenti
    DIGEST_MAX_SEGMENTS: int = Field(default=6, ge=1)                     # oltre: copertura parziale, dichiarata
    DIGEST_OUT_TOKENS: int = Field(default=500, ge=50)                    # stima dei token di ogni risposta (per il costo)
    DIGEST_MAX_CHARS: int = Field(default=3000, ge=200)                   # lunghezza massima di un riassunto salvato
    DIGEST_CONCURRENCY: int = Field(default=3, ge=1, le=8)
    DIGEST_MAX_SECONDS: int = Field(default=600, ge=10)                   # tempo massimo di un'esecuzione
    DIGEST_MAX_TOKENS: int = Field(default=2000, ge=100)                  # tetto di token della risposta del modello (i modelli piccoli rifiutano valori alti)
    DIGEST_ADOPT_LEGACY: bool = Field(default=True)                       # riusa anche i digest delle chat vecchie, fatti prima della cache (app a utente singolo)
    DIGEST_RETRIES: int = Field(default=2, ge=0, le=5)                    # nuovi tentativi per errori transitori (502, timeout, rete)
    DIGEST_RETRY_DELAY_S: float = Field(default=2.0, ge=0.0)              # attesa prima del tentativo n: n × questo valore
    # Mappa container ⇄ PC per mostrare/accettare percorsi Windows (vedi services/path_map.py). Es.: /workspace=C:\Users\te\Progetti
    WORKSPACE_PATH_MAP: str = Field(default="")
    KG_WORKSPACE_MAX_DEPTH: int = Field(default=12)          # profondità massima di discesa nelle sottocartelle
    # Blocco 7.3: vettori di entità/relazioni in Qdrant e ricerca (strumento `lightrag_search`)
    KG_VECTORS_ENABLED: bool = Field(default=True)           # False: nessun embedding del grafo (ricerca solo lessicale)
    KG_SEARCH_TOP_ENTITIES: int = Field(default=8)           # entità di partenza trovate per somiglianza
    KG_SEARCH_TOP_RELATIONS: int = Field(default=8)          # relazioni di partenza trovate per somiglianza
    KG_SEARCH_MAX_HOPS: int = Field(default=2)               # salti massimi lungo le relazioni (multi-hop)
    KG_SEARCH_MAX_NODES: int = Field(default=30)             # entità al massimo in un risultato
    KG_SEARCH_MAX_EVIDENCE: int = Field(default=6)           # brani di prova (testo originale) al massimo
    KG_SEARCH_EVIDENCE_CHARS: int = Field(default=700)       # caratteri massimi di ogni brano di prova
    KG_SEARCH_MIN_SCORE: float = Field(default=0.0)         # somiglianza minima (coseno) per un punto di partenza
    # Blocco R1: retriever unico (strumento `knowledge_search`): L0 = ricerca nei documenti (Qdrant), L1 = Mappa (analisi),
    # L2 = grafo. Spento: l'agente ha di nuovo `lightrag_search` e nient'altro cambia.
    RETRIEVAL_UNIFIED: bool = Field(default=True)
    RETRIEVAL_MAX_EVIDENCE: int = Field(default=10)          # brani al massimo in un risultato (tutti gli strati insieme)
    RETRIEVAL_L0_TOP_K: int = Field(default=0)               # passaggi chiesti a Qdrant (0 = CONTEXT_DOC_TOP_K)
    RETRIEVAL_MAX_GRAPH_SOURCES: int = Field(default=3)      # fonti del grafo interrogate quando i file scelti sono più d'uno
    RETRIEVAL_MAP_MAX_LINES: int = Field(default=4)          # righe della Mappa riportate per documento
    RETRIEVAL_PRE_ENABLED: bool = Field(default=True)        # l'agente con documenti scelti/nominati parte già con la ricerca fatta (nessuna chiamata al modello)
    RETRIEVAL_GRAPH_MIN_SCORE: float = Field(default=0.30, ge=0.0, le=1.0)   # sotto questa somiglianza entità/relazioni del grafo sono rumore (vicini a caso)
    LAYERS_BACKFILL_ON_START: bool = Field(default=True)     # all'avvio riallinea la tabella dei livelli ai dati esistenti (non scrive altro)
    RETRIEVAL_RAG_GRAPH: bool = Field(default=True)          # la rotta RAG aggiunge al contesto il grafo dei documenti consultati (L2)
    RETRIEVAL_GRAPH_PROMPT_MAX_CHARS: int = Field(default=4000)   # spazio massimo del blocco «Grafo» nel prompt
    RETRIEVAL_LEXICAL_GATE: bool = Field(default=True)       # scarta i brani che non nominano nulla della domanda (vedi retrieval.py)
    # Blocco 7.4: generazione di quiz e flashcard dai contenuti del grafo (una richiesta al modello, più un eventuale
    # nuovo tentativo con la correzione del formato: il tetto è dichiarato all'utente prima e non si supera mai)
    GEN_MODEL: str = Field(default="jarvis-worker")
    GEN_MAX_OUTPUT_TOKENS: int = Field(default=3500)
    GEN_TIMEOUT_S: int = Field(default=120)
    GEN_MATERIAL_CHARS: int = Field(default=12000)           # testo della fonte inviato al modello (campionato se più lungo)
    GEN_MAX_ITEMS: int = Field(default=20)                   # domande o carte al massimo per richiesta
    GEN_MAX_CALLS: int = Field(default=3)                    # richieste al modello al massimo (tentativi e riprove compresi)
    GEN_MAX_CONCURRENT: int = Field(default=2)               # generazioni contemporanee

    # --- Audio STT/TTS a plugin (Fase 7.7) ---
    # Spento di default: l'audio dell'utente (e il testo da leggere) esce verso un provider, quindi serve un'attivazione esplicita.
    AUDIO_ENABLED: bool = Field(default=False)
    AUDIO_PLUGINS: str = Field(default="")                   # «pacchetto.modulo:fabbrica» separati da virgola: provider esterni
    AUDIO_STT_PROVIDER: str = Field(default="omniroute")
    AUDIO_TTS_PROVIDER: str = Field(default="omniroute")
    AUDIO_STT_MODEL: str = Field(default="")                 # vuoto = trascrizione non configurata (501)
    AUDIO_TTS_MODEL: str = Field(default="")                 # vuoto = sintesi non configurata (501)
    AUDIO_TTS_VOICE: str = Field(default="alloy")
    AUDIO_MAX_BYTES: int = Field(default=25_000_000)         # tetto del file audio caricato
    AUDIO_TTS_MAX_CHARS: int = Field(default=4000)           # tetto del testo da leggere
    AUDIO_TIMEOUT_S: int = Field(default=120)
    AUDIO_MAX_CONCURRENT: int = Field(default=2)

    # --- Chunking (caratteri, non token: ~4 caratteri per token in italiano) ---
    CHUNK_SIZE_CHARS: int = Field(default=1000)
    CHUNK_OVERLAP_CHARS: int = Field(default=150)

    # --- Upload ---
    MAX_UPLOAD_MB: int = Field(default=50)

    # --- Documenti caricati (PDF originali) ---
    UPLOAD_DIR: str = Field(default="./data/uploads")

    # --- OCR e immagini pagina (Fase 3) ---
    OCR_ENABLED: bool = Field(default=True)  # OCR Tesseract per scansioni e immagini
    OCR_LANGS: str = Field(default="ita+eng")
    OCR_DPI: int = Field(default=300)  # risoluzione di rendering per l'OCR (scale = DPI/72 ≈ 4.17; sotto i 300 Tesseract degrada)
    OCR_PAGE_TIMEOUT_S: int = Field(default=90)
    OCR_MAX_PAGES: int = Field(default=300)  # pagine oltre il limite non vengono lette (contate come non lette)
    OCR_MIN_PAGE_CHARS: int = Field(default=25)  # pagine con meno caratteri alfanumerici passano dall'OCR
    SAVE_PAGE_IMAGES: bool = Field(default=True)  # salva data/pages/<doc_id>/<n>.png
    PAGE_IMAGE_DPI: int = Field(default=110)
    PAGE_IMAGES_MAX_PAGES: int = Field(default=400)

    # --- Visione cloud-assisted (Fase 4, via OmniRoute) ---
    # Solo su richiesta esplicita dell'utente: le immagini delle pagine lasciano il computer. Pensata per
    # manoscritti, formule, lavagne e scansioni pessime; i PDF digitali puliti restano sul parser locale.
    VISION_ENABLED: bool = Field(default=True)
    VISION_MODEL: str = Field(default="jarvis-vision-router")  # nome del router visione in OmniRoute
    VISION_TIMEOUT_S: int = Field(default=120)
    VISION_MAX_PAGES: int = Field(default=40)  # tetto di pagine inviate al cloud per documento (costo e privacy)
    VISION_DPI: int = Field(default=150)  # rendering delle pagine PDF inviate al modello
    VISION_MAX_SIDE: int = Field(default=2000)  # lato massimo (px) dell'immagine inviata
    VISION_MAX_OUTPUT_TOKENS: int = Field(default=4096)

    # --- Immagini inviate direttamente al modello della chat (Fase 4) ---
    CHAT_IMAGE_MAX_COUNT: int = Field(default=4)  # immagini per messaggio
    CHAT_IMAGE_MAX_BYTES: int = Field(default=8 * 1024 * 1024)  # peso massimo di ogni immagine ricevuta
    CHAT_IMAGE_MAX_SIDE: int = Field(default=1280)  # lato massimo (px) dopo la ricodifica: inviata al modello e salvata
    # Quante immagini passate (messaggi con immagini) il modello rivede nelle domande successive: 0 = mai.
    CHAT_IMAGE_HISTORY: int = Field(default=1)

    # --- Tool agentici (Fase 5): policy, audit e FileSystem read-only dell'MCP locale ---
    # Stato modificabile a runtime dall'utente (allowlist directory + kill switch): file JSON scritto in modo atomico.
    TOOLS_POLICY_FILE: str = Field(default="./data/tools_policy.json")
    # Una riga JSON per ogni chiamata a un tool locale (anche rifiutata). Rotazione 5 MB x 10.
    TOOL_AUDIT_LOG_FILE: str = Field(default="./logs/tool_audit.log")
    FS_MAX_READ_BYTES: int = Field(default=1024 * 1024)  # byte massimi restituiti da una singola lettura
    FS_MAX_LIST_ENTRIES: int = Field(default=500)  # voci massime restituite da un elenco di cartella
    TOOL_TIMEOUT_S: int = Field(default=15)  # tempo massimo di una chiamata a un tool locale
    TOOL_RATE_LIMIT_PER_MIN: int = Field(default=120)  # chiamate ai tool locali al minuto (tutte le origini)

    # --- Terminale sandboxato (Fase 5, Blocco 5.2) ---
    # Cartella di lavoro dei processi: dentro il filesystem del container (NON su un bind mount, dove chown non
    # funziona). Una sottocartella per chat; effimera (sparisce se il container viene ricreato).
    TERMINAL_WORK_DIR: str = Field(default="/tmp/jarvis-sandbox")
    # Utente/gruppo non privilegiati con cui girano i processi. Mai 0: il backend (root) non deve prestarsi.
    TERMINAL_UID: int = Field(default=65534)
    TERMINAL_GID: int = Field(default=65534)
    # Fail-closed: se non si può separare il processo dal backend (cambio utente) o togliergli la rete (seccomp),
    # il terminale rifiuta di eseguire. Mettere False solo sapendo cosa si perde (lo dichiara anche l'audit).
    TERMINAL_REQUIRE_UID_DROP: bool = Field(default=True)
    TERMINAL_REQUIRE_NET_ISOLATION: bool = Field(default=True)
    TERMINAL_TIMEOUT_S: int = Field(default=30)  # tempo massimo di default di un'esecuzione (orologio reale)
    TERMINAL_MAX_TIMEOUT_S: int = Field(default=120)  # tetto richiedibile dal chiamante
    TERMINAL_MEMORY_MB: int = Field(default=512)  # RLIMIT_AS
    TERMINAL_MAX_PROCESSES: int = Field(default=128)  # RLIMIT_NPROC (conta i processi dell'utente sandbox)
    TERMINAL_MAX_FILE_MB: int = Field(default=20)  # RLIMIT_FSIZE: dimensione massima di un singolo file scritto
    TERMINAL_MAX_OPEN_FILES: int = Field(default=256)  # RLIMIT_NOFILE
    TERMINAL_MAX_OUTPUT_BYTES: int = Field(default=64 * 1024)  # stdout e stderr restituiti (testa + coda)
    TERMINAL_MAX_CODE_CHARS: int = Field(default=50_000)  # lunghezza massima dello script
    TERMINAL_WORKDIR_MAX_MB: int = Field(default=200)  # quota della cartella di lavoro di una chat
    TERMINAL_MAX_CONCURRENT: int = Field(default=2)  # esecuzioni simultanee (le altre ricevono "busy")
    TERMINAL_APPROVAL_TIMEOUT_S: int = Field(default=300)  # attesa dell'approvazione umana prima di negare
    TERMINAL_MAX_PENDING_APPROVALS: int = Field(default=10)

    # --- Host-Bridge: terminale nativo di Windows via SSH (Fase 8, Blocco 8.1) ---
    # Il container raggiunge l'OpenSSH Server dell'host Windows con una chiave Ed25519 DEDICATA, montata in sola lettura.
    # `HOST_BRIDGE_USER` vuoto = bridge non configurato (nessun tentativo di connessione, mai).
    HOST_BRIDGE_HOST: str = Field(default="host.docker.internal")
    HOST_BRIDGE_PORT: int = Field(default=22)
    HOST_BRIDGE_USER: str = Field(default="")
    HOST_BRIDGE_KEY_FILE: str = Field(default="/run/secrets/host_bridge/id_ed25519")
    # Passphrase della chiave: sta solo nell'ambiente del backend (il sandbox del terminale non può leggerlo), così
    # anche se uno script riuscisse a leggere il file della chiave, senza la passphrase non gli servirebbe a nulla.
    HOST_BRIDGE_KEY_PASSPHRASE: str = Field(default="")
    # Impronta della chiave dell'host (formato known_hosts). Controllo STRETTO: nessuna fiducia al primo contatto.
    HOST_BRIDGE_KNOWN_HOSTS_FILE: str = Field(default="/run/secrets/host_bridge/known_hosts")
    HOST_BRIDGE_CONNECT_TIMEOUT_S: int = Field(default=10)

    # --- Esecuzione sull'host (Fase 8, Blocco 8.2) ---
    HOST_TERMINAL_TIMEOUT_S: int = Field(default=30)
    HOST_TERMINAL_MAX_TIMEOUT_S: int = Field(default=120)
    HOST_TERMINAL_MAX_OUTPUT_BYTES: int = Field(default=65536)   # per ciascuno tra stdout e stderr
    # Tetto sul testo del comando. Fino a ~2000 caratteri viaggia sulla riga di comando (limite Windows ~8000, testo codificato
    # ~2,7 volte più lungo); oltre passa da stdin (vedi host_bridge.build_remote_invocation).
    HOST_TERMINAL_MAX_CODE_CHARS: int = Field(default=10_000)

    # --- SearxNG ---
    SEARXNG_BASE_URL: str = Field(default="http://localhost:8080")

    # --- OmniRoute ---
    OMNIROUTE_BASE_URL: str = Field(default="http://localhost:11500")
    OMNIROUTE_API_KEY: str = Field(default="")

    # --- File e immagini generati nelle risposte (Fase 9.12) ---
    GENERATED_DIR: str = Field(default="./data/generated")           # nel volume dati: sopravvive ai riavvii
    GENERATED_RETENTION_DAYS: int = Field(default=30)                # poi il file viene eliminato da solo
    GENERATED_MAX_BYTES: int = Field(default=20 * 1024 * 1024)       # peso massimo di ogni file creato
    GENERATED_MAX_CONTENT_CHARS: int = Field(default=400_000)        # testo massimo che il modello può scrivere in un file
    IMAGE_MODEL: str = Field(default="")                             # modello immagine di OmniRoute; vuoto = tool disattivato
    IMAGE_SIZE: str = Field(default="1024x1024")
    IMAGE_TIMEOUT_S: int = Field(default=180)

    # --- Tool esterni via MCP di OmniRoute (Fase 5, Blocco 5.3) ---
    # Vuoto = derivato da OMNIROUTE_BASE_URL (stessa origine, /api/mcp/stream; il suffisso /v1 viene ignorato).
    OMNIROUTE_MCP_URL: str = Field(default="")
    # Allowlist dei tool di OmniRoute che JARVIS può usare (separati da virgola). Gli altri restano invisibili.
    EXTERNAL_MCP_TOOLS: str = Field(
        default="omniroute_web_search,omniroute_web_fetch,omniroute_cost_report,omniroute_check_quota"
    )
    EXTERNAL_MCP_TIMEOUT_S: int = Field(default=30)
    EXTERNAL_MCP_MAX_RESULT_CHARS: int = Field(default=20000)
    EXTERNAL_MCP_MAX_RESPONSE_BYTES: int = Field(default=2 * 1024 * 1024)
    EXTERNAL_MCP_CATALOG_TTL_S: int = Field(default=300)

    # --- Agente (Fase 5, Blocco 5.4): ciclo ReAct con eventi AG-UI ---
    AGENT_MAX_STEPS: int = Field(default=16)               # turni del modello con strumenti prima di forzare la risposta
    SAVED_TOOLS_ENABLED: bool = Field(default=True)       # interruttore generale degli strumenti salvati dall'agente (11.4)
    AGENT_CALL_FORMAT: str = Field(default="auto")        # auto = <tool_call> e, se il modello non lo scrive, blocco ```json; oppure «tag» / «fence» fissi
    # --- Automazioni (Blocco 12.2) ---
    AUTOMATIONS_ENABLED: bool = Field(default=True)             # interruttore generale: falso = nessuna automazione parte (né a orario né a evento)
    AUTOMATION_TICK_S: int = Field(default=20)                  # ogni quanti secondi si controlla se qualcosa è in scadenza
    AUTOMATION_RUN_TIMEOUT_S: int = Field(default=900)          # tempo massimo di una esecuzione (poi si ferma)
    AUTOMATION_CATCHUP_H: int = Field(default=6)                # se il backend era spento: si recupera UNA esecuzione solo se la scadenza è più recente di così
    AUTOMATION_EVENT_COOLDOWN_S: int = Field(default=60)        # una automazione a evento parte al massimo una volta in questo intervallo
    AUTOMATION_MAX_PER_USER: int = Field(default=30)
    AUTOMATION_MIN_INTERVAL_MIN: int = Field(default=5)         # intervallo minimo di una automazione «ogni N minuti»
    AUTOMATION_TIMEZONE: str = Field(default="Europe/Rome")     # fuso degli orari «alle 08:00»
    AGENT_RETRY_MODEL: str = Field(default="")            # modello/combo di riserva se quello scelto scrive solo ragionamento (vuoto = nessuno)
    AGENT_PROMISE_NUDGES: int = Field(default=2)          # «procedo con…» senza chiamata: quante volte si chiede di scriverla prima di accettarla come risposta
    AGENT_EMPTY_RETRIES: int = Field(default=3)           # risposte vuote del modello ripetute in silenzio prima di contare un errore
    AGENT_MAX_FORMAT_ERRORS: int = Field(default=2)       # risposte con chiamata malformata consecutive tollerate
    AGENT_MAX_REPEATS: int = Field(default=2)             # esecuzioni identiche (stesso tool e argomenti) ammesse
    AGENT_PLANNING_ENABLED: bool = Field(default=True)    # Fase 6.4: il modello può registrare/rivedere un piano (`agent_plan`, evento AG-UI `plan`)
    AGENT_MAX_PLAN_REVISIONS: int = Field(default=4)      # piani/revisioni accettati per esecuzione (non consumano i passi)
    AGENT_MAX_ATTEMPTS: int = Field(default=3)            # tentativi falliti CONSECUTIVI (script con errore) prima di fermarsi e spiegare
    AGENT_LIVE_OUTPUT_MAX_CHARS: int = 65536
    AGENT_LLM_TIMEOUT_S: int = Field(default=120)         # per ogni risposta del modello
    AGENT_RUN_TIMEOUT_S: int = Field(default=1800)        # intera esecuzione, attese di approvazione comprese
    AGENT_RESULT_MAX_CHARS: int = Field(default=3000)     # per ogni testo di un risultato rimandato al modello (stdout/stderr compattati)
    AGENT_UI_MAX_CHARS: int = Field(default=20000)        # per ogni testo inviato al frontend (stdout, stderr, codice)
    AGENT_CONTEXT_MAX_CHARS: int = Field(default=120000)  # oltre (~30k token), i risultati più vecchi vengono sostituiti da un segnaposto
    AGENT_MAX_CONCURRENT_RUNS: int = Field(default=3)
    AGENT_STREAMING: bool = Field(default=True)           # token per token (text_delta / reasoning_delta) se il client LLM lo supporta
    AGENT_LLM_TOTAL_TIMEOUT_S: int = Field(default=600)   # durata massima di UNA risposta in streaming (AGENT_LLM_TIMEOUT_S = silenzio massimo)
    ROUTER_LLM_BELOW: float = Field(default=0.5)          # spareggio anche quando la risposta diretta è scelta con confidenza sotto questa soglia
    AGENT_KEEPALIVE_S: int = Field(default=15)            # commento SSE durante le attese (approvazioni) per non far chiudere la connessione
    # Esecuzione in background (Blocco 11.2): se il client si disconnette (iPhone in background) l'agente CONTINUA invece di
    # essere annullato; gli eventi si riattaccano con GET /agent/runs/{id}/events. Lo stop esplicito resta POST /agent/stop.
    # Notifiche push (Blocco 11.3): richiedono HTTPS (su iPhone: app installata sulla Home + Tailscale HTTPS). Senza sottoscrizioni non
    # succede nulla. La chiave VAPID si crea da sola al primo avvio e vive nel volume dati (non va mai committata).
    PUSH_ENABLED: bool = Field(default=True)
    VAPID_KEY_FILE: str = Field(default="./data/vapid_private.pem")
    VAPID_SUBJECT: str = Field(default="mailto:jarvis@localhost")
    AGENT_BACKGROUND_ENABLED: bool = Field(default=True)
    AGENT_AWAY_APPROVAL_TIMEOUT_S: int = Field(default=3600)  # attesa di un permesso quando nessun client è collegato (poi: negato)
    AGENT_RUN_RETAIN_S: int = Field(default=3600)             # per quanto tempo si può rileggere una esecuzione finita

    # --- Router Fast-Track (Fase 5, Blocco 5.5) ---
    ROUTER_ENABLED: bool = Field(default=True)            # False = /chat/auto risponde sempre in modo diretto/RAG (mai agente né web)
    ROUTER_MIN_CONFIDENCE_AGENT: float = Field(default=0.65)  # sotto, una richiesta «da agente» degrada al percorso economico
    ROUTER_MIN_CONFIDENCE_WEB: float = Field(default=0.55)
    ROUTER_LLM_ENABLED: bool = Field(default=False)      # spareggio con un modello leggero nei casi ambigui (costa una chiamata)
    ROUTER_LLM_MODEL: str = Field(default="jarvis-worker")
    ROUTER_LLM_TIMEOUT_S: int = Field(default=15)
    FASTPATH_MAX_SOURCES: int = Field(default=6)          # tetto ai risultati web passati al modello nel percorso veloce
    FASTPATH_CONTEXT_MAX_CHARS: int = Field(default=12000)

    # --- Gemini Decision 1 (Fase 10, blocco 10.1): motore decisionale PRIMARIO del router ---
    # Chiamata DIRETTA a Google (OmniRoute non espone /decisions). Piano gratuito: al modello va SOLO il testo del messaggio
    # dell'utente (mai documenti, comandi host, percorsi interni, segreti). Qualunque errore → fallback euristico tracciato.
    DECISION_ENABLED: bool = Field(default=True)          # False = solo euristica (motivo del fallback: «disabled»)
    # Router: lascia passare a Google nomi di cartelle, percorsi e nomi di comandi (mai segreti, chiavi, .env, SSH). Il piano gratuito può usare
    # i contenuti per migliorare i prodotti: scelta dell'utente (dic 2026), ora acceso di default. Per tornare al blocco: DECISION_ROUTER_ALLOW_PATHS=false nel .env.
    DECISION_ROUTER_ALLOW_PATHS: bool = Field(default=True)
    # Filtro privacy del router: se False (scelta dell'utente, dic 2026) NESSUN controllo, nemmeno su chiavi, token, .env e SSH: il messaggio va sempre a Google.
    # Vale solo per i messaggi della chat; triage e sufficienza dei documenti restano filtrati. DECISION_ROUTER_PRIVACY_FILTER=true nel .env per riattivarlo.
    DECISION_ROUTER_PRIVACY_FILTER: bool = Field(default=False)
    GEMINI_API_KEY: str = Field(default="")                # chiave Google AI Studio (solo nel .env, mai nel codice né nei log)
    DECISION_BASE_URL: str = Field(default="https://generativelanguage.googleapis.com/v1beta")
    DECISION_MODEL: str = Field(default="gemini-decision-1")   # SENZA il prefisso «gemini/» (serve solo a OmniRoute)
    DECISION_TIMEOUT_S: float = Field(default=1.5)         # tetto TOTALE della chiamata (latenza osservata ~0,23 s)
    DECISION_MIN_CONFIDENCE: float = Field(default=0.65)   # sotto, la rotta del modello non si usa (fallback «low_confidence»); misurato 2026-12-02: 0,65 = miglior ibrido
    DECISION_MAX_INPUT_CHARS: int = Field(default=2000)    # il messaggio si taglia a questa lunghezza prima dell'invio
    DECISION_BREAKER_FAILURES: int = Field(default=3)      # errori consecutivi che aprono l'interruttore
    DECISION_BREAKER_COOLDOWN_S: int = Field(default=60)   # attesa prima di riprovare con UNA chiamata di prova
    DECISION_CONTEXT_HINTS: str = Field(default="all")     # off | workdir | all: sì/no sul contesto della chat (mai nomi né contenuti). Misura 2026-12-02: «all» 98,7% (taratura) e 100% (controllo) contro 94,7% e 95,1% di «off»
    # Triage dei segmenti del Grafo (blocco 10.3): un ESTRATTO di ogni segmento di un documento (mai file di codice) va a Google
    # (piano gratuito, filtro segreti/chiavi come per i messaggi) per riconoscere indici, bibliografie, note legali, frontespizi, pagine vuote.
    # Scelta dell'utente (2026-12-02): sempre attivo. Fail-open: qualunque problema → il segmento si estrae come prima.
    DECISION_TRIAGE_ENABLED: bool = Field(default=True)
    DECISION_TRIAGE_MIN_CONFIDENCE: float = Field(default=0.90)   # probabilità minima che NON sia contenuto per saltare il segmento
    DECISION_TRIAGE_EXCERPT_CHARS: int = Field(default=1000)      # estratto inviato (inizio + fine del segmento)
    # Il limite che morde sono i TOKEN al minuto (50.000), non le richieste (200): una chiamata del triage costa ~700 token, una della rotta ~400.
    # 30 al minuto ≈ 21.000 token/min, così restano ~29.000 token/min liberi per la scelta della rotta in chat (misura dell'utente: 44,5K/50K con 120 rpm).
    DECISION_TRIAGE_RPM: int = Field(default=30)
    DECISION_TRIAGE_DAILY_MAX: int = Field(default=3000)          # tetto giornaliero (UTC) di richieste del triage; il piano gratuito ne dà 10.000 al giorno, condivise con la chat
    DECISION_TRIAGE_MAX_SKIP_RATIO: float = Field(default=0.5)    # freno: mai saltare più di questa quota dei segmenti di una fonte
    # Controllo «i passaggi bastano?» (blocco 10.4): domanda + primi passaggi trovati vanno a Google (piano gratuito, filtro segreti come
    # per i messaggi). Solo cautela: al massimo un avviso, non scarta né riordina nulla. Scelta dell'utente (2026-12-02): attivo con interruttore.
    # Una chiamata costa ~1.200 token (contro 50.000/min): 20 al minuto ≈ 24.000 token/min.
    DECISION_SUFFICIENCY_ENABLED: bool = Field(default=True)
    DECISION_SUFFICIENCY_MIN_CONFIDENCE: float = Field(default=0.85)   # avvisa solo se P(bastano) <= 1 - questo valore
    DECISION_SUFFICIENCY_PASSAGES: int = Field(default=5)              # primi passaggi inviati
    DECISION_SUFFICIENCY_PASSAGE_CHARS: int = Field(default=600)       # caratteri massimi per passaggio
    DECISION_SUFFICIENCY_RPM: int = Field(default=20)
    DECISION_SUFFICIENCY_DAILY_MAX: int = Field(default=2000)          # tetto giornaliero (UTC); condiviso con router e triage il limite di 10.000
    # Abbassamento giallo→verde di un comando host MAI VISTO (blocco 10.5b): SPENTO di default finché non misurato con comandi
    # ingannevoli (python -m app.tools.host_lower_eval). Solo giallo→verde, mai in un contesto con contenuto esterno, solo se il codice
    # ha già escluso ogni trucco (comando singolo, caratteri semplici, nessun interprete/rete) e il modello è molto sicuro su DUE domande.
    DECISION_HOST_LOWER_ENABLED: bool = Field(default=False)
    DECISION_HOST_LOWER_MIN_CONFIDENCE: float = Field(default=0.97)    # serve P(solo lettura) >= x e P(può modificare) <= 1 - x
    DECISION_HOST_LOWER_MAX_CODE_CHARS: int = Field(default=300)
    DECISION_HOST_LOWER_RPM: int = Field(default=20)
    DECISION_HOST_LOWER_DAILY_MAX: int = Field(default=500)
    DECISION_LOG_FILE: str = Field(default="./logs/decision_events.jsonl")   # disaccordi, correzioni, fallback (una riga JSON ciascuno)
    DECISION_LOG_MAX_BYTES: int = Field(default=2_000_000)  # oltre, il file ruota (si tiene una copia .1)

    @field_validator(
        "EMBEDDING_BATCH_SIZE", "MAX_UPLOAD_MB", "CONTEXT_LAST_MESSAGES", "CONTEXT_HISTORY_MAX_CHARS",
        "CONTEXT_DOC_TOP_K", "CATALOG_MAX_DOCS", "CATALOG_MAX_CHARS", "MEMORY_MAX_CHARS",
        "ANALYSIS_SINGLE_MAX_CHARS", "ANALYSIS_BLOCK_CHARS", "ANALYSIS_STORE_MAX_CHARS",
        "ANALYSIS_PROMPT_MAX_CHARS", "ANALYSIS_MAX_CHUNKS", "MEMORY_COMPACT_EVERY", "RERANK_CANDIDATES",
        "RERANKER_BATCH_SIZE", "QUERY_EXPANSION_TIMEOUT_S", "QUERY_EXPANSION_MAX_QUERIES", "FULLTEXT_MAX_CHARS", "EXPANSION_MAX_PASSAGES", "FULLDOC_MAX_CHARS",
        "OCR_DPI", "OCR_PAGE_TIMEOUT_S", "OCR_MAX_PAGES", "OCR_MIN_PAGE_CHARS", "PAGE_IMAGE_DPI", "PAGE_IMAGES_MAX_PAGES",
        "VISION_TIMEOUT_S", "VISION_MAX_PAGES", "VISION_DPI", "VISION_MAX_SIDE", "VISION_MAX_OUTPUT_TOKENS",
        "CHAT_IMAGE_MAX_COUNT", "CHAT_IMAGE_MAX_BYTES", "CHAT_IMAGE_MAX_SIDE",
        "FS_MAX_READ_BYTES", "FS_MAX_LIST_ENTRIES", "TOOL_TIMEOUT_S", "TOOL_RATE_LIMIT_PER_MIN",
        "TERMINAL_UID", "TERMINAL_GID", "TERMINAL_TIMEOUT_S", "TERMINAL_MAX_TIMEOUT_S", "TERMINAL_MEMORY_MB",
        "TERMINAL_MAX_PROCESSES", "TERMINAL_MAX_FILE_MB", "TERMINAL_MAX_OPEN_FILES", "TERMINAL_MAX_OUTPUT_BYTES",
        "TERMINAL_MAX_CODE_CHARS", "TERMINAL_WORKDIR_MAX_MB", "TERMINAL_MAX_CONCURRENT",
        "TERMINAL_APPROVAL_TIMEOUT_S", "TERMINAL_MAX_PENDING_APPROVALS",
        "EXTERNAL_MCP_TIMEOUT_S", "EXTERNAL_MCP_MAX_RESULT_CHARS", "EXTERNAL_MCP_MAX_RESPONSE_BYTES",
        "EXTERNAL_MCP_CATALOG_TTL_S", "HOST_BRIDGE_CONNECT_TIMEOUT_S",
        "HOST_TERMINAL_TIMEOUT_S", "HOST_TERMINAL_MAX_TIMEOUT_S", "HOST_TERMINAL_MAX_OUTPUT_BYTES", "HOST_TERMINAL_MAX_CODE_CHARS",
        "AGENT_MAX_STEPS", "AGENT_MAX_REPEATS", "AGENT_MAX_PLAN_REVISIONS", "AGENT_MAX_ATTEMPTS", "AGENT_LLM_TIMEOUT_S", "AGENT_RUN_TIMEOUT_S", "AGENT_RESULT_MAX_CHARS", "AGENT_UI_MAX_CHARS",
        "AGENT_CONTEXT_MAX_CHARS", "AGENT_MAX_CONCURRENT_RUNS", "AGENT_KEEPALIVE_S", "AGENT_AWAY_APPROVAL_TIMEOUT_S", "AGENT_RUN_RETAIN_S",
        "USER_MEMORY_MAX_ITEMS", "USER_MEMORY_MAX_ITEM_CHARS", "USER_MEMORY_PROMPT_MAX_CHARS",
        "REFLECTION_EVERY", "REFLECTION_TIMEOUT_S", "REFLECTION_MAX_PROPOSALS",
        "KG_EXTRACT_TIMEOUT_S", "KG_EXTRACT_MAX_OUTPUT_TOKENS", "KG_EXTRACT_CONCURRENCY", "KG_SEGMENT_CHARS",
        "KG_MAX_SEGMENTS_PER_SOURCE", "KG_MAX_ENTITIES_PER_SEGMENT", "KG_MAX_RELATIONS_PER_SEGMENT",
        "KG_MAX_CONCURRENT_JOBS", "KG_CACHE_MAX_ENTRIES",
        "KG_WORKSPACE_MAX_FILES", "KG_WORKSPACE_MAX_FILE_BYTES", "KG_WORKSPACE_MAX_DEPTH",
        "KG_SEARCH_TOP_ENTITIES", "KG_SEARCH_TOP_RELATIONS", "KG_SEARCH_MAX_HOPS", "KG_SEARCH_MAX_NODES",
        "KG_SEARCH_MAX_EVIDENCE", "KG_SEARCH_EVIDENCE_CHARS",
        "RETRIEVAL_MAX_EVIDENCE", "RETRIEVAL_GRAPH_PROMPT_MAX_CHARS", "RETRIEVAL_MAX_GRAPH_SOURCES", "RETRIEVAL_MAP_MAX_LINES",
        "GEN_MAX_OUTPUT_TOKENS", "GEN_TIMEOUT_S", "GEN_MATERIAL_CHARS", "GEN_MAX_ITEMS", "GEN_MAX_CALLS", "GEN_MAX_CONCURRENT", "AUDIO_MAX_BYTES", "AUDIO_TTS_MAX_CHARS", "AUDIO_TIMEOUT_S", "AUDIO_MAX_CONCURRENT",
        "GENERATED_RETENTION_DAYS", "GENERATED_MAX_BYTES", "GENERATED_MAX_CONTENT_CHARS", "IMAGE_TIMEOUT_S",
        "ROUTER_LLM_TIMEOUT_S", "AGENT_LLM_TOTAL_TIMEOUT_S", "FASTPATH_MAX_SOURCES", "FASTPATH_CONTEXT_MAX_CHARS",
        "DECISION_MAX_INPUT_CHARS", "DECISION_TRIAGE_EXCERPT_CHARS", "DECISION_TRIAGE_RPM", "DECISION_TRIAGE_DAILY_MAX", "DECISION_SUFFICIENCY_PASSAGES", "DECISION_SUFFICIENCY_PASSAGE_CHARS", "DECISION_SUFFICIENCY_RPM", "DECISION_SUFFICIENCY_DAILY_MAX", "DECISION_HOST_LOWER_MAX_CODE_CHARS", "DECISION_HOST_LOWER_RPM", "DECISION_HOST_LOWER_DAILY_MAX", "DECISION_BREAKER_FAILURES", "DECISION_BREAKER_COOLDOWN_S", "DECISION_LOG_MAX_BYTES",
    )
    @classmethod
    def _validate_positive_int(cls, v: int, info) -> int:
        if v < 1:
            raise ValueError(f"{info.field_name} deve essere >= 1, ricevuto: {v}")
        return v

    @field_validator(
        "ROUTER_MIN_CONFIDENCE_AGENT", "ROUTER_MIN_CONFIDENCE_WEB", "ROUTER_LLM_BELOW", "REFLECTION_MIN_CONFIDENCE",
        "KG_MAX_FAILED_RATIO", "KG_SEARCH_MIN_SCORE", "DECISION_MIN_CONFIDENCE", "DECISION_TRIAGE_MIN_CONFIDENCE", "DECISION_TRIAGE_MAX_SKIP_RATIO", "DECISION_SUFFICIENCY_MIN_CONFIDENCE", "DECISION_HOST_LOWER_MIN_CONFIDENCE",
    )
    @classmethod
    def _validate_unit_interval(cls, v: float, info) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"{info.field_name} deve essere tra 0 e 1, ricevuto: {v}")
        return v

    @property
    def approval_wait_max_s(self) -> int:
        """Attesa massima di un permesso: quella normale, o quella lunga se l'esecuzione in background è attiva (utente via)."""
        if self.AGENT_BACKGROUND_ENABLED:
            return max(self.TERMINAL_APPROVAL_TIMEOUT_S, self.AGENT_AWAY_APPROVAL_TIMEOUT_S)
        return self.TERMINAL_APPROVAL_TIMEOUT_S

    @field_validator("DECISION_TIMEOUT_S")
    @classmethod
    def _validate_decision_timeout(cls, v: float) -> float:
        if not 0.1 <= v <= 30.0:
            raise ValueError(f"DECISION_TIMEOUT_S deve essere tra 0,1 e 30 secondi, ricevuto: {v}")
        return v

    @field_validator("DECISION_CONTEXT_HINTS", mode="before")
    @classmethod
    def _validate_decision_hints(cls, v: object) -> str:
        """off | workdir | all (accetta anche i vecchi true/false)."""
        text = str(v).strip().lower()
        aliases = {"false": "off", "0": "off", "no": "off", "": "off", "true": "all", "1": "all", "yes": "all"}
        text = aliases.get(text, text)
        if text not in ("off", "workdir", "all"):
            raise ValueError(f"DECISION_CONTEXT_HINTS deve essere off, workdir o all, ricevuto: {v}")
        return text

    @field_validator("DECISION_MODEL")
    @classmethod
    def _normalize_decision_model(cls, v: str) -> str:
        """Il nome nel corpo della richiesta è «gemini-decision-1»: il prefisso «gemini/» (OmniRoute) darebbe 404."""
        name = v.strip()
        for prefix in ("gemini/", "models/"):
            if name.startswith(prefix):
                name = name[len(prefix):]
        if not name:
            raise ValueError("DECISION_MODEL non può essere vuoto")
        return name

    @field_validator("DECISION_BASE_URL")
    @classmethod
    def _validate_decision_base_url(cls, v: str) -> str:
        """La chiave viaggia in un'intestazione: solo HTTPS (HTTP ammesso unicamente verso localhost, per i collaudi)."""
        url = v.strip().rstrip("/")
        local = url.startswith(("http://localhost", "http://127.0.0.1"))
        if not (url.startswith("https://") or local):
            raise ValueError("DECISION_BASE_URL deve iniziare con https:// (la chiave API viaggia nell'intestazione)")
        return url

    @field_validator("GEMINI_API_KEY")
    @classmethod
    def _strip_gemini_key(cls, v: str) -> str:
        return v.strip()

    @field_validator("CHAT_IMAGE_HISTORY")
    @classmethod
    def _validate_chat_image_history(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"CHAT_IMAGE_HISTORY deve essere >= 0 (0 = il modello non rivede mai le immagini), ricevuto: {v}")
        return v

    @field_validator("CHAT_MAX_TOKENS")
    @classmethod
    def _validate_chat_max_tokens(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"CHAT_MAX_TOKENS deve essere >= 0 (0 = nessun limite inviato), ricevuto: {v}")
        return v

    @field_validator("EMBEDDING_THREADS")
    @classmethod
    def _validate_threads(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"EMBEDDING_THREADS deve essere >= 0 (0 = automatico), ricevuto: {v}")
        return v

    @field_validator("SEARCH_MIN_SIMILARITY", "SEARCH_RELATIVE_MARGIN", "RERANKER_MIN_SCORE")
    @classmethod
    def _validate_min_similarity(cls, v: float, info) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"{info.field_name} deve essere tra 0 e 1, ricevuto: {v}")
        return v

    @field_validator("RERANKER_MODEL")
    @classmethod
    def _validate_reranker_model(cls, v: str) -> str:
        v = v.strip()
        if not v:
            return ""
        from app.services.reranker import SUPPORTED_RERANKERS  # import pigro: evita il ciclo con config

        if v not in SUPPORTED_RERANKERS:
            raise ValueError(
                f"RERANKER_MODEL '{v}' non supportato. Modelli noti: {', '.join(SUPPORTED_RERANKERS)} "
                "(oppure lascia vuoto per disattivare il reranker)."
            )
        return v

    @model_validator(mode="after")
    def _validate_embedding_model(self) -> "Settings":
        get_spec(self.EMBEDDING_MODEL, self.EMBEDDING_DIM)  # solleva ValueError con messaggio chiaro
        return self

    @property
    def embedding_spec(self) -> EmbeddingSpec:
        """Configurazione (dimensione, prefissi) del modello di embedding attivo."""
        return get_spec(self.EMBEDDING_MODEL, self.EMBEDDING_DIM)

    @property
    def embedding_dim(self) -> int:
        return self.embedding_spec.dim

    @property
    def qdrant_collection_name(self) -> str:
        """Collection del modello attivo: modelli diversi non condividono mai la stessa collection."""
        return collection_name(self.QDRANT_COLLECTION, self.EMBEDDING_MODEL)

    @property
    def kg_vector_collection_name(self) -> str:
        """Collection Qdrant dei vettori del grafo (entità/relazioni): una per modello di embedding, separata dai chunk."""
        return collection_name(f"{self.QDRANT_COLLECTION}_kg", self.EMBEDDING_MODEL)

    @model_validator(mode="after")
    def _validate_terminal(self) -> "Settings":
        if self.TERMINAL_TIMEOUT_S > self.TERMINAL_MAX_TIMEOUT_S:
            raise ValueError("TERMINAL_TIMEOUT_S non può superare TERMINAL_MAX_TIMEOUT_S.")
        if not self.TERMINAL_WORK_DIR.startswith("/"):
            raise ValueError("TERMINAL_WORK_DIR deve essere un percorso assoluto.")
        return self

    @model_validator(mode="after")
    def _validate_host_bridge(self) -> "Settings":
        host = self.HOST_BRIDGE_HOST
        if not host or host != host.strip() or any(ch.isspace() or ch in "/\\@" for ch in host):
            raise ValueError("HOST_BRIDGE_HOST deve essere un nome host o un indirizzo senza spazi né separatori (es. host.docker.internal).")
        if not 1 <= self.HOST_BRIDGE_PORT <= 65535:
            raise ValueError(f"HOST_BRIDGE_PORT deve essere tra 1 e 65535, ricevuto: {self.HOST_BRIDGE_PORT}")
        user = self.HOST_BRIDGE_USER
        if user != user.strip() or len(user) > 128 or any(ord(ch) < 32 or ch == "\x7f" for ch in user):
            raise ValueError("HOST_BRIDGE_USER non valido: niente spazi ai bordi, caratteri di controllo o più di 128 caratteri.")
        for name in ("HOST_BRIDGE_KEY_FILE", "HOST_BRIDGE_KNOWN_HOSTS_FILE"):
            if not getattr(self, name).startswith("/"):
                raise ValueError(f"{name} deve essere un percorso assoluto (visto dal container).")
        if self.HOST_TERMINAL_TIMEOUT_S > self.HOST_TERMINAL_MAX_TIMEOUT_S:
            raise ValueError("HOST_TERMINAL_TIMEOUT_S non può superare HOST_TERMINAL_MAX_TIMEOUT_S.")
        if self.HOST_TERMINAL_MAX_CODE_CHARS > 20_000:
            raise ValueError("HOST_TERMINAL_MAX_CODE_CHARS non può superare 20000 (limite della valutazione del rischio).")
        return self

    @model_validator(mode="after")
    def _validate_chunking(self) -> "Settings":
        if self.CHUNK_SIZE_CHARS < 200:
            raise ValueError(f"CHUNK_SIZE_CHARS deve essere >= 200, ricevuto: {self.CHUNK_SIZE_CHARS}")
        if not 0 <= self.CHUNK_OVERLAP_CHARS < self.CHUNK_SIZE_CHARS // 2:
            raise ValueError(
                "CHUNK_OVERLAP_CHARS deve essere >= 0 e minore di metà CHUNK_SIZE_CHARS "
                f"(ricevuto overlap={self.CHUNK_OVERLAP_CHARS}, size={self.CHUNK_SIZE_CHARS})"
            )
        return self

    @field_validator("LOG_LEVEL")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        v_upper = v.upper()
        if v_upper not in allowed:
            raise ValueError(f"LOG_LEVEL deve essere uno tra {sorted(allowed)}, ricevuto: {v}")
        return v_upper

    @property
    def cors_origins_list(self) -> list[str]:
        """CORS_ORIGINS come lista pulita, per l'uso diretto in CORSMiddleware."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def sqlite_file_path(self) -> Path | None:
        """Percorso del file SQLite estratto dalla DATABASE_URL, se applicabile."""
        if not self.DATABASE_URL.startswith("sqlite"):
            return None
        raw_path = self.DATABASE_URL.split("///")[-1]
        return Path(raw_path)

    def ensure_runtime_directories(self) -> None:
        """Crea le directory 'data', 'logs' e 'uploads' se non esistono già (idempotente)."""
        Path("logs").mkdir(parents=True, exist_ok=True)
        Path(self.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
        sqlite_path = self.sqlite_file_path
        if sqlite_path is not None:
            sqlite_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """Restituisce l'istanza cached delle impostazioni (singleton)."""
    return Settings()
