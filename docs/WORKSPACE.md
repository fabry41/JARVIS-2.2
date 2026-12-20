# Workspace: file del PC nello Studio

## Configurazione una tantum (nessuna modifica successiva a Docker)

Nel `.env` accanto a `docker-compose.yml`:

```
WORKSPACE_HOST_DIR=C:/Users/te/Progetti
WORKSPACE_PATH_MAP=/workspace=C:\Users\te\Progetti
```

Poi `docker compose up -d`. La cartella è montata **in sola lettura** come `/workspace`: JARVIS non può modificarla da qui.
Altre radici: aggiungi un secondo mount in compose e una voce alla mappa, separata da `;`
(`/workspace=C:\Users\te\Progetti;/mnt/d=D:\`).

Poi, dall'interfaccia: **Progetti → Cartelle autorizzate** (anche scrivendo il percorso Windows) e **Studio → Indicizza file**.
Con `WORKSPACE_PATH_MAP` l'interfaccia mostra e accetta percorsi Windows; internamente restano quelli del container.

## Come funziona

- **L0 Base**: il testo di ogni file ammesso è diviso in pezzi e indicizzato con embedding locali (gratis, nulla va al cloud).
- Ogni file indicizzato è un documento marcato «workspace»: **non compare in Documenti**, compare nello Studio, e **non entra nelle
  ricerche/chat sui documenti caricati**. Mappa, Digest e Grafo (L1/L2) usano gli stessi endpoint dei documenti, con il consenso unico.
- Se modifichi un file, il badge L0 diventa «modificato»; «Aggiorna» sostituisce i pezzi. Il testo identico non si rifà.
- Eliminare un file dallo Studio toglie indice, Mappa, Digest e Grafo; **il file sul PC non viene mai toccato**.
