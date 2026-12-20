# Strumenti salvati dall'agente (Blocco 11.4)

L'agente può ricordare ciò che ha funzionato, in tre forme:

| Tipo | Cos'è | Condizione per salvarlo |
|---|---|---|
| **Script sandbox** | script bash/python per il sandbox Linux | eseguito con successo (exit_code 0) in QUESTA chat, codice identico |
| **Comando Windows** | comando PowerShell/cmd per il tuo PC | eseguito con successo in questa chat, codice identico; mai se vietato o distruttivo |
| **Ricetta** | testo di prompt/flusso da seguire | nessuna (non è codice) |

## Come funziona
1. L'agente propone di salvare (`saved_tool_save`) → ti compare il solito riquadro di approvazione con il contenuto: **solo se approvi viene salvato**.
2. Prima di scrivere da zero un comando ricorrente controlla gli strumenti salvati (`saved_tool_list`) e li riusa (`saved_tool_run`).
3. **Riuso = stesse regole di un comando nuovo**: classificazione del rischio, conferme, kill switch (Terminale / Terminale Host), audit, e conferma
   obbligatoria nei contesti con contenuto web non attendibile. Salvare non crea corsie preferenziali.
4. Non si salvano chiavi, token o password (il salvataggio viene rifiutato). Il contenuto ha un'impronta (SHA-256): se qualcuno lo modifica
   nel database, lo strumento non parte più.

## Gestione
Impostazioni → **Strumenti salvati**: leggi il contenuto, attiva/disattiva, elimina, «Disattiva tutti».
Interruttore generale nel `.env`: `SAVED_TOOLS_ENABLED=false`. Con tutti i kill switch attivi, anche gli strumenti salvati sono spenti.
Limiti: 100 strumenti per utente, 8000 caratteri ciascuno.
