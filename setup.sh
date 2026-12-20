#!/usr/bin/env bash
# ==============================================================================
# JARVIS 2.2 — Setup interattivo (Linux / WSL2 Ubuntu)
#
# Cosa fa:
#   1. Verifica i requisiti (docker, docker compose, python3, openssl).
#   2. Verifica che le porte necessarie siano libere.
#   3. Crea il file .env da .env.example (se non esiste già).
#   4. Genera un JWT_SECRET_KEY sicuro casuale.
#   5. Chiede username/password admin e ne genera l'hash bcrypt.
#   6. Crea le directory dati/log persistenti.
#   7. Builda e avvia i container Docker (backend, Qdrant, SearxNG).
#   8. Attende e verifica l'endpoint /health.
# ==============================================================================
set -euo pipefail

# ------------------------------ Colori output --------------------------------
COLOR_RESET="\033[0m"
COLOR_GREEN="\033[0;32m"
COLOR_YELLOW="\033[0;33m"
COLOR_RED="\033[0;31m"
COLOR_BLUE="\033[0;34m"

log_info()    { echo -e "${COLOR_BLUE}[INFO]${COLOR_RESET}  $1"; }
log_ok()      { echo -e "${COLOR_GREEN}[ OK ]${COLOR_RESET}  $1"; }
log_warn()    { echo -e "${COLOR_YELLOW}[WARN]${COLOR_RESET}  $1"; }
log_error()   { echo -e "${COLOR_RED}[FAIL]${COLOR_RESET}  $1"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo ""
echo "=================================================================="
echo "   JARVIS 2.2 — Setup Ambiente (Fase 1: Base Stabile)"
echo "=================================================================="
echo ""

# ------------------------------------------------------------------------
# 0. Normalizzazione terminazioni di riga (CRLF -> LF)
#
# Se i file del progetto sono stati creati/incollati con un editor Windows
# (Notepad, VS Code in modalità "CRLF", ecc.) possono contenere un carattere
# di ritorno a capo (\r) invisibile a fine riga. Questo carattere, se finisce
# dentro un valore letto da .env (es. BACKEND_PORT), rompe silenziosamente
# sia l'output a schermo sia le chiamate curl/Docker verso quella porta.
# Questo passaggio ripulisce automaticamente tutti i file testuali del
# progetto PRIMA di usarli. setup.sh e setup.bat non vengono toccati:
# il primo perché non deve auto-modificarsi mentre è in esecuzione, il
# secondo perché i file .bat richiedono CRLF su Windows.
# ------------------------------------------------------------------------
strip_crlf_from_file() {
    local file="$1"
    if [ -f "$file" ] && LC_ALL=C grep -q $'\r' "$file" 2>/dev/null; then
        sed -i 's/\r$//' "$file"
        return 0
    fi
    return 1
}

normalize_project_line_endings() {
    log_info "Verifica/normalizzazione terminazioni di riga (CRLF -> LF)..."
    local fixed=0
    local file

    while IFS= read -r -d '' file; do
        if strip_crlf_from_file "$file"; then
            fixed=$((fixed + 1))
            log_ok "Corretto: $file"
        fi
    done < <(find . -type f \
        \( -name ".env" -o -name ".env.example" -o -name "*.yml" -o -name "*.yaml" \
           -o -name "*.py" -o -name "*.txt" -o -name "*.ini" -o -name "Dockerfile" \
           -o -name ".gitignore" \) \
        -not -path "./.venv/*" \
        -not -path "*/__pycache__/*" \
        -not -path "*/.git/*" \
        -not -path "*/node_modules/*" \
        -print0 2>/dev/null)

    if [ "$fixed" -gt 0 ]; then
        log_ok "Normalizzati $fixed file con terminazioni CRLF residue."
        log_warn "setup.sh non viene auto-modificato: se dovesse dare errori strani,"
        log_warn "salvalo in formato Unix (LF) dal tuo editor (in VS Code: clic sull'indicatore"
        log_warn "'CRLF' in basso a destra -> scegli 'LF' -> salva) e rilancialo."
    else
        log_ok "Nessuna terminazione CRLF residua trovata."
    fi
}

normalize_project_line_endings
echo ""

# Lettura robusta di una variabile da .env: scarta comunque eventuali \r
# residui e spazi finali, come difesa aggiuntiva oltre alla normalizzazione.
get_env_value() {
    local key="$1"
    grep "^${key}=" .env 2>/dev/null | tail -n1 | cut -d '=' -f2- | tr -d '\r' | sed 's/[[:space:]]*$//'
}

# ------------------------------------------------------------------------
# 1. Verifica requisiti di sistema
# ------------------------------------------------------------------------
log_info "Verifica dei requisiti di sistema..."

REQUIREMENTS_OK=true

check_command() {
    local cmd="$1"
    local hint="$2"
    if ! command -v "$cmd" >/dev/null 2>&1; then
        log_error "Comando '$cmd' non trovato. $hint"
        REQUIREMENTS_OK=false
    else
        log_ok "$cmd trovato ($(command -v "$cmd"))"
    fi
}

check_command "docker" "Installa Docker Desktop con integrazione WSL2 (https://docs.docker.com/desktop/wsl/)."
check_command "python3" "Installa Python 3 con: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
check_command "openssl" "Installa openssl con: sudo apt update && sudo apt install -y openssl"
check_command "curl" "Installa curl con: sudo apt update && sudo apt install -y curl"

if ! docker compose version >/dev/null 2>&1; then
    log_error "Il plugin 'docker compose' (v2) non è disponibile. Aggiorna Docker Desktop."
    REQUIREMENTS_OK=false
else
    log_ok "docker compose plugin trovato ($(docker compose version --short 2>/dev/null || echo 'versione sconosciuta'))"
fi

if [ "$REQUIREMENTS_OK" = false ]; then
    log_error "Requisiti mancanti. Risolvi i problemi sopra elencati e rilancia setup.sh."
    exit 1
fi

if ! docker info >/dev/null 2>&1; then
    log_error "Docker non risponde. Assicurati che Docker Desktop sia avviato e che l'integrazione WSL2 sia attiva."
    exit 1
fi
log_ok "Docker daemon raggiungibile."

echo ""

# ------------------------------------------------------------------------
# 2. Verifica porte libere
# ------------------------------------------------------------------------
log_info "Verifica disponibilità porte..."

port_is_free() {
    local port="$1"
    ! (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null
}

check_port() {
    local port="$1"
    local service="$2"
    if port_is_free "$port"; then
        log_ok "Porta $port libera ($service)."
    else
        log_warn "Porta $port già in uso: verifica che non sia occupata da un altro servizio ($service)."
    fi
}

check_port 8000 "Backend FastAPI"
check_port 6333 "Qdrant HTTP"
check_port 6334 "Qdrant gRPC"
check_port 8080 "SearxNG"

echo ""

# ------------------------------------------------------------------------
# 3. Creazione file .env
# ------------------------------------------------------------------------
if [ -f ".env" ]; then
    log_warn "Il file .env esiste già: non verrà sovrascritto."
    log_warn "Elimina .env manualmente se vuoi rigenerarlo da zero."
else
    log_info "Creazione .env da .env.example..."
    cp .env.example .env
    log_ok ".env creato."
fi

# Helper per aggiornare una singola chiave nel file .env in modo sicuro
set_env_var() {
    local key="$1"
    local value="$2"
    local escaped_value
    escaped_value=$(printf '%s\n' "$value" | sed -e 's/[\/&]/\\&/g')
    if grep -q "^${key}=" .env; then
        sed -i "s/^${key}=.*/${key}=${escaped_value}/" .env
    else
        echo "${key}=${value}" >> .env
    fi
}

echo ""

# ------------------------------------------------------------------------
# 4. Generazione JWT_SECRET_KEY
# ------------------------------------------------------------------------
CURRENT_JWT=$(get_env_value "JWT_SECRET_KEY")
if [ -z "$CURRENT_JWT" ] || [ "$CURRENT_JWT" = "changeme_generato_da_setup" ]; then
    log_info "Generazione JWT_SECRET_KEY casuale (256 bit)..."
    NEW_JWT_SECRET=$(openssl rand -hex 32)
    set_env_var "JWT_SECRET_KEY" "$NEW_JWT_SECRET"
    log_ok "JWT_SECRET_KEY generato e salvato in .env."
else
    log_ok "JWT_SECRET_KEY già presente in .env: non modificato."
fi

echo ""

# ------------------------------------------------------------------------
# 5. Credenziali amministratore (username + password -> hash bcrypt)
# ------------------------------------------------------------------------
CURRENT_HASH=$(get_env_value "ADMIN_PASSWORD_HASH")
if [ -z "$CURRENT_HASH" ] || [ "$CURRENT_HASH" = "changeme_generato_da_setup" ]; then
    log_info "Configurazione credenziali amministratore JARVIS."
    read -r -p "Username admin [admin]: " ADMIN_USER_INPUT
    ADMIN_USER_INPUT=${ADMIN_USER_INPUT:-admin}

    while true; do
        read -r -s -p "Password admin (min. 8 caratteri): " ADMIN_PASS_INPUT
        echo ""
        if [ "${#ADMIN_PASS_INPUT}" -lt 8 ]; then
            log_warn "La password deve avere almeno 8 caratteri. Riprova."
            continue
        fi
        read -r -s -p "Conferma password: " ADMIN_PASS_CONFIRM
        echo ""
        if [ "$ADMIN_PASS_INPUT" != "$ADMIN_PASS_CONFIRM" ]; then
            log_warn "Le due password non coincidono. Riprova."
            continue
        fi
        break
    done

    log_info "Generazione hash bcrypt della password..."

    # Ubuntu 23.04+ (incluso 24.04, usato da WSL2) blocca "pip install" diretto
    # sul Python di sistema (PEP 668 - "externally-managed-environment").
    # Per evitare di toccare il Python di sistema o richiedere permessi extra,
    # usiamo un virtual-environment usa-e-getta, isolato, solo per generare
    # l'hash: viene creato, usato e distrutto in pochi secondi.
    HASH_VENV_DIR="$(mktemp -d)/jarvis_hash_venv"

    if ! python3 -m venv "$HASH_VENV_DIR" >/dev/null 2>&1; then
        log_error "Impossibile creare un virtual-environment temporaneo."
        log_error "Installa il pacchetto mancante con: sudo apt update && sudo apt install -y python3-venv"
        exit 1
    fi

    "$HASH_VENV_DIR/bin/pip" install --quiet --upgrade pip
    # Versioni identiche a backend/requirements.txt: garantisce che l'hash generato
    # qui sia bit-per-bit compatibile con la verifica che farà il backend.
    "$HASH_VENV_DIR/bin/pip" install --quiet "passlib==1.7.4" "bcrypt==4.0.1"

    ADMIN_PASSWORD_HASH=$("$HASH_VENV_DIR/bin/python" -c "
from passlib.context import CryptContext
import sys
ctx = CryptContext(schemes=['bcrypt'], deprecated='auto')
print(ctx.hash(sys.argv[1]))
" "$ADMIN_PASS_INPUT")

    rm -rf "$HASH_VENV_DIR"

    set_env_var "ADMIN_USERNAME" "$ADMIN_USER_INPUT"
    # L'hash bcrypt contiene dei "$": senza virgolette singole Docker Compose li legge come
    # variabili (es. $Z6wa), le sostituisce con il vuoto e l'hash arriva al backend corrotto.
    set_env_var "ADMIN_PASSWORD_HASH" "'${ADMIN_PASSWORD_HASH}'"
    unset ADMIN_PASS_INPUT ADMIN_PASS_CONFIRM

    log_ok "Credenziali amministratore salvate in .env (password mai salvata in chiaro)."
else
    log_ok "ADMIN_PASSWORD_HASH già presente in .env: non modificato."
fi

echo ""

# ------------------------------------------------------------------------
# 6. OmniRoute API Key (opzionale in questa fase)
# ------------------------------------------------------------------------
CURRENT_OMNIROUTE_KEY=$(get_env_value "OMNIROUTE_API_KEY")
if [ -z "$CURRENT_OMNIROUTE_KEY" ] || [ "$CURRENT_OMNIROUTE_KEY" = "inserisci_qui_la_tua_api_key" ]; then
    read -r -p "OmniRoute API Key (invio per configurarla più tardi dalla UI): " OMNIROUTE_KEY_INPUT || true
    if [ -n "${OMNIROUTE_KEY_INPUT:-}" ]; then
        set_env_var "OMNIROUTE_API_KEY" "$OMNIROUTE_KEY_INPUT"
        log_ok "OMNIROUTE_API_KEY salvata in .env."
    else
        log_warn "OMNIROUTE_API_KEY non impostata: potrai configurarla in Impostazioni una volta pronta la UI."
    fi
fi

echo ""

# ------------------------------------------------------------------------
# 7. Creazione directory persistenti
# ------------------------------------------------------------------------
log_info "Creazione directory dati/log persistenti..."
mkdir -p backend/data backend/logs searxng
log_ok "Directory create: backend/data, backend/logs, searxng"

echo ""

# ------------------------------------------------------------------------
# 8. Build & avvio Docker Compose
# ------------------------------------------------------------------------
log_info "Build delle immagini Docker (potrebbe richiedere qualche minuto)..."
docker compose build

log_info "Avvio dei container (backend, qdrant, searxng)..."
docker compose up -d

echo ""
log_info "Attesa avvio backend (health check)..."

HEALTH_URL="http://localhost:$(grep '^BACKEND_PORT=' .env | cut -d '=' -f2)/health"
MAX_ATTEMPTS=30
ATTEMPT=0
BACKEND_READY=false

while [ "$ATTEMPT" -lt "$MAX_ATTEMPTS" ]; do
    if curl -sf "$HEALTH_URL" >/dev/null 2>&1; then
        BACKEND_READY=true
        break
    fi
    ATTEMPT=$((ATTEMPT + 1))
    sleep 2
done

echo ""
if [ "$BACKEND_READY" = true ]; then
    log_ok "Backend attivo e funzionante!"
else
    log_error "Il backend non ha risposto entro il timeout. Controlla i log con: docker compose logs backend"
fi

echo ""
echo "=================================================================="
echo "   JARVIS 2.2 — Setup completato"
echo "=================================================================="
echo ""
echo "  API Docs:      http://localhost:$(grep '^BACKEND_PORT=' .env | cut -d '=' -f2)/docs"
echo "  Health check:  $HEALTH_URL"
echo "  Diagnostica:   http://localhost:$(grep '^BACKEND_PORT=' .env | cut -d '=' -f2)/diagnostics"
echo "  Qdrant:        http://localhost:$(grep '^QDRANT_HTTP_PORT=' .env | cut -d '=' -f2)/dashboard"
echo "  SearxNG:       http://localhost:$(grep '^SEARXNG_PORT=' .env | cut -d '=' -f2)"
echo ""
echo "  Comandi utili:"
echo "    docker compose logs -f backend   # segui i log in tempo reale"
echo "    docker compose down              # ferma tutti i servizi"
echo "    docker compose up -d             # riavvia tutti i servizi"
echo ""
echo "  Per l'accesso da iPhone in mobilità, configura Tailscale o"
echo "  Cloudflare Tunnel e aggiorna TAILSCALE_HOSTNAME / "
echo "  CLOUDFLARE_TUNNEL_TOKEN nel file .env."
echo ""