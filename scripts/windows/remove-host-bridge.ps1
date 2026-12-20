<#
.SYNOPSIS
    JARVIS 2.2 - Fase 8: annulla le modifiche fatte da setup-host-bridge.ps1.

.DESCRIPTION
    Da eseguire in PowerShell come AMMINISTRATORE. Di base:
      - toglie la chiave di JARVIS da administrators_authorized_keys e dal file authorized_keys dell'utente;
      - toglie da sshd_config il blocco "JARVIS host-bridge" (e prova la configurazione con `sshd -t`);
      - elimina la regola firewall "JARVIS Host Bridge (SSH)".
    Opzioni:
      -StopService   ferma il servizio sshd e lo mette in avvio manuale (non lo disinstalla);
      -DeleteKeys    cancella anche la chiave privata, la pubblica e known_hosts da <progetto>\secrets\host_bridge.
    La regola firewall predefinita di OpenSSH, disattivata dal setup, NON viene riattivata (accettava da qualunque indirizzo).
    In JARVIS basta anche solo lasciare il Kill Switch "Terminale Host" bloccato: lo e' di base.

.PARAMETER ProjectRoot Cartella del progetto (default: due livelli sopra questo script).
.PARAMETER User        Utente Windows autorizzato dal setup (default: l'utente corrente).
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = '',
    [string]$User = $env:USERNAME,
    [switch]$StopService,
    [switch]$DeleteKeys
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
function Stop-Remove([string]$Message) { Write-Host ''; Write-Host "ERRORE: $Message" -ForegroundColor Red; exit 1 }

function Invoke-Native([string]$File, [string]$Arguments) {
    $p = Start-Process -FilePath $File -ArgumentList $Arguments -Wait -NoNewWindow -PassThru
    return $p.ExitCode
}

function Remove-AuthorizedKey([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $lines = @([System.IO.File]::ReadAllLines($Path))
    $kept = @($lines | Where-Object { $_ -notmatch '\sjarvis-host-bridge\s*$' })
    if ($kept.Count -eq $lines.Count) { return $false }
    $text = if ($kept.Count -gt 0) { ($kept -join "`r`n") + "`r`n" } else { '' }
    [System.IO.File]::WriteAllText($Path, $text, $Utf8NoBom)
    return $true
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Stop-Remove 'Apri PowerShell come Amministratore e rilancia lo script.'
}

$sshDir = Join-Path $env:ProgramData 'ssh'
$sshdExe = Join-Path $env:WINDIR 'System32\OpenSSH\sshd.exe'

Write-Step 'Chiave di JARVIS dagli authorized_keys'
if (Remove-AuthorizedKey (Join-Path $sshDir 'administrators_authorized_keys')) { Write-Ok 'Tolta da administrators_authorized_keys.' } else { Write-Ok 'Non era in administrators_authorized_keys.' }
$profileDir = if ($User -eq $env:USERNAME) { $env:USERPROFILE } else { Join-Path (Split-Path -Parent $env:USERPROFILE) $User }
if (Remove-AuthorizedKey (Join-Path $profileDir '.ssh\authorized_keys')) { Write-Ok "Tolta da authorized_keys di '$User'." } else { Write-Ok "Non era in authorized_keys di '$User'." }

Write-Step 'sshd_config'
$config = Join-Path $sshDir 'sshd_config'
if (Test-Path -LiteralPath $config) {
    $markBegin = '# >>> JARVIS host-bridge (gestito da setup-host-bridge.ps1, non modificare a mano) >>>'
    $markEnd = '# <<< JARVIS host-bridge <<<'
    $current = [System.IO.File]::ReadAllText($config)
    $pattern = '(?s)' + [regex]::Escape($markBegin) + '.*?' + [regex]::Escape($markEnd) + '\r?\n?'
    $cleaned = [regex]::Replace($current, $pattern, '')
    if ($cleaned -ne $current) {
        [System.IO.File]::WriteAllText($config, $cleaned, $Utf8NoBom)
        if ((Invoke-Native $sshdExe '-t') -ne 0) {
            [System.IO.File]::WriteAllText($config, $current, $Utf8NoBom)
            Stop-Remove 'sshd_config non valido dopo la modifica: ho rimesso com''era.'
        }
        if ((Get-Service -Name sshd -ErrorAction SilentlyContinue) -and (Get-Service -Name sshd).Status -eq 'Running') { Restart-Service -Name sshd }
        Write-Ok 'Blocco JARVIS tolto (le password tornano come da configurazione di Windows).'
    } else {
        Write-Ok 'Nessun blocco JARVIS da togliere.'
    }
}

Write-Step 'Firewall'
$rule = Get-NetFirewallRule -DisplayName 'JARVIS Host Bridge (SSH)' -ErrorAction SilentlyContinue
if ($rule) { $rule | Remove-NetFirewallRule; Write-Ok 'Regola eliminata.' } else { Write-Ok 'Nessuna regola da eliminare.' }

if ($StopService) {
    Write-Step 'Servizio sshd'
    if (Get-Service -Name sshd -ErrorAction SilentlyContinue) {
        Stop-Service -Name sshd -Force
        Set-Service -Name sshd -StartupType Manual
        Write-Ok 'sshd fermato, avvio manuale.'
    }
}

if ($DeleteKeys) {
    Write-Step 'Chiavi del progetto'
    $secretsDir = Join-Path $ProjectRoot 'secrets\host_bridge'
    foreach ($name in 'id_ed25519', 'id_ed25519.pub', 'known_hosts') {
        $path = Join-Path $secretsDir $name
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force; Write-Ok "Cancellato: $path" }
    }
}

Write-Host ''
Write-Note 'Ricorda di togliere (o svuotare) HOST_BRIDGE_USER e HOST_BRIDGE_KEY_PASSPHRASE nel file .env.'
Write-Host ''
