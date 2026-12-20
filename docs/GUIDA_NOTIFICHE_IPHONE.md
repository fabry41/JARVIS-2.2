# Notifiche JARVIS su iPhone (Blocco 11.3)

Le notifiche push su iPhone funzionano **solo** se: (1) JARVIS è aperto da un indirizzo **HTTPS**, (2) l'app è **installata nella Home** (non da una scheda di Safari), (3) iOS è 16.4 o superiore.

## 1. Tailscale HTTPS (una volta, sul PC Windows)
1. Console di amministrazione Tailscale → **DNS**: attiva *MagicDNS* e **HTTPS Certificates**.
2. In PowerShell sul PC (con JARVIS già avviato):
   ```
   tailscale serve --bg --https=443  http://127.0.0.1:3003
   tailscale serve --bg --https=8443 http://127.0.0.1:8000
   tailscale serve status
   ```
   Le porte 3003 (frontend) e 8000 (backend) sono quelle di questa installazione: controllale con `docker ps` (colonna PORTS) o in `.env`
   (`FRONTEND_PORT`, `BACKEND_PORT`; di base sarebbero 3000 e 8000). Frontend su 443, backend su 8443 (le porte HTTPS ammesse da Tailscale sono 443, 8443 e 10000). La sintassi di `tailscale serve`
   cambia un po' tra versioni: se un comando viene rifiutato, guarda `tailscale serve --help` e controlla con `tailscale serve status`.
3. L'indirizzo sarà del tipo `https://<nome-pc>.<tuo-tailnet>.ts.net`. Il frontend riconosce da solo la pagina HTTPS e chiama il backend
   su `https://<stesso-nome>:8443`. Se usi un'altra porta imposta `NEXT_PUBLIC_API_HTTPS_PORT` e ricostruisci il frontend.

## 2. Sul telefono
1. Con Tailscale attivo, apri in **Safari** l'indirizzo https:// sopra ed entra in JARVIS.
2. Condividi → **Aggiungi alla schermata Home**. Da ora apri JARVIS dall'icona.
3. Impostazioni → **Notifiche** → **Attiva notifiche** (tocco tuo: iOS chiede il permesso solo così) → **Invia prova**.

## 3. Come funziona
- Mentre la chat è aperta non arrivano avvisi (vedi già tutto). Se l'app è in background o chiusa:
  - **Finito** (o errore): un avviso con il titolo della chat; toccandolo si apre quella chat.
  - **Serve un permesso**: l'agente si ferma e aspetta fino a 1 ora (`AGENT_AWAY_APPROVAL_TIMEOUT_S`), poi ti avvisa; approvi dalla chat.
- Gli avvisi non contengono mai l'output dei comandi né percorsi.

## Impostazioni (opzionali, nel `.env` del backend)
`PUSH_ENABLED=true` · `AGENT_BACKGROUND_ENABLED=true` · `AGENT_AWAY_APPROVAL_TIMEOUT_S=3600` · `VAPID_SUBJECT=mailto:tua@email`
La chiave VAPID si crea da sola in `backend/data/vapid_private.pem`: **non cancellarla** (altrimenti le notifiche vanno riattivate su ogni telefono) e non condividerla.
