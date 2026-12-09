# Installs Blitz NoAds from an extracted app payload.
#
# The bootstrapper (installer/BlitzNoAdsSetup.cs) extracts the payload to
# %LOCALAPPDATA%\BlitzNoAds\app and runs this script. It also works standalone
# from a clone: powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#
# Steps:
#   * verify the payload landmarks (launcher, script, PSL, domains)
#   * generate the PAC into build\ (Python sync/make, then make_pac.ps1 fallback)
#   * retarget existing Blitz shortcuts and the autostart Run value
#   * create the "Blitz (no ads)" desktop shortcut (unless skipped)
#   * create a Start Menu BlitzNoAds folder with launch/uninstall/diagnose links
#   * register an uninstall entry under HKCU so Windows Settings can remove it
#
# Individual steps are best effort: a failure is logged and the remaining steps
# still run. Only a broken payload root is fatal.
param(
    [string]$Base = $PSScriptRoot,
    [string]$BuildDir = '',
    [string[]]$ShortcutDirs = @(),
    [string]$StatePath = '',
    [string]$DesktopDir = '',
    [string]$StartMenuDir = '',
    [string]$UninstallKeyPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds',
    [switch]$SkipUninstallRegister,
    [switch]$SkipShortcuts,
    [switch]$SkipDesktopShortcut,
    [switch]$SkipStartMenuShortcuts,
    [switch]$SkipAutostart
)

$ErrorActionPreference = 'Stop'

function Write-InstallLog([string]$Message) {
    Write-Host "[install] $Message"
}

$appRoot = Split-Path -Parent $Base
if ([string]::IsNullOrWhiteSpace($BuildDir)) {
    $BuildDir = Join-Path $appRoot 'build'
}
if ([string]::IsNullOrWhiteSpace($StatePath)) {
    $StatePath = Join-Path $BuildDir 'wiring-state.json'
}

# --- fatal payload check -----------------------------------------------------
$launcher = Join-Path $Base 'launch_noads.ps1'
$retarget = Join-Path $Base 'retarget_shortcuts.ps1'
$makePac = Join-Path $Base 'make_pac.ps1'
$pslPath = Join-Path $appRoot 'data\public_suffix_list.dat'
$domainsPath = Join-Path $appRoot 'domains.txt'

$missing = @()
foreach ($required in @($launcher, $retarget, $makePac, $pslPath, $domainsPath)) {
    if (-not (Test-Path -LiteralPath $required)) {
        $missing += $required
    }
}
if ($missing.Count -gt 0) {
    foreach ($path in $missing) {
        Write-Host "[install] ERROR: payload file missing: $path"
    }
    Write-Error 'Incomplete Blitz NoAds payload; nothing was installed.'
    exit 1
}

New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
Write-InstallLog "installing from $appRoot"
Write-InstallLog "build directory: $BuildDir"

# --- PAC generation ----------------------------------------------------------
# sync_pac.py needs an installed Blitz (it reads app.asar); make_pac.py only
# needs domains.txt + the vendored PSL. make_pac.ps1 is the no-Python fallback.
$pacUrl = Join-Path $BuildDir 'blitz-pac-url.txt'
$python = $null
try {
    . (Join-Path $Base 'python_resolve.ps1')
    $python = Get-BlitzPython -CacheDir $BuildDir
}
catch {
    Write-InstallLog "WARNING: Python probe failed: $($_.Exception.Message)"
}

if ($python) {
    Write-InstallLog "python: $python"
    try {
        $syncScript = Join-Path $Base 'sync_pac.py'
        $syncOutput = & $python $syncScript --out $BuildDir 2>&1
        foreach ($line in @($syncOutput)) {
            if ($line) { Write-InstallLog "  $line" }
        }
    }
    catch {
        Write-InstallLog "sync_pac.py failed, falling back to make_pac.py: $($_.Exception.Message)"
    }
}
else {
    Write-InstallLog 'WARNING: Python 3 not found; using the PowerShell PAC generator.'
}

if (-not (Test-Path -LiteralPath $pacUrl) -and $python) {
    try {
        $makeScript = Join-Path $Base 'make_pac.py'
        $makeOutput = & $python $makeScript --out $BuildDir 2>&1
        foreach ($line in @($makeOutput)) {
            if ($line) { Write-InstallLog "  $line" }
        }
    }
    catch {
        Write-InstallLog "make_pac.py failed: $($_.Exception.Message)"
    }
}

if (-not (Test-Path -LiteralPath $pacUrl)) {
    try {
        & $makePac -Out $BuildDir
    }
    catch {
        Write-InstallLog "make_pac.ps1 failed: $($_.Exception.Message)"
    }
}

if (Test-Path -LiteralPath $pacUrl) {
    Write-InstallLog "PAC generated: $pacUrl"
}
else {
    Write-InstallLog ('WARNING: PAC generation failed. launch_noads.ps1 will retry ' +
        'on the first launch, but Blitz may start without the PAC until then.')
}

# --- shortcuts and autostart wiring -----------------------------------------
if ($StartMenuDir -eq '') {
    $StartMenuDir = Join-Path ([Environment]::GetFolderPath('Programs')) 'BlitzNoAds'
}

