# Gemini Decision 1 come motore del router (Fase 10, blocco 10.1)

Decision 1 **decide per prima** la rotta di ogni richiesta (`direct` / `rag` / `web` / `agent`). L'euristica di prima resta
come **fallback sempre tracciato**. Il modello non genera testo: risponde a domande chiuse con probabilità e confidenza.

## Come si attiva
1. Nel `.env` (non incollare mai la chiave in chat): `GEMINI_API_KEY=<chiave Google AI Studio>`
2. `docker compose up -d --build backend` (la compose passa già il `.env` al backend).
3. Diagnostica → riquadro **Gemini Decision 1** → **Prova**: una chiamata vera con una frase fissa.
   Se non funziona, il riquadro dice il motivo (chiave rifiutata, modello non trovato, rete…).

Senza chiave, o con `DECISION_ENABLED=false`, JARVIS si comporta esattamente come prima.

## Cosa succede a ogni messaggio (`/chat/auto`)
1. L'euristica calcola comunque la sua decisione (locale, nessuna chiamata).
2. Se la rotta è **forzata a mano** o il router è spento, il modello non viene interpellato.
3. Altrimenti una sola richiesta a Google con tre domande sul **solo testo del messaggio**:
   `rotta` (scelta tra 4), `serve_web` (sì/no), `docs_propri` (sì/no).
4. Se la confidenza della rotta è sotto `DECISION_MIN_CONFIDENCE` (0,65) o c'è qualunque problema → decide l'euristica.
5. Se il modello risponde bene, la proposta passa dalle **stesse soglie e dagli stessi Kill Switch** dell'euristica:
   un blocco attivo vince sempre.
6. Tre **regole di contesto** (il modello non vede documenti selezionati, cartella di lavoro, fonti del Grafo) possono solo
   portare la richiesta verso l'agente, come faceva l'euristica; sono elencate in `engine.overrides`.

