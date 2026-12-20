@echo off
setlocal EnableDelayedExpansion
REM ============================================================================
REM JARVIS 2.2 -- Setup Windows (launcher)
REM
REM Lo stack JARVIS gira interamente dentro WSL2 Ubuntu + Docker (vedi Blueprint,
REM Contesto Operativo). Questo script NON reinstalla la logica di setup.sh:
REM verifica solo che WSL2 e Docker Desktop siano pronti, poi invoca setup.sh
REM dentro la distribuzione WSL corretta, passando il percorso di questa cartella.
REM ============================================================================

echo.
echo ==================================================================
echo    JARVIS 2.2 -- Setup Windows (launcher verso WSL2)
echo ==================================================================
echo.

REM --- 1. Verifica presenza comando wsl -------------------------------------
where wsl >nul 2>nul
if errorlevel 1 (
    echo [FAIL] Il comando "wsl" non e' disponibile in questo sistema.
    echo        Installa WSL2 con: wsl --install
    echo        Documentazione: https://learn.microsoft.com/windows/wsl/install
    pause
    exit /b 1
)
echo [ OK ] Comando wsl trovato.

REM --- 2. Verifica che esista almeno una distribuzione WSL installata -------
wsl -l -q >nul 2>nul
if errorlevel 1 (
    echo [FAIL] Nessuna distribuzione WSL rilevata.
    echo        Installa Ubuntu con: wsl --install -d Ubuntu
    pause
    exit /b 1
)
echo [ OK ] Distribuzione WSL rilevata.

REM --- 3. Verifica presenza comando docker (Docker Desktop con backend WSL2) -
where docker >nul 2>nul
if errorlevel 1 (
    echo [FAIL] Docker Desktop non risulta installato o "docker" non e' nel PATH.
    echo        Scaricalo da: https://www.docker.com/products/docker-desktop/
    echo        Durante l'installazione abilita "Use WSL 2 based engine".
    pause
    exit /b 1
)
echo [ OK ] Comando docker trovato.

docker info >nul 2>nul
if errorlevel 1 (
    echo [FAIL] Docker Desktop non risponde. Avvialo manualmente e riprova.
    pause
    exit /b 1
)
echo [ OK ] Docker Desktop attivo.

REM --- 4. Conversione del percorso Windows corrente in percorso WSL ----------
set "WIN_PATH=%~dp0"
REM Rimuove il backslash finale, se presente
if "%WIN_PATH:~-1%"=="\" set "WIN_PATH=%WIN_PATH:~0,-1%"

for /f "usebackq delims=" %%P in (`wsl wslpath -a "%WIN_PATH%"`) do set "WSL_PATH=%%P"

if "%WSL_PATH%"=="" (
    echo [FAIL] Impossibile convertire il percorso Windows in percorso WSL.
    echo        Percorso Windows: %WIN_PATH%
    pause
    exit /b 1
)
echo [ OK ] Percorso progetto in WSL: %WSL_PATH%

REM --- 5. Esecuzione di setup.sh dentro WSL2 ---------------------------------
echo.
echo [INFO] Avvio setup.sh dentro WSL2 (potrebbe chiedere input interattivo)...
echo.

wsl bash -lc "cd '%WSL_PATH%' && chmod +x setup.sh && ./setup.sh"
set "SETUP_EXIT_CODE=%ERRORLEVEL%"

echo.
if "%SETUP_EXIT_CODE%"=="0" (
    echo [ OK ] Setup completato con successo.
) else (
    echo [FAIL] setup.sh e' terminato con codice di errore %SETUP_EXIT_CODE%.
    echo        Controlla l'output sopra per i dettagli.
)

echo.
pause
exit /b %SETUP_EXIT_CODE%