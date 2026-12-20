<#
.SYNOPSIS
    JARVIS 2.2 - Fase 8: prepara l'host Windows per il Host-Bridge (terminale nativo via SSH).

.DESCRIPTION
    Da eseguire UNA VOLTA, in PowerShell come AMMINISTRATORE, sul computer Windows che ospita Docker Desktop.
    Lo script e' idempotente: puoi rilanciarlo senza danni. Cosa fa:
      1. installa e avvia "OpenSSH Server" (servizio sshd, avvio automatico);
      2. irrobustisce sshd_config (solo chiavi, niente password) con un blocco marcato e reversibile;
         fa un backup del file e prova la configurazione con `sshd -t` prima di riavviare (se non e' valida, ripristina);
      3. genera una chiave Ed25519 DEDICATA in <progetto>\secrets\host_bridge\ (con passphrase, salvo -NoPassphrase)
         e la autorizza con restrizioni (niente port-forwarding, agent, X11, pty);
      4. scrive known_hosts con l'impronta VERA dell'host (JARVIS non si fida mai "al primo contatto");
      5. crea una regola firewall che accetta SSH solo da reti private/locali e disattiva la regola predefinita
         di OpenSSH che accettava da qualunque indirizzo.
    Alla fine stampa le due righe da mettere nel file .env.

    NON abilita nulla in JARVIS: il Kill Switch "Terminale Host" resta BLOCCATO finche' non lo sblocchi tu.

.PARAMETER ProjectRoot   Cartella del progetto (default: due livelli sopra questo script).
.PARAMETER User          Utente Windows con cui JARVIS accede (default: l'utente corrente).
.PARAMETER Port          Porta di OpenSSH Server (default 22).
.PARAMETER ContainerHost Nome con cui il container raggiunge l'host (default host.docker.internal).
.PARAMETER NoPassphrase  Chiave SENZA passphrase (sconsigliato: vedi docs/HOST_BRIDGE.md).
.PARAMETER Force         Rigenera la chiave anche se esiste gia'.
.PARAMETER SkipFirewall  Non toccare il firewall.
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = '',
    [string]$User = $env:USERNAME,
    [int]$Port = 22,
    [string]$ContainerHost = 'host.docker.internal',
    [switch]$NoPassphrase,
    [switch]$Force,
    [switch]$SkipFirewall
)

$ErrorActionPreference = 'Stop'

# In Windows PowerShell 5.1 $PSScriptRoot e' vuoto dentro i valori predefiniti dei parametri: si calcola qui.
if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $scriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $ProjectRoot = Split-Path -Parent (Split-Path -Parent $scriptDir)
}
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Step([string]$Message) { Write-Host ''; Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message)   { Write-Host "    OK  $Message" -ForegroundColor Green }
function Write-Note([string]$Message) { Write-Host "    NB  $Message" -ForegroundColor Yellow }
function Stop-Setup([string]$Message) { Write-Host ''; Write-Host "ERRORE: $Message" -ForegroundColor Red; exit 1 }

function Write-TextNoBom([string]$Path, [string]$Text) {
    # Set-Content -Encoding UTF8 in Windows PowerShell 5.1 aggiunge un BOM che rompe authorized_keys e known_hosts.
    [System.IO.File]::WriteAllText($Path, $Text, $Utf8NoBom)
}

function New-Passphrase {
    # 24 caratteri alfanumerici da un generatore crittografico (niente caratteri che diano noie in .env o nella shell).
    $alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
    $bytes = New-Object byte[] 24
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $chars = foreach ($b in $bytes) { $alphabet[$b % $alphabet.Length] }
    return -join $chars
}

function Invoke-Native([string]$File, [string]$Arguments) {
    # Start-Process con una sola stringa di argomenti: un argomento vuoto ("") arriva davvero vuoto, in 5.1 e in 7.
    $p = Start-Process -FilePath $File -ArgumentList $Arguments -Wait -NoNewWindow -PassThru
    return $p.ExitCode
}