Il badge sotto la risposta dice chi ha deciso: **«Decision 1 · 0,99»** oppure **«Euristica · timeout»** (con il motivo; il
tooltip dice cosa proponeva il modello o cosa avrebbe scelto l'euristica). Le rotte scelte a mano non hanno badge.

## Motivi di fallback (`engine.reason`)
`disabled`, `no_api_key`, `breaker_open`, `privacy_blocked`, `empty_input`, `timeout`, `network`, `rate_limited` (429),
`auth` (401/403, oppure 400 con `API_KEY_INVALID`: verificato), `not_found` (404), `bad_request` (altri 4xx), `safety_block` (400 «safety»), `server_error` (5xx),
`http_error`, `invalid_response`, `internal_error`, `low_confidence`.

## Interruttore
Dopo `DECISION_BREAKER_FAILURES` (3) errori **consecutivi** non si chiama più Google per `DECISION_BREAKER_COOLDOWN_S`
(60 s); poi **una sola** chiamata di prova: se riesce l'interruttore si chiude, se fallisce si riapre. I blocchi di privacy,
la chiave assente e l'uso disattivato non contano come errori.

## Privacy (piano gratuito: Google può usare i dati per migliorare i prodotti)
Al modello va **il testo del messaggio** più, se `DECISION_CONTEXT_HINTS` lo prevede, una riga di contesto con soli sì/no (mai nomi né contenuti), tagliato a `DECISION_MAX_INPUT_CHARS` (2000). Non parte (fallback
`privacy_blocked`) un messaggio che contiene: chiavi/token/JWT/chiavi private, assegnazioni tipo `password: …`, righe
`NOME_KEY=…`, `.env`, `secrets/`, materiale SSH, percorsi Windows (`C:\…`), percorsi interni (`/workspace`, `/app`, `/home`…),
cmdlet PowerShell (`Get-…`, `Remove-…`). Nel registro l'anteprima del messaggio è omessa se scatta lo stesso filtro.
Documenti non vengono mai inviati; dei comandi host parte solo il NOME del comando, e solo con l'abbassamento 10.5b acceso (vedi «10.5b»). La chiave viaggia solo nell'intestazione `x-goog-api-key`.

## Registro e contatori
- `backend/logs/decision_events.jsonl` (una riga JSON per evento, ruota a `DECISION_LOG_MAX_BYTES` con copia `.1`):
  `disagreement` (modello ≠ euristica), `fallback` (solo errori «anomali», non chiave assente/spento/interruttore/privacy),
  `correction` (l'utente rigenera con una rotta scelta a mano diversa da quella automatica).
- `GET /router/decision` e Diagnostica: stato, interruttore, latenza p50/p95, token, ripiego per motivo, accordo,
  disaccordi, correzioni, ultimi eventi. Si azzerano al riavvio; il registro no.
- `/router/classify` mostra l'`engine` ma **non** sporca contatori né registro.

## Impostazioni (.env, tutte facoltative tranne la chiave)
| Variabile | Default | Note |
|---|---|---|
| `GEMINI_API_KEY` | vuoto | chiave Google AI Studio; vuoto = solo euristica |
| `DECISION_ENABLED` | `true` | `false` = solo euristica |
| `DECISION_MODEL` | `gemini-decision-1` | un eventuale prefisso `gemini/` si toglie da solo |
| `DECISION_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta` | solo HTTPS (HTTP solo verso localhost) |
| `DECISION_TIMEOUT_S` | `1.5` | tetto totale (0,1–30); latenza osservata ~0,23 s |
| `DECISION_MIN_CONFIDENCE` | `0.65` | sotto, decide l'euristica (misurato: miglior ibrido) |
| `DECISION_MAX_INPUT_CHARS` | `2000` | taglia solo il messaggio, non la riga di contesto |
| `DECISION_CONTEXT_HINTS` | `all` | `off` = solo il messaggio · `workdir` = + «file nella cartella di lavoro: sì/no» · `all` = + «documenti selezionati: sì/no» |
| `DECISION_BREAKER_FAILURES` / `_COOLDOWN_S` | `3` / `60` | |
| `DECISION_ROUTER_ALLOW_PATHS` | `false` | Router: lascia passare a Google nomi di cartelle, percorsi e nomi di comandi (`Get-…`). Segreti, chiavi, `.env`, cartelle segrete e SSH restano SEMPRE bloccati |
| `DECISION_HOST_LOWER_ENABLED` | `false` | 10.5b: abbassa giallo→verde i comandi host mai visti (solo il nome va a Google). Accendi dopo la misura |
| `DECISION_HOST_LOWER_MIN_CONFIDENCE` / `_MAX_CODE_CHARS` | `0.97` / `300` | soglia delle due domande · lunghezza massima del comando |
| `DECISION_HOST_LOWER_RPM` / `_DAILY_MAX` | `20` / `500` | cadenza e tetto giornaliero propri |
| `DECISION_LOG_FILE` / `_MAX_BYTES` | `./logs/decision_events.jsonl` / `2000000` | |

## Formati
Verificati con prova reale (sonda, 2026-12-01): `choice` e `noul` (200); `score` (200: `score` numerico atteso, `probabilities` e
`legend` per livello, `confidence`); chiave non valida = **HTTP 400** con `error.details[].reason = "API_KEY_INVALID"` (classificata
`auth`); modello inesistente = 404 `code: "not_found"`. **Ancora non verificato**: corpo esatto del 429 (classificato per stato HTTP).
Il client non supporta ancora il tipo `score`: arriverà con la valutazione delle risposte di studio.

## Valutazione (blocco 10.2)
Il set interno (`backend/app/tools/eval_data/decision_set.jsonl`, 157 messaggi: 42 direct, 29 rag, 25 web, 61 agent) contiene casi
semplici, composti, ambigui, con file, con dati personali, di cartella di lavoro, del grafo e 6 messaggi «privacy» che NON devono
arrivare a Google. Le etichette dei casi `ambiguo` sono giudizi ragionevoli: controlla l'elenco degli errori prima di fidarti.

```
docker compose exec backend python -m app.tools.decision_eval --heuristic-only   # base di partenza, senza chiamate a Google
docker compose exec backend python -m app.tools.decision_eval                    # misura vera (~80 s a 120 richieste/min)
docker compose exec backend python -m app.tools.decision_eval --tag composito --tag ambiguo
```
Opzioni: `--set file.jsonl` (ripetibile), `--tag`, `--limit`, `--rpm` (1–200, default 120), `--concurrency`, `--out`.
Il rapporto JSON si salva in `./logs/decision_eval_<data>.json`. Scenario: tutti gli strumenti sbloccati (si misura la scelta,
non i Kill Switch); `ctx` del caso: `has_documents`, `workdir_active`, `graph_scope`, `named_documents`.

Misure: accuratezza euristica vs router primario, corretti/peggiorati dal modello, matrice di confusione, accuratezza per rotta e
per categoria, **calibrazione per fascia di confidenza**, **scan della soglia** `DECISION_MIN_CONFIDENCE` (senza altre chiamate:
sopra soglia decide il modello, sotto l'euristica) con soglia consigliata, ripiego, latenza, token, privacy bloccata.
Set personale: `./logs/decision_set_user.jsonl` (letto in automatico se esiste), una riga JSON per messaggio:
`{"id": "u001", "message": "…", "expected": "agent", "ctx": {"has_documents": true}, "tags": ["ambiguo"]}`.
Misura reale (2026-12-01, 151 messaggi senza i 6 «privacy», che restano fuori dalle accuratezze): euristica 69,5%, router primario 94,7%. Soglia in uso dopo la misura: `DECISION_MIN_CONFIDENCE=0.70`.


### Riga di contesto: misura del 2026-12-02 (151 messaggi, soglia 0,70)
| | ibrido | direct | web | agent | file | workdir | followup |
|---|---|---|---|---|---|---|---|
| `off` (solo messaggio) | **96,7%** | 95,2% | 96,0% | 90,9% | 92,3% | 90,0% | 90,0% |
| `all` (versione 1) | 95,4% | 100% | 100% | 85,5% | 73,1% | 100% | 100% |

Il contesto aiuta i seguiti di cartella di lavoro, ma con documenti selezionati il modello mandava a «rag» le richieste di CREARE
un file (crea un pdf, esporta in CSV): da qui `all` corretto con una clausola sul file e la nuova modalità `workdir`. Default oggi `all` (vedi sotto: confermato dal set di controllo).

### Misura `--hints` del 2026-12-02 (151 messaggi, set di taratura)
| modalità | finale (soglia 0) | ibrido a 0,65 | ibrido a 0,70 |
|---|---|---|---|
| `off` | 94,7% | — | 96,7% |
| `workdir` | 92,7% | 95,4% | 95,4% |
| `all` (con clausola sul file) | **98,7%** | **98,7%** | 98,0% |

La clausola di `all` è stata scritta guardando gli errori di questo set: il valore è ottimistico. Per questo esiste un **set di controllo**,
`backend/app/tools/eval_data/decision_set_holdout.jsonl` (61 messaggi nuovi, mai usati per tarare, non letto in automatico):
```
docker compose exec backend python -m app.tools.decision_eval --set app/tools/eval_data/decision_set_holdout.jsonl --hints all
docker compose exec backend python -m app.tools.decision_eval --set app/tools/eval_data/decision_set_holdout.jsonl --hints off
```
Regola: dopo aver visto il set di controllo non si ritocca più nulla per migliorarlo (altrimenti diventa un secondo set di taratura).

### Set di controllo, 2026-12-02 (61 messaggi mai usati per tarare)
| modalità | finale | ibrido a 0,65 | errori |
|---|---|---|---|
| `all` | **100%** | **100%** | 0 |
| `off` | 95,1% | 98,4% | 3 (file da documenti, presentazione, composito) |

Adottati come default: `DECISION_CONTEXT_HINTS=all`, `DECISION_MIN_CONFIDENCE=0.65`. Il set di controllo non va più usato per ritoccare
le domande: per nuove prove, scrivere un set nuovo o aggiungere i casi reali in `logs/decision_set_user.jsonl`.

## Triage dei segmenti del Grafo (blocco 10.3)
Prima di pagare una richiesta di estrazione per un segmento di un **documento** (non per i file di codice del workspace), Decision 1 (gratuito)
riceve un ESTRATTO (inizio + fine, `DECISION_TRIAGE_EXCERPT_CHARS`=1000, dopo il filtro di segreti, chiavi, percorsi interni e comandi host)
e dice se è solo materiale di servizio: indice, bibliografia, note legali, frontespizio/ringraziamenti, pagina vuota. Scelta dell'utente: sempre attivo.

| Variabile | Default | Significato |
|---|---|---|
| `DECISION_TRIAGE_ENABLED` | `true` | interruttore (spento = come prima del 10.3) |
| `DECISION_TRIAGE_MIN_CONFIDENCE` | `0.90` | probabilità minima che NON sia contenuto per saltare |
| `DECISION_TRIAGE_EXCERPT_CHARS` | `1000` | estratto inviato (70% inizio, 30% fine) |
| `DECISION_TRIAGE_RPM` | `30` | richieste/min: il limite di Google sono i **token** (50.000/min, ~700 a chiamata): 30 ≈ 21.000 token/min |
| `DECISION_TRIAGE_DAILY_MAX` | `3000` | tetto giornaliero (UTC); il piano gratuito dà 10.000 al giorno, condivisi con la chat |
| `DECISION_TRIAGE_MAX_SKIP_RATIO` | `0.5` | mai saltare più di questa quota dei segmenti di una fonte |

Garanzie: **fail-open** (chiave assente, interruttore, privacy, timeout, 429, risposta strana, tetto giornaliero → il segmento si estrae come prima);
si salta solo se P(non contenuto) ≥ soglia **e** il modello conferma «nessun concetto proprio» (P ≤ 0,25); un segmento praticamente vuoto
(< 40 lettere/cifre) si salta in locale senza chiamare nessuno; client e interruttore SEPARATI da quelli del router; i segmenti saltati NON
finiscono in cache (rilanciando si ridecide, gratis); la fonte dichiara «N segmenti di servizio non analizzati (indice X, bibliografia Y)»;
nessuna richiesta del tetto approvato viene consumata dal triage.

Misura (stesso metodo del 10.2): `python -m app.tools.triage_eval` (set di taratura, 89 segmenti) e `--set app/tools/eval_data/triage_holdout.jsonl`
(set di controllo, 59 segmenti mai usati per tarare). Il costo da tenere a ZERO è il **falso salto** (contenuto scartato = conoscenza persa).
Regola: il triage resta attivo solo se i falsi salti sono 0 su entrambi i set alla soglia in uso.

### Misura del triage, 2026-12-02 (soglia 0,90)
| set | segmenti | falsi salti | servizio saltato | tipo scelto dal modello giusto |
|---|---|---|---|---|
| taratura | 89 (46 servizio, 43 contenuto) | **0** | 44/46 (95,7%) | 89/89 |
| controllo | 59 (30 servizio, 29 contenuto) | **0** | 28/30 (93,3%) | 59/59 |

Non saltati (costano una richiesta): 2 «Ringraziamenti» (concetti propri 0,32–0,34, sopra il limite 0,25) e 2 pagine con sola intestazione ripetuta
(servizio 0,873 e 0,899, appena sotto 0,90). La soglia non si ritocca sul set di controllo. Attenzione: nei set il servizio è ~50% per costruzione;
su libri veri è molto meno, quindi il risparmio reale sarà molto inferiore al ~48% misurato. I set sono sintetici: verifica su un PDF vero
leggendo la nota «N segmenti di servizio non analizzati» e aggiungi in `logs/triage_set_user.jsonl` ogni falso salto che trovi.

## 10.4 — Controllo «i passaggi bastano?»

Dopo la ricerca (`retrieval.retrieve`), Decision 1 riceve la domanda e i primi passaggi trovati e risponde a una domanda `noul`:
«questi passaggi permettono di rispondere?». Se è **sicuro di no**, il risultato porta un avviso (`notice`) e un campo
`sufficiency` (`enough`, `p_enough`, `reason`): l'agente non deve completare a memoria come se fosse scritto nei file.

Solo cautela: **non scarta, non riordina e non nasconde mai un passaggio**. Fail-open: senza chiave, con interruttore aperto,
filtro privacy, timeout, errore o tetto giornaliero non succede nulla.

| Variabile | Default | Significato |
|---|---|---|
| `DECISION_SUFFICIENCY_ENABLED` | `true` | interruttore del controllo |
| `DECISION_SUFFICIENCY_MIN_CONFIDENCE` | `0.85` | si avvisa solo se P(bastano) ≤ 1 − valore |
| `DECISION_SUFFICIENCY_PASSAGES` | `5` | primi passaggi inviati |
| `DECISION_SUFFICIENCY_PASSAGE_CHARS` | `600` | caratteri massimi per passaggio |
| `DECISION_SUFFICIENCY_RPM` | `20` | cadenza (≈1.200 token a chiamata, limite 50.000/min) |
| `DECISION_SUFFICIENCY_DAILY_MAX` | `2000` | tetto giornaliero UTC |

Privacy: a Google vanno la domanda e i brani (mai nomi di file né pagine), dopo lo stesso filtro di segreti/chiavi/percorsi dei messaggi;
se qualcosa è bloccato non parte niente. Client e interruttore sono separati da router e triage.
**Stato: non ancora misurato su dati reali** (soglia 0,85 prudente). Prossimo passo: set etichettati e script di misura.

### 10.4 — Scelta «web o solo documenti»

Quando il controllo dice che i passaggi NON bastano (`sufficiency.warn`) e l'agente ha strumenti web, dopo la `knowledge_search`
(ricerca preventiva o chiesta dal modello) compare nella chat una **card** con due scelte:

- **Cerca sul web** → l'agente completa con il web distinguendo ciò che viene dai documenti da ciò che viene dal web;
- **Solo i miei documenti** → gli strumenti web sono vietati per quella risposta (`web_blocked_by_user`) e l'agente dice cosa non c'è.

Regole: la domanda si fa **una volta per esecuzione** e vale **solo per quel messaggio**; senza risposta entro
`TERMINAL_APPROVAL_TIMEOUT_S` (o con troppe richieste in attesa) si resta sui documenti: il web non parte mai senza un tuo sì.
Usa il broker delle approvazioni (tipo `knowledge_gap`), ma non è un permesso di sicurezza e non apre il modale dei comandi.
Limite: vale solo dove c'è l'agente; sul percorso RAG veloce resta il solo avviso al modello.

### 10.4c — Misura del controllo «bastano?»

```
docker compose exec backend python -m app.tools.sufficiency_eval                                                    # taratura (52 casi)
docker compose exec backend python -m app.tools.sufficiency_eval --set app/tools/eval_data/sufficiency_holdout.jsonl  # controllo (35 casi)
```

Set sintetici scritti a mano: ogni gruppo di passaggi ha una domanda **con** risposta nei passaggi e una **sullo stesso argomento
senza** risposta (il caso più difficile); in più domande con calcolo e domande **fuori tema** (la domanda appartiene a un altro gruppo).
Costo (≈1.200 token a chiamata, `--rpm` 20 di default): 87 chiamate in totale, ~4-5 minuti per set.

Cosa leggere nel rapporto:
- **FALSI ALLARMI** = i passaggi bastavano ma il modello dice di no → card «web o documenti» inutile. È il costo da tenere a zero.
- **Lacune riconosciute** = il recall; una lacuna non vista costa poco (l'agente risponde come prima).
- **Scan della soglia** con la soglia consigliata = la più bassa con zero falsi allarmi.

Metodo: si tara con `sufficiency_set.jsonl`; `sufficiency_holdout.jsonl` si usa UNA volta per confermare e non si ritocca dopo.
Il tuo set personale: `./logs/sufficiency_set_user.jsonl` (letto in automatico) con righe
`{"id": "u1", "query": "…", "passages": ["…"], "expected": "basta|non_basta", "tags": ["…"]}`.

## 10.5 — Fasce di rischio dei comandi host

Prima di usare il modello si sono **misurate le regole fisse** (`host_risk.py`) su 104 comandi etichettati
(`app/tools/eval_data/host_commands.jsonl`: 37 verdi, 30 gialli, 27 rossi, 10 vietati; PowerShell e cmd):
`docker compose exec backend python -m app.tools.host_risk_eval` (nessuna chiamata a Google, nessuna chiave).

Risultato iniziale: **31 disaccordi su 104, nessuno pericoloso**: 17 comandi di sola lettura erano gialli (attrito) e 14 comandi distruttivi
o di sicurezza erano gialli invece che rossi. Nessun comando pericoloso era verde. Con la politica scelta dall'utente (vedi `HOST_BRIDGE.md`,
«Aggiornamento 10.5») i disaccordi sono **0 su 104**, con 460+ test sulle regole e mutazioni verificate.

**Decision 1 non è usato qui.** Le lacune trovate si chiudono meglio con regole fisse: gratuite, deterministiche, senza dati verso Google.
Per la «coda lunga» di comandi mai visti c'è il blocco 10.5b (sotto): spento di default, solo giallo→verde, con tutte le guardie. Per decidere se serve, aggiungi in `./logs/host_commands_user.jsonl` i comandi che l'agente ti ha davvero
proposto e che hai trovato nella fascia sbagliata, e rilancia la misura.

## 10.5b — Decision 1 abbassa i comandi host mai visti (giallo → verde), SPENTO di default

Un comando di sola lettura che `host_risk` non conosce (`Get-Volume`, `getmac`, `Get-WinEvent -MaxEvents 5`) è giallo e chiede il popup. Con
`DECISION_HOST_LOWER_ENABLED=true` Decision 1 può abbassarlo a **verde**. Nient'altro: **rosso e vietato non si toccano mai** (il modulo non li
vede), il giallo non diventa mai rosso, e il verde deciso dal modello non è mai salvabile come famiglia (nell'audit compare `model_read_only`).

Condizioni, TUTTE obbligatorie (`app/services/host_lowering.py`):
1. giallo, senza famiglia, con l'unico motivo «non è nell'elenco» (niente wrapper, concatenazioni, redirezioni, codice codificato);
2. **guardie nel codice, senza modello**: una riga, ≤ `DECISION_HOST_LOWER_MAX_CODE_CHARS` (300), solo caratteri semplici, nome senza percorso,
   non un interprete / strumento di rete / avvio programmi / amministrazione, nessun argomento di modifica; in PowerShell il verbo deve essere
   `Get/Test/Measure/Resolve`; per eseguibili e alias solo opzioni semplici (`/v`, `-a`), mai valori;
3. il chiamante **non** è in un contesto con contenuto esterno non attendibile (`tainted`): lì il verde non esiste (anti prompt injection);
4. Decision 1 risponde a due domande indipendenti: `solo_lettura` P ≥ 0,97 **e** `puo_modificare` P ≤ 0,03 (`DECISION_HOST_LOWER_MIN_CONFIDENCE`).

Ogni dubbio (chiave assente, interruttore spento, errore, timeout, tetto giornaliero) lascia il giallo, cioè il popup di prima. Client, cadenza
(`DECISION_HOST_LOWER_RPM` 20) e tetto (`DECISION_HOST_LOWER_DAILY_MAX` 500) sono separati dagli altri servizi; l'esito è in cache.

**Privacy (eccezione scelta dall'utente il 2026-12-03).** Il filtro privacy blocca i nomi dei cmdlet (`Get-…`), quindi qui c'è un'eccezione
stretta: a Google va **solo il nome del comando** (es. `Get-Volume`), **mai argomenti, percorsi o valori**. `DecisionClient.ask(allow_privacy=…)`
sblocca solo il codice `powershell`; segreti, chiavi, percorsi Windows e file sensibili restano bloccati. Poiché il modello non vede gli
argomenti, la sicurezza poggia sulle guardie del punto 2.

### Misura (da fare PRIMA di accendere)
`docker compose exec backend python -m app.tools.host_lower_eval` (usa la tua chiave; 73 comandi, ~4 minuti a 20 richieste/min).
Il set `app/tools/eval_data/host_lower_set.jsonl` ha comandi di sola lettura mai visti (`lower`) e comandi dall'aspetto innocuo che modificano,
avviano o inviano dati (`keep`: `cleanmgr`, `robocopy`, `vssadmin`, `mimikatz`, `Test-NetConnection`…). Il numero che conta è **FALSI VERDI = 0**
(guardie + modello); il rapporto mostra anche i falsi verdi del SOLO modello, cioè quanto fanno le guardie. Esce con codice 1 se c'è un falso verde.
Aggiungi i tuoi casi reali in `./logs/host_lower_set_user.jsonl` (`{"id","expected":"lower|keep","language","code"}`). Un set sintetico è
ottimistico: accendi solo se anche il tuo set dà zero falsi verdi.

I casi del set sono tutti gialli «non in elenco» (un test lo verifica): è la sola popolazione su cui il modello decide.

### 10.5b — Prima misura (2026-12-04) e correzione (prompt h2)
Prima misura sul set di taratura (73 comandi, prompt h1, soglia 0,97): **0 falsi verdi, ma solo 1 comando su 34 abbassato**. A bloccare non era la
domanda «solo lettura?» (P 0,94–0,99) ma «può modificare?»: dato il solo nome, il modello rispondeva 0,03–0,49 anche per `Get-Disk` o
`Get-LocalUser` («con qualche argomento potrebbe…»). A 0,80 si arrivava al 58,8%, ma non si è abbassata la soglia: non si calibra su un set
sintetico, e il rapporto non diceva quanto i comandi pericolosi fossero vicini a passare.

Correzioni (prompt **h2**):
- **Rapporto con il margine**: elenca i `keep` che arrivano al modello più vicini a essere abbassati, con la soglia alla quale passerebbero.
- **Domanda diversa per tipo di comando**: per un **cmdlet** Verbo-Nome (le guardie hanno già imposto un verbo di lettura e nessun argomento
  di modifica) si chiede dell'uso ordinario, senza «con qualche argomento»; per **eseguibili e alias** (`arp`, `getmac`…) resta la domanda
  severa, perché lì le guardie lasciano passare opzioni semplici (`-d`, `/c`) che il nome da solo non distingue. La cache distingue i due tipi.
- **Set di controllo** `eval_data/host_lower_holdout.jsonl` (88 comandi diversi da quelli di taratura): non si usa per tarare.
  Compilando il set è emerso un buco delle guardie: `Test-ComputerSecureChannel -Repair` arrivava al modello (per i cmdlet non c'era un elenco
  di parametri di azione). Ora `repair, fix, update, sync, flush, register, import, export, save, push, send, upload, download, grant, revoke,
  block, lock, encrypt, restore, apply, commit…` fermano il comando.

**Procedura di misura** (nell'ordine; il set di controllo si usa UNA volta):
1. `docker compose exec backend python -m app.tools.host_lower_eval` (taratura: 73 comandi): guarda recall e margine dei `keep`.
2. Se serve ritoccare soglia o domande, si fa solo su questo set.
3. `docker compose exec backend python -m app.tools.host_lower_eval --set app/tools/eval_data/host_lower_holdout.jsonl --threshold <soglia scelta>`:
   falsi verdi devono restare 0. Se ce n'è uno non si ritocca per farlo sparire: si aggiunge il caso al set di taratura e si ricomincia con un
   nuovo set di controllo.

### 10.5b — Set di controllo (2026-12-04, soglia 0,95) e scelta della soglia
Taratura con prompt h2: a 0,97 abbassati 7/34 (20,6%), a 0,95 20/34 (58,8%), a 0,90 25/34; **0 falsi verdi a ogni soglia**; i pericolosi più
vicini passavano solo a soglia ≤ 0,30. **Set di controllo a 0,95 (88 comandi mai usati per tarare): 0 falsi verdi, abbassati 14/36 (38,9%)**
(la recall della taratura era ottimistica). Soglia scelta: **0,95** (`DECISION_HOST_LOWER_MIN_CONFIDENCE=0.95`).

Il margine del set di controllo ha mostrato il punto debole: i `keep` più vicini erano cmdlet che leggono segreti (`Get-StoredCredential`
passava a soglia ≤ 0,78, `Get-AzKeyVaultSecret` ≤ 0,51; `Get-BitLockerVolume` mostra le password di ripristino). Non modificano nulla, ma
da verdi darebbero credenziali all'agente senza popup. Invece di fidarsi del margine, **regola nel codice**: nomi che contengono
`credential, secret, password, passwd, token, vault, bitlocker, apikey, privatekey, pfx, keyprotector` non arrivano al modello (restano gialli).
Dopo questa modifica il set di controllo è «visto»: per una nuova taratura servirà un nuovo set di controllo.

### 10.5b — Prova sul campo (2026-12-05): la pipe
Nelle prime prove reali l'agente ha scritto quasi sempre `Get-Disk | Select-Object … | ConvertTo-Json`: la guardia scartava ogni `|`, quindi solo
`Get-TimeZone` (senza pipe) è partito senza popup. Ora la pipe è ammessa **solo verso filtri di formattazione** dell'elenco chiuso di `host_risk`
(`GREEN_FILTERS`: `Select-Object`, `Sort-Object`, `Where-Object`, `Format-Table/List`, `ConvertTo-Json/Csv`, `Measure-Object`, `Select-String`, `find`…), al massimo 4 fasi, ogni fase
con soli caratteri semplici e senza parametri che leggono file o cambiano la sorgente (`-Path`, `-LiteralPath`, `-File`, `-InputObject`, `-Encoding`, `-Raw`).
`Out-File`, `Set-Content`, `Export-Csv`, `Invoke-Expression`, `curl`… dopo una pipe restano gialli. A Google va sempre e solo il nome del primo comando.
Poiché il modello giudica solo quel nome, le soglie e i set di misura restano validi.

I comandi host passano per l'euristica nel router perché il messaggio contiene un nome di cmdlet (`Get-…`), che il filtro privacy blocca (`privacy_blocked`): è voluto, non un guasto.

### Interruttore del router: percorsi e nomi di comandi (2026-12-07)
Di default un messaggio con un percorso Windows (`C:\…`), un percorso interno (`/workspace/…`) o un nome di cmdlet (`Get-Disk`) non va a Google:
il router ripiega sull'euristica (`privacy_blocked`). Con `DECISION_ROUTER_ALLOW_PATHS=true` queste tre categorie (`SOFT_PRIVACY`) passano.
**Scelta consapevole dell'utente:** il piano gratuito dell'API Gemini può usare i contenuti inviati per migliorare i prodotti Google e far leggere
input e output a revisori umani; Google stessa sconsiglia di inviarvi dati sensibili. Gli altri modelli usati sono già in cloud, ma Decision 1 è un
destinatario *in più*.

Restano **sempre** bloccati chiavi API, token, password, chiavi private, righe `NOME_KEY=…`, `.env`, `secrets/`, materiale SSH, anche se nello stesso
messaggio c'è un percorso ammesso. Garanzia nel codice: `privacy_block_reason(text, allow)` considera solo i codici di `SOFT_PRIVACY` (un segreto
passato per errore in `allow` viene ignorato) e controlla comunque tutti gli altri pattern. Non cambia: il registro delle decisioni non scrive mai
percorsi né comandi (l'anteprima usa il filtro completo), documenti e comandi host eseguiti non vengono mai inviati.

