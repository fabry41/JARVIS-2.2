# JARVIS 2.2

Assistente personale per lo studio e lo sviluppo, pensato per girare **sul tuo computer, per te solo**.
Chatti con i modelli di IA che preferisci, interroghi i tuoi documenti, e lasci che un agente esegua compiti
con strumenti reali, sempre sotto il tuo controllo.

> **Stato:** progetto personale, in sviluppo. Non è pensato per essere esposto a internet.

Backend FastAPI, frontend Next.js (PWA), tutto in Docker. I modelli arrivano da un gateway compatibile con
OpenAI (ad esempio OmniRoute): JARVIS non include nessun modello e nessuna chiave.

---

## Cosa fa

### Chat con i modelli
- Chat in streaming con qualsiasi modello esposto dal tuo gateway, con cronologia, più chat e progetti.
- **Instradamento automatico delle richieste**: un piccolo modello decisore (Gemini, facoltativo) sceglie se una
  richiesta va risolta con risposta diretta, ricerca nei documenti, ricerca sul web o agente. Senza chiave, o se
  il decisore non risponde, scatta un'euristica di riserva: JARVIS funziona comunque.
- Generazione di immagini e di file dalla chat, se il gateway li supporta.
- **Voce**: microfono nel campo di scrittura (trascrizione), pulsante "Ascolta" su ogni risposta e lettura
  automatica opzionale. Il microfono richiede `https` o `localhost`.

  <img width="1919" height="916" alt="image" src="https://github.com/user-attachments/assets/cd66808d-25f1-4628-8df6-78c3d9d26d43" />


### I tuoi documenti
- Caricamento di PDF e altri documenti, con estrazione del testo, OCR per le scansioni e suddivisione in parti.
- Ricerca semantica su **Qdrant**, con riscrittura della domanda, riordino dei risultati (reranker) e controllo
  che le fonti sostengano davvero la risposta.
- **Grafo della conoscenza**: concetti e relazioni estratti dai documenti, usati per le domande trasversali.
- Cartelle del PC collegabili in **sola lettura** (workspace): JARVIS legge i tuoi file senza poterli modificare.

<img width="1919" height="915" alt="image" src="https://github.com/user-attachments/assets/cf48e882-6cf7-4f31-aee2-a6c88b41d736" />

<img width="1919" height="915" alt="image" src="https://github.com/user-attachments/assets/9d5b10ec-a947-4dd7-b22b-43e7f62a36a6" />


### Memoria
- Ricorda ciò che gli dici di te tra una chat e l'altra, con compattazione periodica.
- Un filtro scarta password, token e chiavi prima che vengano salvati.

### Agente con strumenti
- L'agente ragiona a passi (ReAct) e usa strumenti: file, shell in una sandbox, **terminale sul computer Windows**
  tramite SSH (host bridge), ricerca web (anche con gli strumenti MCP del gateway).
- **Ogni azione passa da un controllo dei rischi.** Quelle pericolose chiedono la tua approvazione, e c'è un
  **kill switch** nelle impostazioni. Tutto viene registrato in un audit.
- **Strumenti salvati**: l'agente (o tu con un pulsante) può salvare un comando riutilizzabile e rilanciarlo.
  Non vengono mai salvate chiavi, token o password.
- **Automazioni**: compiti a orario (un prompt o uno strumento salvato) o in reazione a un evento, come il
  caricamento di un documento. Ogni esecuzione è una chat a sé, con gli stessi permessi e le stesse approvazioni.

<img width="1632" height="916" alt="image" src="https://github.com/user-attachments/assets/dbcd2405-d390-42ee-9fbe-98abd05c3a66" />


### Telefono e notifiche
- App installabile (PWA). Con Tailscale puoi usarla dall'iPhone e ricevere **notifiche push** quando serve
  una tua approvazione o quando finisce un'automazione.

### Studio e diagnostica
- Viste dedicate allo studio e ai progetti, e un riquadro Diagnostica per controllare lo stato dei servizi.

<img width="1919" height="917" alt="image" src="https://github.com/user-attachments/assets/1a84acc4-c7df-4189-978e-ef5aebca8c80" />


---

## Come è fatto

```mermaid
flowchart LR
    U["Browser / iPhone<br/>PWA Next.js"] -->|HTTP + SSE| B["Backend FastAPI"]
    B --> G["Gateway OpenAI-compatibile<br/>es. OmniRoute"]
    B --> Q[("Qdrant<br/>ricerca semantica")]
    B --> S["SearXNG<br/>ricerca web"]
    B --> D[("Database locale<br/>chat, memoria, grafo")]
    B -.opzionale.-> GM["Gemini<br/>instradamento"]
    B -.SSH.-> H["Terminale Windows<br/>host bridge"]
```