# --------------------------------------------------------------------------------------------- controlli
Write-Step 'Controlli iniziali'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Stop-Setup 'Apri PowerShell come Amministratore (tasto destro > Esegui come amministratore) e rilancia lo script.'
}
if ($User -notmatch '^[A-Za-z0-9][A-Za-z0-9._ \\-]{0,127}$') { Stop-Setup "Nome utente non valido: '$User'. Usa -User con il nome dell'account Windows." }
if ($Port -lt 1 -or $Port -gt 65535) { Stop-Setup "Porta non valida: $Port." }
if ($ContainerHost -notmatch '^[A-Za-z0-9._-]+$') { Stop-Setup "ContainerHost non valido: '$ContainerHost'." }
if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'docker-compose.yml'))) {
    Stop-Setup "Non trovo docker-compose.yml in '$ProjectRoot'. Passa la cartella del progetto con -ProjectRoot."
}
$ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
Write-Ok "Progetto: $ProjectRoot"
Write-Ok "Utente con cui JARVIS accedera': $User"
if ($User -ne $env:USERNAME) {
    Write-Note "Stai eseguendo lo script come '$($env:USERNAME)' ma autorizzi '$User': controlla che sia voluto."
}

$sshDir = Join-Path $env:ProgramData 'ssh'
$sshdExe = Join-Path $env:WINDIR 'System32\OpenSSH\sshd.exe'
$sshKeygen = Join-Path $env:WINDIR 'System32\OpenSSH\ssh-keygen.exe'

# ------------------------------------------------------------------------------------ 1. OpenSSH Server
Write-Step 'OpenSSH Server'
$capability = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
if ($null -eq $capability) { Stop-Setup "Questa versione di Windows non offre la funzionalita' OpenSSH Server." }
if ($capability.State -ne 'Installed') {
    Write-Host '    Installo OpenSSH Server (puo'' richiedere un minuto)...'
    Add-WindowsCapability -Online -Name $capability.Name | Out-Null
}
if (-not (Test-Path -LiteralPath $sshdExe)) { Stop-Setup "sshd.exe non trovato in '$sshdExe' dopo l'installazione." }
if (-not (Test-Path -LiteralPath $sshKeygen)) { Stop-Setup "ssh-keygen.exe non trovato in '$sshKeygen': installa anche 'OpenSSH Client' (Impostazioni > App > Funzionalita' facoltative)." }
Set-Service -Name sshd -StartupType Automatic
if ((Get-Service -Name sshd).Status -ne 'Running') { Start-Service -Name sshd }
Write-Ok 'Servizio sshd avviato, avvio automatico.'

$hostPubPath = Join-Path $sshDir 'ssh_host_ed25519_key.pub'
for ($i = 0; $i -lt 20 -and -not (Test-Path -LiteralPath $hostPubPath); $i++) { Start-Sleep -Seconds 1 }
if (-not (Test-Path -LiteralPath $hostPubPath)) { Stop-Setup "Chiave dell'host non trovata: '$hostPubPath'. Riavvia il servizio sshd e rilancia lo script." }

