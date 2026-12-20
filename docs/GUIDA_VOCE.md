# Voce in chat (Blocco 12.1)

La voce è spenta finché non la attivi. Nel file `.env` (cartella di Jarvis) aggiungi:

```
AUDIO_ENABLED=true
AUDIO_STT_MODEL=<modello di trascrizione disponibile nel tuo OmniRoute>
AUDIO_TTS_MODEL=<modello di sintesi vocale disponibile nel tuo OmniRoute>
AUDIO_TTS_VOICE=alloy
```

Poi `docker compose up -d --build backend frontend`. I nomi dei modelli si vedono nella dashboard di OmniRoute (sezione modelli/provider audio).
Se un modello manca, l'interfaccia non mostra il pulsante corrispondente (`/audio/status` dice «non configurato»).

## Cosa compare
- **Microfono** accanto alla casella: premi, parla, premi di nuovo. Il testo si aggiunge nella casella; l'invio resta tuo.
- **Altoparlante** accanto al microfono: lettura automatica di ogni risposta nuova (spenta di default, si ricorda).
- **Ascolta** sotto ogni risposta: la legge ad alta voce; ripremuto, si ferma. Si leggono solo le parole: codice, link, tabelle e citazioni [1] sono saltati.

## Da sapere
- Se il provider è in cloud, la prima volta Jarvis chiede il consenso (la voce o il testo escono dal PC); la scelta si ricorda.
- Il microfono funziona solo su pagine sicure: `https://pc-tuo.tuo-tailnet.ts.net` (Tailscale) o `localhost`. Su `http://IP-del-PC:3003` il browser lo blocca.
- iPhone: Safari non permette di avviare l'audio senza un tuo tocco, quindi la lettura automatica può non partire; il pulsante «Ascolta» funziona sempre.
- Limite del testo da leggere: `AUDIO_TTS_MAX_CHARS` (4000); oltre, si legge fino all'ultima frase intera.
- Nulla viene conservato: né l'audio né il testo letto.