if (-not $SkipShortcuts) {
    try {
        $retargetArgs = @{
            Base      = $Base
            StatePath = $StatePath
        }
        if ($ShortcutDirs) { $retargetArgs['ShortcutDirs'] = $ShortcutDirs }
        if ($SkipAutostart) { $retargetArgs['SkipAutostart'] = $true }
        & $retarget @retargetArgs
        Write-InstallLog "existing Blitz shortcuts retargeted (state: $StatePath)"
    }
    catch {
        Write-InstallLog "WARNING: shortcut retarget failed: $($_.Exception.Message)"
    }

    if (-not $SkipDesktopShortcut) {
        try {
            $shortcutArgs = @{ Base = $Base }
            if ($DesktopDir) { $shortcutArgs['DesktopDir'] = $DesktopDir }
            & (Join-Path $Base 'make_shortcut.ps1') @shortcutArgs
            Write-InstallLog 'desktop shortcut created'
        }
        catch {
            Write-InstallLog "WARNING: desktop shortcut failed: $($_.Exception.Message)"
        }
    }
    else {
        Write-InstallLog 'desktop shortcut skipped (-SkipDesktopShortcut)'
    }

    if (-not $SkipStartMenuShortcuts) {
        try {
            $powershellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
            $launcher = Join-Path $Base 'launch_noads.ps1'
            $uninstallScript = Join-Path $Base 'uninstall.ps1'
            $diagnoseScript = Join-Path $Base 'diagnose_shortcut.ps1'
            $blitzExe = Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'
            $blitzDir = Split-Path -Parent $blitzExe

            New-Item -ItemType Directory -Force -Path $StartMenuDir | Out-Null
            $shell = New-Object -ComObject WScript.Shell

            $links = @(
                @{
                    Name        = 'Blitz (no ads)'
                    Arguments   = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $launcher + '"'
                    WorkingDir  = $blitzDir
                    Icon        = $blitzExe
                    Description = 'Blitz with ad domains routed to a dead proxy (Blitz process only)'
                },
                @{
                    Name        = 'Uninstall BlitzNoAds'
                    Arguments   = '-NoProfile -ExecutionPolicy Bypass -File "' + $uninstallScript + '"'
                    WorkingDir  = $Base
                    Icon        = ''
                    Description = 'Remove the Blitz NoAds shortcuts and wiring'
                },
                @{
                    Name        = 'BlitzNoAds Diagnose'
                    Arguments   = '-NoProfile -ExecutionPolicy Bypass -File "' + $diagnoseScript + '"'
                    WorkingDir  = $Base
                    Icon        = ''
                    Description = 'Print a Blitz NoAds diagnostic report'
                }
            )

            foreach ($link in $links) {
                $lnk = Join-Path $StartMenuDir ($link.Name + '.lnk')
                $shortcut = $shell.CreateShortcut($lnk)
                $shortcut.TargetPath = $powershellExe
                $shortcut.Arguments = [string]$link.Arguments
                $shortcut.WorkingDirectory = [string]$link.WorkingDir
                if ($link.Icon -and (Test-Path -LiteralPath $link.Icon)) {
                    $shortcut.IconLocation = "$($link.Icon),0"
                }
                $shortcut.Description = [string]$link.Description
                $shortcut.Save()
            }
            Write-InstallLog "Start Menu shortcuts created: $StartMenuDir"
        }
        catch {
            Write-InstallLog "WARNING: Start Menu shortcuts failed: $($_.Exception.Message)"
        }
    }
    else {
        Write-InstallLog 'Start Menu shortcuts skipped (-SkipStartMenuShortcuts)'
    }
}
else {
    Write-InstallLog 'shortcut wiring skipped (-SkipShortcuts)'
}

# --- uninstall registration --------------------------------------------------
if (-not $SkipUninstallRegister) {
    try {
        $version = '0.1.0'
        $pyprojectPath = Join-Path $appRoot 'pyproject.toml'
        if (Test-Path -LiteralPath $pyprojectPath) {
            $versionMatch = [regex]::Match(
                (Get-Content -LiteralPath $pyprojectPath -Raw),
                '(?m)^\s*version\s*=\s*"([^"]+)"')
            if ($versionMatch.Success) {
                $version = $versionMatch.Groups[1].Value
            }
        }

        $powershellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $uninstallScript = Join-Path $Base 'uninstall.ps1'
        $uninstallString = '"' + $powershellExe + '" -NoProfile -ExecutionPolicy Bypass -File "' +
            $uninstallScript + '"'

        New-Item -Path $UninstallKeyPath -Force | Out-Null
        Set-ItemProperty -Path $UninstallKeyPath -Name DisplayName -Value 'Blitz NoAds'
        Set-ItemProperty -Path $UninstallKeyPath -Name DisplayVersion -Value $version
        Set-ItemProperty -Path $UninstallKeyPath -Name Publisher -Value 'supposedtobescruz'
        Set-ItemProperty -Path $UninstallKeyPath -Name InstallLocation -Value $appRoot
        Set-ItemProperty -Path $UninstallKeyPath -Name UninstallString -Value $uninstallString
        Write-InstallLog "uninstall entry registered: $UninstallKeyPath (version $version)"
    }
    catch {
        Write-InstallLog "WARNING: uninstall registration failed: $($_.Exception.Message)"
    }
}
else {
    Write-InstallLog 'uninstall registration skipped (-SkipUninstallRegister)'
}

# --- summary -----------------------------------------------------------------
$blitzExe = Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'
Write-InstallLog "install directory: $appRoot"
Write-InstallLog "wiring state: $StatePath"
if ($python) {
    Write-InstallLog 'python: found'
}
else {
    Write-InstallLog 'python: missing (PAC regeneration will use make_pac.ps1)'
}
if (Test-Path -LiteralPath $blitzExe) {
    Write-InstallLog "Blitz: $blitzExe"
}
else {
    Write-InstallLog "WARNING: Blitz.exe not found at $blitzExe; install Blitz before launching."
}
Write-InstallLog 'done'
exit 0