# --------------------------------------------------------------------------------- 2. sshd_config sicuro
Write-Step 'Configurazione di sshd (solo chiavi)'
$config = Join-Path $sshDir 'sshd_config'
$markBegin = '# >>> JARVIS host-bridge (gestito da setup-host-bridge.ps1, non modificare a mano) >>>'
$markEnd = '# <<< JARVIS host-bridge <<<'
if (-not (Test-Path -LiteralPath $config)) { Stop-Setup "sshd_config non trovato in '$config'." }
$backup = Join-Path $sshDir ('sshd_config.jarvis-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$hasBackup = @(Get-ChildItem -LiteralPath $sshDir -Filter 'sshd_config.jarvis-backup-*' -ErrorAction SilentlyContinue).Count -gt 0
if (-not $hasBackup) { Copy-Item -LiteralPath $config -Destination $backup; Write-Ok "Backup: $backup" }
$current = [System.IO.File]::ReadAllText($config)
$pattern = '(?s)' + [regex]::Escape($markBegin) + '.*?' + [regex]::Escape($markEnd) + '\r?\n?'
$rest = [regex]::Replace($current, $pattern, '')
# In testa al file: sshd tiene il PRIMO valore trovato di ogni opzione, e dopo un blocco "Match" le opzioni valgono solo per quel blocco.
$block = $markBegin + "`r`n" + "PasswordAuthentication no`r`n" + "PubkeyAuthentication yes`r`n" + "PermitEmptyPasswords no`r`n" + $markEnd + "`r`n"
$newConfig = $block + $rest
if ($newConfig -ne $current) {
    [System.IO.File]::WriteAllText($config, $newConfig, $Utf8NoBom)
    $testExit = Invoke-Native $sshdExe '-t'
    if ($testExit -ne 0) {
        $latest = Get-ChildItem -LiteralPath $sshDir -Filter 'sshd_config.jarvis-backup-*' | Sort-Object Name | Select-Object -First 1
        [System.IO.File]::WriteAllText($config, $current, $Utf8NoBom)
        Stop-Setup "sshd_config non valido dopo la modifica (sshd -t ha fallito): ho rimesso com'era. Backup originale: $($latest.FullName)"
    }
    Restart-Service -Name sshd
    Write-Ok 'Password disattivate, solo chiavi. sshd riavviato.'
} else {
    Write-Ok 'Gia'' configurato.'
}

# -------------------------------------------------------------------------------------------- 3. chiave
Write-Step 'Chiave Ed25519 dedicata'
$secretsDir = Join-Path $ProjectRoot 'secrets\host_bridge'
New-Item -ItemType Directory -Force -Path $secretsDir | Out-Null
$keyPath = Join-Path $secretsDir 'id_ed25519'
$passphrase = ''
$keyIsNew = $false
if ((Test-Path -LiteralPath $keyPath) -and -not $Force) {
    Write-Ok "Chiave gia' presente: la riuso (usa -Force per rigenerarla)."
} else {
    Remove-Item -LiteralPath $keyPath, "$keyPath.pub" -Force -ErrorAction SilentlyContinue
    if (-not $NoPassphrase) { $passphrase = New-Passphrase }
    $comment = 'jarvis-host-bridge@' + $env:COMPUTERNAME
    $exit = Invoke-Native $sshKeygen ('-q -t ed25519 -a 16 -f "' + $keyPath + '" -N "' + $passphrase + '" -C "' + $comment + '"')
    if ($exit -ne 0 -or -not (Test-Path -LiteralPath $keyPath)) { Stop-Setup 'ssh-keygen non e'' riuscito a creare la chiave.' }
    $keyIsNew = $true
    Write-Ok 'Chiave creata.'
}
# Solo l'utente e SYSTEM possono leggere la chiave privata (Docker Desktop la monta con l'identita' dell'utente).
$aclOut = Invoke-Native 'icacls.exe' ('"' + $keyPath + '" /inheritance:r /grant:r "' + $User + ':(F)" /grant:r "*S-1-5-18:(F)"')
if ($aclOut -ne 0) { Write-Note "Non sono riuscito a restringere i permessi di '$keyPath': fallo a mano (solo '$User')." }
if ($NoPassphrase -and $keyIsNew) {
    Write-Note 'Chiave SENZA passphrase: su cartelle Windows montate in Docker risulta leggibile a tutti gli utenti del container, sandbox compreso.'
}

$pubParts = ([System.IO.File]::ReadAllText("$keyPath.pub")).Trim() -split '\s+'
if ($pubParts.Count -lt 2 -or $pubParts[0] -ne 'ssh-ed25519') { Stop-Setup "Il file '$keyPath.pub' non contiene una chiave Ed25519." }
$authLine = 'no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty ' + $pubParts[0] + ' ' + $pubParts[1] + ' jarvis-host-bridge'

function Set-AuthorizedKey([string]$Path) {
    $existing = @()
    if (Test-Path -LiteralPath $Path) {
        $existing = @([System.IO.File]::ReadAllLines($Path) | Where-Object { $_.Trim() -ne '' -and $_ -notmatch '\sjarvis-host-bridge\s*$' })
    }
    $all = @($existing) + @($authLine)
    Write-TextNoBom $Path (($all -join "`r`n") + "`r`n")
}

# ------------------------------------------------------------------------------- 4. authorized_keys
Write-Step 'Autorizzazione della chiave'
# Gli amministratori Windows usano un file DIVERSO (administrators_authorized_keys) con permessi rigidi: lo si aggiorna
# sempre, cosi' funziona anche se l'appartenenza al gruppo non e' ovvia (es. account Microsoft).
$adminKeys = Join-Path $sshDir 'administrators_authorized_keys'
Set-AuthorizedKey $adminKeys
$aclAdmin = Invoke-Native 'icacls.exe' ('"' + $adminKeys + '" /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F"')
if ($aclAdmin -ne 0) { Stop-Setup "Non sono riuscito a impostare i permessi di '$adminKeys' (sshd li esige)." }
Write-Ok "Aggiornato: $adminKeys"

$profileDir = if ($User -eq $env:USERNAME) { $env:USERPROFILE } else { Join-Path (Split-Path -Parent $env:USERPROFILE) $User }
if (Test-Path -LiteralPath $profileDir) {
    $userSsh = Join-Path $profileDir '.ssh'
    New-Item -ItemType Directory -Force -Path $userSsh | Out-Null
    Set-AuthorizedKey (Join-Path $userSsh 'authorized_keys')
    Write-Ok "Aggiornato: $(Join-Path $userSsh 'authorized_keys')"
} else {
    Write-Note "Cartella profilo di '$User' non trovata: ho aggiornato solo il file degli amministratori."
}

# -------------------------------------------------------------------------------------- 5. known_hosts
Write-Step "Impronta dell'host (known_hosts)"
$hostParts = ([System.IO.File]::ReadAllText($hostPubPath)).Trim() -split '\s+'
if ($hostParts.Count -lt 2 -or $hostParts[0] -ne 'ssh-ed25519') { Stop-Setup "'$hostPubPath' non contiene una chiave Ed25519." }
$knownName = if ($Port -eq 22) { $ContainerHost } else { '[' + $ContainerHost + ']:' + $Port }
$knownPath = Join-Path $secretsDir 'known_hosts'
Write-TextNoBom $knownPath ($knownName + ' ' + $hostParts[0] + ' ' + $hostParts[1] + "`n")
Write-Ok "Scritto: $knownPath"

# -------------------------------------------------------------------------------------------- 6. firewall
if ($SkipFirewall) {
    Write-Step 'Firewall (saltato su richiesta)'
} else {
    Write-Step 'Firewall'
    $ruleName = 'JARVIS Host Bridge (SSH)'
    Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -Profile Any `
        -RemoteAddress @('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fe80::/10', 'fc00::/7') | Out-Null
    Write-Ok "Regola '$ruleName': SSH solo da reti private e locali."
    $defaultRule = Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue
    if ($defaultRule) {
        Disable-NetFirewallRule -Name 'OpenSSH-Server-In-TCP'
        Write-Ok 'Disattivata la regola predefinita di OpenSSH (accettava da qualunque indirizzo).'
    }
}

# ------------------------------------------------------------------------------------------- riepilogo
Write-Host ''
Write-Host '=====================================================================' -ForegroundColor Green
Write-Host ' Host Windows pronto. Ora, in JARVIS:' -ForegroundColor Green
Write-Host '=====================================================================' -ForegroundColor Green
Write-Host ''
Write-Host " 1) Aggiungi queste righe al file .env ($ProjectRoot\.env):"
Write-Host ''
Write-Host "      HOST_BRIDGE_USER=$User"
if ($passphrase) {
    Write-Host "      HOST_BRIDGE_KEY_PASSPHRASE=$passphrase"
    Write-Host ''
    Write-Host '    La passphrase e'' mostrata SOLO adesso: salvala nel .env (non la perdi, ma non e'' scritta altrove).' -ForegroundColor Yellow
} elseif ($keyIsNew) {
    Write-Host '      (nessuna passphrase: lascia HOST_BRIDGE_KEY_PASSPHRASE vuota)'
} else {
    Write-Host '      HOST_BRIDGE_KEY_PASSPHRASE=<quella gia'' presente nel .env, se la chiave ne ha una>'
}
if ($Port -ne 22) { Write-Host "      HOST_BRIDGE_PORT=$Port" }
if ($ContainerHost -ne 'host.docker.internal') { Write-Host "      HOST_BRIDGE_HOST=$ContainerHost" }
Write-Host ''
Write-Host ' 2) Riavvia il backend:   docker compose up -d --build backend'
Write-Host ' 3) Verifica (Swagger http://localhost:8000/docs):   GET /tools/host/status   deve dire "ready": true'
Write-Host ''
Write-Host ' Il Kill Switch "Terminale Host" resta BLOCCATO finche'' non lo sblocchi tu dalla vista Progetti.'
Write-Host ' Per annullare tutto: scripts\windows\remove-host-bridge.ps1'
Write-Host ''
