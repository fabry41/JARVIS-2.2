# Automazioni (Blocco 12.2)

Impostazioni → **Automazioni**. JARVIS esegue un compito da solo:
- **a orario**: ogni giorno a una certa ora (con i giorni della settimana a scelta) oppure ogni N minuti (minimo 5). Gli orari sono nel fuso `AUTOMATION_TIMEZONE` (Europe/Rome), ora legale compresa;
- **quando carichi un documento**: parte dopo ogni caricamento nuovo andato a buon fine, con il nome del documento (non si attiva con la reindicizzazione).

Che cosa può fare: un **compito scritto da te** (come un messaggio in chat) oppure **uno strumento salvato** (es. «stato Docker»), con avviso solo se qualcosa non va.

## Come funziona
- Ogni esecuzione è una **chat nuova** «⚙ nome · data»: la trovi nell'elenco chat e dal link «apri la chat».
- Ha gli **stessi permessi di una chat**: stessi controlli, approvazioni, kill switch e registro. Se serve un permesso, aspetta (fino a `AGENT_AWAY_APPROVAL_TIMEOUT_S`, un'ora), ti manda una notifica «JARVIS ha bisogno del tuo permesso» e, se nessuno risponde, nega.
- **Avvisi** per automazione: solo se c'è un problema (predefinito), sempre, mai. «Problema» = esecuzione non completata, azione fallita o comando con exit_code diverso da 0.
- Una alla volta; tempo massimo `AUTOMATION_RUN_TIMEOUT_S` (15 minuti), poi si ferma.
- Se il backend era spento all'ora prevista: si recupera **una** esecuzione se il ritardo è sotto `AUTOMATION_CATCHUP_H` (6 ore), altrimenti si salta («saltata») e si prosegue con la prossima.
- A evento: al massimo una esecuzione ogni `AUTOMATION_EVENT_COOLDOWN_S` (60 s) per automazione: se carichi 10 documenti insieme parte per il primo.
- «Ferma tutte» le spegne in un colpo; `AUTOMATIONS_ENABLED=false` nel `.env` blocca tutto lato server.

## Da sapere
- Un'automazione che usa comandi sul PC è come un'esecuzione in chat con nessuno davanti: ogni comando che richiede approvazione resta fermo finché non approvi dal telefono.
- Massimo 30 automazioni per utente (`AUTOMATION_MAX_PER_USER`).
- Gli strumenti salvati usati da un'automazione passano dagli stessi controlli di un comando nuovo; le ricette (solo testo) non si eseguono da sole.
