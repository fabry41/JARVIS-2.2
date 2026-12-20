# Host-Bridge (Fase 8) — terminale nativo di Windows via SSH

Stato: **Blocco 8.1 (collegamento e diagnostica)**. L'esecuzione dei comandi e il tool `host_terminal_run` arrivano nei blocchi 8.2–8.3.

## Come funziona

```
container backend ──SSH (Ed25519, known_hosts stretto)──▶ host.docker.internal:22 ──▶ OpenSSH Server di Windows
```

- Il Kill Switch **Terminale Host** (`host_terminal`) è il quinto interruttore e parte **bloccato**. Se il file di stato non lo nomina, resta bloccato.
- `GET /tools/host/status` non fa login: controlla file, DNS e porta. `POST /tools/host/check` fa il login senza eseguire comandi, ed è fermato dal Kill Switch.
- Ogni prova di connessione lascia una riga in `tool_audit.log` **prima** di tentarla; se l'audit non è scrivibile non ci si connette.

## Installazione (una volta)

1. Sull'host Windows, PowerShell **come Amministratore**, nella cartella del progetto:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup-host-bridge.ps1
   ```
2. Copia nel `.env` le righe che lo script stampa (`HOST_BRIDGE_USER`, `HOST_BRIDGE_KEY_PASSPHRASE`).
3. Aggiungi `secrets/` al `.gitignore`.
4. `docker compose up -d --build backend` (serve il rebuild: nuova dipendenza `asyncssh`).
5. Swagger → `GET /tools/host/status` deve dare `"ready": true`.
6. Per provare il login: sblocca il Kill Switch e `POST /tools/host/check`.

Annullare: `scripts\windows\remove-host-bridge.ps1` (opzioni `-StopService`, `-DeleteKeys`).

## Esecuzione dei comandi (Blocco 8.2)

Il livello di esecuzione (`HostBridge.run`) è interno: dal Blocco 8.3 lo userà il tool `host_terminal_run`. Garanzie:

- **Una connessione per comando**, chiusa al termine; nessuna shell persistente.
- **PowerShell** parte con `-EncodedCommand` (base64 UTF-16LE): il codice non compare mai in chiaro sulla riga di comando di Windows e nessun carattere speciale può uscire dal quoting. **CMD** accetta solo una riga (`cmd.exe /d /s /c`).
- Output in UTF-8, limite `HOST_TERMINAL_MAX_OUTPUT_BYTES` (64 KiB) con avviso di troncamento; oltre 8× il limite il comando è considerato fuori controllo e viene interrotto.
- Timeout `HOST_TERMINAL_TIMEOUT_S` (30 s), massimo `HOST_TERMINAL_MAX_TIMEOUT_S` (120 s). Massimo 2 comandi in parallelo (altrimenti `busy`).
- Codice troppo lungo: `HOST_TERMINAL_MAX_CODE_CHARS` (10000, max 20000). Fino a ~2000 caratteri PowerShell viaggia sulla riga di comando (`-EncodedCommand`); oltre, sulla riga resta un piccolo programma fisso che legge lo script da stdin (UTF-8). cmd resta su una riga (max ~7900 caratteri). L'Autotest ha un controllo `powershell_comando_lungo` per il percorso stdin. I passi dell'agente (`AGENT_MAX_STEPS`) sono 16.
- Attivare il Kill Switch **«host_terminal»** interrompe subito i comandi in corso (annotato nell'audit).

### Arresto dei processi (timeout, Kill Switch, troppo output)

Su Windows chiudere la connessione SSH **non** ferma i processi figli (verificato nel collaudo: un `ping` interrotto dopo 5 s è rimasto vivo fino a finire da solo). Per questo ogni esecuzione porta un identificativo in chiaro (`set JARVIS_RUN=<id>&` davanti al comando) e, in caso di timeout, Kill Switch, annullamento, caduta della connessione o output eccessivo, il backend apre una SECONDA connessione ed esegue `taskkill /F /T` sull'albero di processi marcato con quell'id, **prima** di chiudere la prima. Se l'arresto non può essere confermato, l'esito porta `orphan_risk: true` (anche nell'audit): in quel caso controlla con `Get-Process`.

### Autotest sull'host reale

`POST /tools/host/selftest` (Kill Switch sbloccato, audit registrato prima) esegue comandi fissi e innocui: accenti/€ in PowerShell, stderr con codice 7, errore di cmdlet con codice 1, `cmd` con codice 5, e una prova di timeout: un `ping` lungo interrotto dopo 3 s, poi si verifica che non ne resti nessuno. Risposta `ok: true` solo se tutti corrispondono: è la prova che accenti, codici di uscita e stderr funzionano sul tuo Windows vero.

## Il tool `host_terminal_run` e le fasce di rischio (Blocco 8.3)

Spento di default (Kill Switch «host_terminal»). Il rischio lo valuta `services/host_risk.py` **prima** di tutto, sul testo del comando:

| Fascia | Cosa succede | Esempi |
|---|---|---|
| **Verde** | parte subito, nessun popup | `Get-ChildItem`, `Get-Content`, `Get-Process`, `ipconfig`, `ping`, `netstat`, `git status/log/diff/branch`, `docker ps/stats --no-stream/logs`, `wsl --status`, `wsl -l -v`, anche con filtri innocui (`\| Sort-Object`, `\| Select-String`) |
| **Gialla** | popup con «Approva questa volta»; per le famiglie riconosciute anche «Approva questo tipo di comando per tutta la chat» | `docker compose restart`, `git add/commit`, `mkdir`, `Copy-Item`, `npm run build`, un singolo script `.py`/`.ps1` (il permesso vale per QUELLO script) |
| **Rossa** | conferma singola ogni volta, mai salvabile | `Remove-Item -Recurse`, `del /s`, `taskkill`, `Stop-Process`, `Stop-Service`, `Stop-Computer`, `Restart-Computer`, `wsl --shutdown`, `iex`, `-EncodedCommand` |
| **Vietata** | non parte, non si può approvare | formattare dischi, cancellare `C:\Windows`/Program Files/radice del disco, spegnere il firewall, chiavi di avvio del registro, `secrets/host_bridge`, `.env`, chiavi private, configurazione SSH |

Guardia anti-trucco del verde: un solo comando, niente `>`, `>>`, `;`, `&&`, `||`, `&`, sottoshell `$()`, parentesi, blocchi `{}`, backtick, variabili (solo `$env:`), `+`, nome del comando con percorso (`C:\x\ipconfig.exe`). Fanno eccezione i blocchi puramente aritmetici: proprietà calcolate (`@{Name='RAM (MB)';Expression={[math]::Round($_.WorkingSet / 1MB, 2)}}`) e `Where-Object`/`Sort-Object { ... }` con sole proprietà di `$_`, numeri, `+ - * /`, `[math]::Round/Floor/Ceiling/Abs` e un confronto con numero o stringa: restano verdi. Qualsiasi altra cosa dentro `{}` no. Una pipe verso `Remove-Item`/`Stop-Process` non è verde. Cose NON nell'elenco (anche un semplice `Remove-Item file`) sono gialle senza opzione «per la chat».

Dettagli:
- Con contenuto web non attendibile nel contesto serve la conferma ogni volta, anche per il verde, e i permessi per chat non valgono.
- I permessi per chat sono in memoria, si perdono al riavvio e si azzerano attivando il Kill Switch. `GET /tools/host/grants` li elenca, `DELETE /tools/host/grants?chat_id=&kind=` li revoca (audit `policy.host_grants_revoke`).
- Approvazione: `POST /tools/approvals/{id}` accetta `scope: "once" | "chat"`; `chat` solo se la richiesta lo offre (`details.remember_kind`), altrimenti 400.
- Se il Kill Switch viene attivato mentre una richiesta aspetta l'approvazione, non si esegue nulla.
- Audit: `pending_approval` → `started` (scritto PRIMA di collegarsi) → esito, con hash e lunghezza del comando.
- **È un'euristica, non il confine di sicurezza**: codice offuscato può nascondere le intenzioni. Per questo il verde è una lista chiusa e tutto il resto passa dalla tua conferma; i confini reali sono Kill Switch, approvazione e permessi dell'utente Windows.

## Perché è fatto così

| Scelta | Motivo |
|---|---|
| `asyncssh` e non il comando `ssh` | `ssh` rifiuta chiavi con permessi «troppo aperti», e le cartelle Windows montate in Docker le mostrano con 0777 |
| Chiave con **passphrase** nel `.env` | Il sandbox del terminale non filtra la lettura dei file: se la chiave fosse leggibile e senza passphrase, uno script approvato distrattamente potrebbe leggerla. La passphrase sta nell'ambiente del backend, che il sandbox non vede |
| `known_hosts` obbligatorio | Nessuna fiducia al primo contatto: un impostore sulla rete non riceve nemmeno la chiave |
| Solo Ed25519, niente password/agent/config | Superficie minima |
| `authorized_keys` con `no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty` | La chiave serve solo a eseguire comandi |
| Chiave scritta anche in `administrators_authorized_keys` | Gli amministratori Windows non leggono `~\.ssh\authorized_keys` |
| Firewall: solo reti private/locali, regola predefinita di OpenSSH disattivata | Quella predefinita accettava da qualunque indirizzo |

## Limiti da conoscere

- Il terminale host **non ha sandbox**: esegue con i permessi dell'utente Windows scelto. Le difese sono il Kill Switch, la conferma esplicita e (dal Blocco 8.3) la valutazione del rischio dei comandi.
- Una sessione SSH su Windows è **non interattiva**: le app con finestra lanciate da lì possono non comparire sul desktop. Da verificare al collaudo; se serve, un blocco dedicato userà un'attività pianificata interattiva.
- Se reinstalli OpenSSH su Windows cambia l'impronta dell'host: rilancia lo script per rigenerare `known_hosts`.

## Problemi frequenti (`/tools/host/status` → `problems`)

| Codice | Cosa fare |
|---|---|
| `not_configured` | `HOST_BRIDGE_USER` mancante nel `.env` |
| `key_missing` / `known_hosts_missing` | Esegui lo script di setup; controlla il volume `secrets` nel compose |
| `key_needs_passphrase` / `key_wrong_passphrase` | `HOST_BRIDGE_KEY_PASSPHRASE` nel `.env` |
| `dns_failed` | Il compose deve avere `extra_hosts` (già incluso) |
| `tcp_unreachable` | Servizio «OpenSSH SSH Server» fermo, o firewall |
| `auth_failed` (dal check) | Chiave non in `administrators_authorized_keys`, oppure `HOST_BRIDGE_USER` errato |
| `host_key_mismatch` (dal check) | `known_hosts` non corrisponde all'host: rilancia lo script |

## Interfaccia (Blocco 8.5)

- **Kill Switch «Terminale Host»**: quinto interruttore (primo della lista), bloccato di default; lo sblocco mostra un avviso esplicito. «Blocca tutto» lo include. Bloccandolo si fermano le esecuzioni in corso e si revocano i permessi per chat.
- **Modale di approvazione**: per i comandi host mostra il badge «PC Windows», un banner di rischio, gli avvisi e il codice. Giallo con tipo riconosciuto: «Approva questa volta» e «Approva questo tipo di comando per tutta la chat». Rosso: solo «Conferma ed esegui» (mai salvabile).
- **Accordion delle azioni**: bordo e badge «Windows», chip del rischio (Lettura/Modifica/Distruttivo), modalità di approvazione e avvisi (processo non confermato fermato, output eccessivo, timeout, interruzione).
- **Pannello «Terminale Host (Windows)»** in Progetti: stato, chiave, known_hosts, DNS/TCP, «Verifica connessione», «Autotest» (5 controlli) ed elenco dei permessi per chat con «Revoca».
- Logica pura in `frontend/src/lib/hostTerminal.ts` (test in `hostTerminal.test.ts`).

## Collaudo finale (Blocco 8.6)

Suite automatiche all'8.6: backend 3487 test superati (5 saltati), frontend 179 (vitest).

Verificato a mano sul PC reale (Windows + OpenSSH, backend in Docker):

| Scenario | Esito atteso | Verificato |
|---|---|---|
| Autotest (5 controlli, incluso arresto dei processi al timeout) | tutti ok | sì |
| Lettura (RAM, `docker ps`) | nessun popup, chip «Lettura», «Automatico» | sì |
| `mkdir` | modale giallo con «questa volta» / «per tutta la chat» | sì |
| `mkdir` ripetuto dopo «per tutta la chat» | nessun popup | sì |
| Revoca del permesso dal pannello | il modale ritorna | sì |
| `... \| Select-Object` / `\| Out-Null` dopo `New-Item` | resta ricordabile | sì |
| `taskkill /F` | modale rosso, «Conferma ed esegui», non ricordabile | sì |
| Lettura di `.env` / `secrets/host_bridge` | rifiutata, nessun popup | sì |
| Timeout (`ping -n 45`, timeout 5 s) | processo terminato, nessun orfano | sì |
| Kill Switch «Terminale Host» bloccato | l'agente indica il Kill Switch, nulla viene eseguito | sì |
| Griglia Kill Switch e accordion Windows/sandbox | leggibili, distinti | sì |

### Backlog

- **Applicazioni grafiche** (Notepad, browser, ecc.): richiedono un'attività pianificata interattiva nella sessione dell'utente; non fattibile da una sessione SSH non interattiva. Prossimo blocco.
- **Rosso ad alto rischio**: la conferma singola copre `Remove-Item -Recurse`, `taskkill /F`, `Stop-Service`, arresto/riavvio; valutare una seconda conferma digitata per i percorsi fuori dalle cartelle di lavoro.
- **Permessi per chat in memoria**: si perdono al riavvio del backend (voluto); valutare la scadenza a tempo.
- **Classificatore statico**: euristica, non un confine di sicurezza (il confine sono l'utente SSH dedicato e l'approvazione); estendere le famiglie gialle ricordabili in base all'uso reale.
- **`secrets/` nel `.gitignore`**: da aggiungere nel repository.
- **Ambiente Windows di test**: l'host è un solo PC; nessun collaudo su Windows con shell predefinita diversa da cmd.

## Aggiornamento 10.5 — fasce riviste dopo la misura su 104 comandi

Politica scelta dall'utente (2026-12-03) dopo aver confrontato le regole con comandi etichettati (`python -m app.tools.host_risk_eval`).

**Passano a VERDE** (sola lettura, senza popup): `Get-Date`, `Get-Command`/`gcm`, `Get-FileHash`, `Get-ComputerInfo`,
`Get-NetTCPConnection`, `tasklist` (solo `/v /svc /nh /fo`: mai `/s /u /p` verso altri computer), `ver`; le **versioni** di
`python --version`/`-V` (mai `-v`: apre la modalità verbosa), `py`, `node -v`, `npm -v`, `git --version`, `docker --version`/`-v`, `pip --version`;
`pip list`/`freeze`, `docker images`, `docker compose ps` e `docker compose logs` senza `-f`. Ogni altro argomento di
python/node/npm/pip resta giallo (`npm install`, `pip install`, `python script.py`...). Dentro un wrapper o dopo una pipe non sono mai verdi.

**Passano a ROSSO** (conferma singola con avviso forte, mai salvabile per la chat):
- *git distruttivo* (`git_destructive`): `reset --hard`, `clean -f`, `push --force`/`-f`/`--force-with-lease`;
- *docker distruttivo* (`docker_destructive`): qualunque `prune`, `rm`/`rmi` con `-f`, `volume rm`, **`compose down -v`/`--volumes`** (cancella i dati di Qdrant);
- *sicurezza Windows* (`security_change`): `Set-ExecutionPolicy`, `reg add/delete/import` su HKLM, `net user/localgroup … /add|/delete`, `New-LocalUser`,
  `schtasks /create|/change|/delete|/run`, `sc create|delete|config`, `New-/Set-/Remove-Service`, `netsh … add|set|delete`;
- *download di eseguibili* (`download_executable`): `Invoke-WebRequest`/`curl`/`wget`/`certutil`… verso `.exe .ps1 .bat .cmd .msi .dll .vbs .js .scr .hta .jar`.

Restano gialli: `git push` normale, `git clean -n`, `docker compose down`, `docker rm` senza `-f`, `curl`/`Invoke-WebRequest` verso pagine e dati, `reg` su HKCU, `net user` senza `/add`.

## Aggiornamento 10.5b — comandi mai visti: Decision 1 può abbassare giallo → verde (spento di default)

Con `DECISION_HOST_LOWER_ENABLED=true` un comando giallo «non in elenco» e di sola lettura può partire senza popup, ma solo se passa le guardie
nel codice, non è in un contesto con contenuto esterno (`tainted`) e Decision 1 conferma due volte (sola lettura ≥ 0,97, può modificare ≤ 0,03).
Rosso e vietato non cambiano mai; il giallo non diventa mai rosso. Nell'audit il verde ha il motivo `model_read_only`. A Google va solo il nome
del comando, mai argomenti o percorsi. Dettagli e misura: `DECISION.md`, «10.5b». Non accenderlo prima di aver visto zero falsi verdi con
`python -m app.tools.host_lower_eval`.