| Servizio | Porta | Ruolo |
|---|---|---|
| frontend | 3003 | interfaccia web |
| backend | 8000 | API, agente, ricerca, automazioni |
| qdrant | 6333 | indice dei documenti |
| searxng | 8080 | ricerca web |

---

## Requisiti

- Windows con **Docker Desktop** (Linux e macOS dovrebbero funzionare con `setup.sh`, ma non sono stati provati).
- **Git Bash** per `setup.sh`; per il terminale host serve anche OpenSSH Client.
- Un **gateway compatibile con OpenAI** con i tuoi modelli, ad esempio OmniRoute, e la sua chiave.
- Facoltativi: una chiave Google AI Studio (instradamento), Tailscale (uso dal telefono).

## Avvio rapido

1. Installa Docker Desktop.
2. Copia `.env.example` in `.env` (lo fa anche lo script) ed esegui `setup.bat` (o `./setup.sh`): genera i segreti,
   chiede la password di amministratore e avvia i container.
3. Se `setup.bat` dà errori di percorso, dalla cartella del progetto basta `docker compose up -d`.
4. Apri `http://localhost:3003`, accedi e segui la procedura guidata: inserisci l'indirizzo e la tua chiave del
   gateway. **La chiave non è inclusa nel progetto.**

Dopo una modifica al codice: `docker compose up -d --build backend` (o `frontend`).

## Configurazione

Tutto si regola dal file `.env`: in `.env.example` trovi le variabili principali con un commento. Quelle non elencate (per esempio `AUTOMATIONS_ENABLED` e `DECISION_ENABLED`, entrambe attive di default) si aggiungono al `.env` solo se vuoi cambiarle; l'elenco completo, con i valori predefiniti, è in `backend/app/core/config.py`. Le più utili:

| Variabile | A cosa serve |
|---|---|
| `OMNIROUTE_BASE_URL`, `OMNIROUTE_API_KEY` | gateway dei modelli |
| `GEMINI_API_KEY`, `DECISION_ENABLED` | instradamento con il decisore |
| `WORKSPACE_HOST_DIR`, `WORKSPACE_PATH_MAP` | cartella del PC letta in sola lettura |
| `AUDIO_ENABLED`, `AUDIO_STT_MODEL`, `AUDIO_TTS_MODEL` | voce |
| `AUTOMATIONS_ENABLED` | automazioni |

## Sicurezza (leggi prima di condividere o pubblicare)

- Le azioni dell'agente passano da un controllo dei rischi e, quando serve, dalla tua approvazione.
  Il kill switch è nelle impostazioni.
- Per usarlo dal telefono usa Tailscale (`tailscale serve`), **non Funnel**: Funnel espone il servizio a internet.
- Le "chiavi" che trovi in `backend/tests/` sono valori finti usati dai test dei filtri anti-segreti.

## Guide

- [`docs/GUIDA_NOTIFICHE_IPHONE.md`](docs/GUIDA_NOTIFICHE_IPHONE.md): notifiche push su iPhone (Tailscale + PWA)
- [`docs/GUIDA_VOCE.md`](docs/GUIDA_VOCE.md): microfono e lettura ad alta voce
- [`docs/AUTOMAZIONI.md`](docs/AUTOMAZIONI.md): compiti a orario o a evento
- [`docs/STRUMENTI_SALVATI.md`](docs/STRUMENTI_SALVATI.md): comandi riutilizzabili creati dall'agente
- [`docs/HOST_BRIDGE.md`](docs/HOST_BRIDGE.md): terminale sul computer Windows
- [`docs/WORKSPACE.md`](docs/WORKSPACE.md): cartelle del PC in sola lettura
- [`docs/DECISION.md`](docs/DECISION.md): instradamento dei messaggi

## Struttura del progetto

```
backend/    API FastAPI, agente, ricerca, memoria, automazioni, test (pytest)
frontend/   interfaccia Next.js / PWA, test (vitest)
docs/       guide
scripts/    script di supporto (host bridge Windows, diagnostica)
```
## Test

- Backend: `cd backend && python -m pytest -q`
- Frontend: `cd frontend && npx vitest run`

## Licenza

Distribuito con licenza [MIT](LICENSE).

## Nota sul nome

JARVIS è il nome di questo progetto personale e indipendente. Non è affiliato, sponsorizzato né approvato da Marvel, Disney o dai titolari di qualsiasi opera o marchio che usi un nome simile.
