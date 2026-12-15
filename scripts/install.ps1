# Installs Blitz NoAds from an extracted app payload.
#
# The bootstrapper (installer/BlitzNoAdsSetup.cs) extracts the payload to
# %LOCALAPPDATA%\BlitzNoAds\app and runs this script. It also works standalone
# from a clone: powershell -ExecutionPolicy RemoteSigned -File scripts\install.ps1
#
# Steps:
#   * verify the payload landmarks (launcher, script, PSL, domains)
#   * generate the PAC into build\ (Python sync/make, then make_pac.ps1 fallback)
#   * retarget existing Blitz shortcuts and the autostart Run value
#   * create the "Blitz (no ads)" desktop shortcut (unless skipped)
#   * create a Start Menu BlitzNoAds folder with launch/uninstall/diagnose links
#   * register an uninstall entry under HKCU so Windows Settings can remove it
#   * register the IFEO debugger wrapper for Blitz.exe in both registry views so
#     every launch gets the PAC (unless -SkipIfeo; skipped without elevation)
#
# Individual steps are best effort: a failure is logged and the remaining steps
# still run. Only a broken payload root is fatal.
#
# -WhatIf is a manual dry-run switch (this script deliberately does not use
# SupportsShouldProcess): every mutating step is logged as "[WhatIf] would ..."
# instead of running, and no file, shortcut or registry write happens. The
# shortcut retarget still runs, with its own -DryRun switch, so its
# would-retarget lines show what a real install would change.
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
    [switch]$EnableDesktopShortcut,
    [switch]$SkipStartMenuShortcuts,
    [switch]$SkipAutostart,
    [switch]$SkipIfeo,
    [switch]$EnableIfeo,
    [string]$IfeoRootPath = '',
    [string]$BlitzInstallDir = '',
    [string]$VersionFilePath = '',
    [switch]$WhatIf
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

# --- installer preferences from a previous install ---------------------------
# Silent updates honor choices made at GUI/console install time.
try {
    $prefsPath = Join-Path $appRoot '.installer-prefs.json'
    if (Test-Path -LiteralPath $prefsPath) {
        $prefs = Get-Content -LiteralPath $prefsPath -Raw | ConvertFrom-Json
        if (-not $PSBoundParameters.ContainsKey('SkipDesktopShortcut') -and $prefs.desktopShortcut -eq $false) {
            $SkipDesktopShortcut = $true
            Write-InstallLog 'desktop shortcut skipped (saved preference)'
        }
        if (-not $PSBoundParameters.ContainsKey('SkipIfeo') -and $prefs.keepBlockingAfterUpdates -eq $false) {
            $SkipIfeo = $true
            Write-InstallLog 'IFEO update protection skipped (saved preference)'
        }
    }
}
catch {
    Write-InstallLog "WARNING: could not read installer preferences: $($_.Exception.Message)"
}

# Explicit enable switches (Setup passes these for interactive runs instead of
# a switch-false value, which PowerShell 5.1 cannot bind from a native command
# line): the current choice wins over saved prefs copied from a prior install.
if ($PSBoundParameters.ContainsKey('EnableDesktopShortcut')) {
    $SkipDesktopShortcut = $false
    Write-InstallLog 'desktop shortcut enabled (explicit switch)'
}
if ($PSBoundParameters.ContainsKey('EnableIfeo')) {
    $SkipIfeo = $false
    Write-InstallLog 'IFEO update protection enabled (explicit switch)'
}

# --- hermetic test overrides ---------------------------------------------------
# Tests run Setup --silent against a temp install dir; without redirection
# install.ps1 would write the REAL Desktop/Start Menu shortcuts, Run value
# retarget, uninstall key, and HKLM IFEO entries pointing into the temp dir
# (deleted when the test ends). BLITZ_NOADS_TEST_* env vars redirect every
# mutating step into temp locations. Explicit parameters still win.
$testOverrides = $false
if (-not $PSBoundParameters.ContainsKey('DesktopDir') -and $env:BLITZ_NOADS_TEST_DESKTOP_DIR) {
    $DesktopDir = $env:BLITZ_NOADS_TEST_DESKTOP_DIR; $testOverrides = $true
}
if (-not $PSBoundParameters.ContainsKey('StartMenuDir') -and $env:BLITZ_NOADS_TEST_STARTMENU_DIR) {
    $StartMenuDir = $env:BLITZ_NOADS_TEST_STARTMENU_DIR; $testOverrides = $true
}
if (-not $PSBoundParameters.ContainsKey('ShortcutDirs') -and $env:BLITZ_NOADS_TEST_SHORTCUT_DIRS) {
    $ShortcutDirs = @($env:BLITZ_NOADS_TEST_SHORTCUT_DIRS -split ';' | Where-Object { $_ }); $testOverrides = $true
}
if (-not $PSBoundParameters.ContainsKey('UninstallKeyPath') -and $env:BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH) {
    $UninstallKeyPath = $env:BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH; $testOverrides = $true
}
if (-not $PSBoundParameters.ContainsKey('BlitzInstallDir') -and $env:BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR) {
    $BlitzInstallDir = $env:BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR; $testOverrides = $true
}
if (-not $PSBoundParameters.ContainsKey('SkipAutostart') -and $env:BLITZ_NOADS_TEST_SKIP_AUTOSTART -eq '1') {
    $SkipAutostart = $true; $testOverrides = $true
}
if (-not $PSBoundParameters.ContainsKey('SkipIfeo') -and $env:BLITZ_NOADS_TEST_SKIP_IFEO -eq '1') {
    $SkipIfeo = $true; $testOverrides = $true
}
if ($testOverrides) {
    Write-InstallLog 'hermetic test overrides active (BLITZ_NOADS_TEST_* env)'
}

# --- Blitz install directory resolution ---------------------------------------
# Order: explicit -BlitzInstallDir / BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR, then
# registry discovery (HKCU and HKLM Uninstall InstallLocation, both views),
# then the default %LOCALAPPDATA%\Programs\Blitz.
function Resolve-BlitzInstallDir {
    if (-not [string]::IsNullOrWhiteSpace($BlitzInstallDir)) {
        return $BlitzInstallDir.Trim().TrimEnd('\')
    }
    $candidate = ''
    $uninstallRoots = @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKCU:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
    )
    foreach ($root in $uninstallRoots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        foreach ($subKey in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
            try {
                $props = Get-ItemProperty -LiteralPath $subKey.PSPath -ErrorAction Stop
                $location = ([string]$props.InstallLocation).Trim().Trim('"').TrimEnd('\')
                if ([string]::IsNullOrWhiteSpace($location)) { continue }
                if (Test-Path -LiteralPath (Join-Path $location 'Blitz.exe')) {
                    return $location
                }
                if ([string]::IsNullOrEmpty($candidate) -and
                    ([string]$props.DisplayName -like '*Blitz*') -and
                    ($location -like '*\Blitz')) {
                    $candidate = $location
                }
            }
            catch {
                continue
            }
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($candidate)) {
        return $candidate
    }
    return (Join-Path $env:LOCALAPPDATA 'Programs\Blitz')
}

$blitzDirResolved = Resolve-BlitzInstallDir
$blitzExeResolved = Join-Path $blitzDirResolved 'Blitz.exe'
$blitzFound = Test-Path -LiteralPath $blitzExeResolved
if (-not $blitzFound) {
    Write-InstallLog "WARNING: Blitz not found at $blitzExeResolved; update protection skipped - rerun Setup after installing Blitz"
}

# Step results written to build\install-result.json at the end of the run.
$resultPac = 'failed'
$resultShortcuts = 'skipped'
$resultIfeo = 'skipped'
$resultUninstallRegistration = 'skipped'
$resultRetarget = 'skipped'
$shortcutStepFailed = $false
$wrapperConfigFailed = $false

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

if ($WhatIf) {
    Write-InstallLog "[WhatIf] would create build directory: $BuildDir"
}
else {
    New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
}
Write-InstallLog "installing from $appRoot"
Write-InstallLog "build directory: $BuildDir"

# --- PAC generation ----------------------------------------------------------
# sync_pac.py needs an installed Blitz (it reads app.asar); make_pac.py only
# needs domains.txt + the vendored PSL. make_pac.ps1 is the no-Python fallback.
$pacUrl = Join-Path $BuildDir 'blitz-pac-url.txt'
$python = $null
try {
    . (Join-Path $Base 'python_resolve.ps1')
    if ($WhatIf) {
        # Empty cache dir: the probe may run, but it must not write
        # python-path.txt into the build directory.
        $python = Get-BlitzPython -CacheDir ''
    }
    else {
        $python = Get-BlitzPython -CacheDir $BuildDir
    }
}
catch {
    Write-InstallLog "WARNING: Python probe failed: $($_.Exception.Message)"
}

if ($WhatIf) {
    $resultPac = 'skipped'
    Write-InstallLog "[WhatIf] would generate PAC into $BuildDir (sync_pac.py, make_pac.py and make_pac.ps1 skipped)"
}
else {
    # Remove any stale PAC from a previous install so the existence checks
    # below reflect this run's generation, not leftovers.
    if (Test-Path -LiteralPath $pacUrl) {
        Remove-Item -LiteralPath $pacUrl -Force
        Write-InstallLog "removed stale PAC from previous install: $pacUrl"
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
        $resultPac = 'ok'
        Write-InstallLog "PAC generated: $pacUrl"
    }
    else {
        $resultPac = 'failed'
        Write-InstallLog ('WARNING: PAC generation failed. launch_noads.ps1 will retry ' +
            'on the first launch, but Blitz may start without the PAC until then.')
    }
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
        if ($WhatIf) {
            $retargetArgs['DryRun'] = $true
            Write-InstallLog "[WhatIf] would retarget existing Blitz shortcuts (retarget_shortcuts.ps1 -DryRun; state: $StatePath)"
        }
        & $retarget @retargetArgs
        if ($WhatIf) {
            $resultRetarget = 'skipped'
            Write-InstallLog '[WhatIf] shortcut retarget dry-run complete (no shortcuts changed)'
        }
        else {
            $resultRetarget = 'ok'
            Write-InstallLog "existing Blitz shortcuts retargeted (state: $StatePath)"
        }
    }
    catch {
        $resultRetarget = 'failed'
        $shortcutStepFailed = $true
        Write-InstallLog "WARNING: shortcut retarget failed: $($_.Exception.Message)"
    }

    if (-not $SkipDesktopShortcut) {
        try {
            if ($WhatIf) {
                $desktopDirForWhatIf = if ([string]::IsNullOrWhiteSpace($DesktopDir)) {
                    [Environment]::GetFolderPath('Desktop')
                }
                else {
                    $DesktopDir
                }
                $desktopLnk = Join-Path $desktopDirForWhatIf 'Blitz (no ads).lnk'
                Write-InstallLog "[WhatIf] would create desktop shortcut: $desktopLnk (target: powershell.exe -File `"$launcher`")"
            }
            else {
                $shortcutArgs = @{ Base = $Base }
                if ($DesktopDir) { $shortcutArgs['DesktopDir'] = $DesktopDir }
                & (Join-Path $Base 'make_shortcut.ps1') @shortcutArgs
                Write-InstallLog 'desktop shortcut created'
            }
        }
        catch {
            $shortcutStepFailed = $true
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
            $blitzExe = $blitzExeResolved
            $blitzDir = $blitzDirResolved

            $links = @(
                @{
                    Name        = 'Blitz (no ads)'
                    Arguments   = '-NoProfile -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' + $launcher + '"'
                    WorkingDir  = $blitzDir
                    Icon        = $blitzExe
                    Description = 'Blitz with ad domains routed to a dead proxy (Blitz process only)'
                },
                @{
                    Name        = 'Uninstall BlitzNoAds'
                    Arguments   = '-NoProfile -ExecutionPolicy RemoteSigned -File "' + $uninstallScript + '"'
                    WorkingDir  = $Base
                    Icon        = ''
                    Description = 'Remove the Blitz NoAds shortcuts and wiring'
                },
                @{
                    Name        = 'BlitzNoAds Diagnose'
                    Arguments   = '-NoProfile -ExecutionPolicy RemoteSigned -File "' + $diagnoseScript + '"'
                    WorkingDir  = $Base
                    Icon        = ''
                    Description = 'Print a Blitz NoAds diagnostic report'
                }
            )

            if ($WhatIf) {
                Write-InstallLog "[WhatIf] would create Start Menu folder: $StartMenuDir"
                foreach ($link in $links) {
                    $lnk = Join-Path $StartMenuDir ($link.Name + '.lnk')
                    Write-InstallLog "[WhatIf] would create Start Menu shortcut: $lnk"
                }
            }
            else {
                New-Item -ItemType Directory -Force -Path $StartMenuDir | Out-Null
                $shell = New-Object -ComObject WScript.Shell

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
        }
        catch {
            $shortcutStepFailed = $true
            Write-InstallLog "WARNING: Start Menu shortcuts failed: $($_.Exception.Message)"
        }
    }
    else {
        Write-InstallLog 'Start Menu shortcuts skipped (-SkipStartMenuShortcuts)'
    }
    if ($shortcutStepFailed) {
        $resultShortcuts = 'failed'
    }
    elseif ($WhatIf) {
        $resultShortcuts = 'skipped'
    }
    else {
        $resultShortcuts = 'ok'
    }
}
else {
    $resultShortcuts = 'skipped'
    $resultRetarget = 'skipped'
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
        $uninstallString = '"' + $powershellExe + '" -NoProfile -ExecutionPolicy RemoteSigned -File "' +
            $uninstallScript + '"'

        if ($WhatIf) {
            $resultUninstallRegistration = 'skipped'
            Write-InstallLog "[WhatIf] would register uninstall entry: $UninstallKeyPath (version $version)"
        }
        else {
            New-Item -Path $UninstallKeyPath -Force | Out-Null
            Set-ItemProperty -Path $UninstallKeyPath -Name DisplayName -Value 'Blitz NoAds'
            Set-ItemProperty -Path $UninstallKeyPath -Name DisplayVersion -Value $version
            Set-ItemProperty -Path $UninstallKeyPath -Name Publisher -Value 'supposedtobescruz'
            Set-ItemProperty -Path $UninstallKeyPath -Name InstallLocation -Value $appRoot
            Set-ItemProperty -Path $UninstallKeyPath -Name UninstallString -Value $uninstallString
            $resultUninstallRegistration = 'ok'
            Write-InstallLog "uninstall entry registered: $UninstallKeyPath (version $version)"
        }
    }
    catch {
        $resultUninstallRegistration = 'failed'
        Write-InstallLog "WARNING: uninstall registration failed: $($_.Exception.Message)"
    }
}
else {
    Write-InstallLog 'uninstall registration skipped (-SkipUninstallRegister)'
}

# --- version file (auto-update reads this first) ------------------------------
try {
    $versionForFile = '0.1.0'
    $pyprojectPathV = Join-Path $appRoot 'pyproject.toml'
    if (Test-Path -LiteralPath $pyprojectPathV) {
        $versionMatchV = [regex]::Match(
            (Get-Content -LiteralPath $pyprojectPathV -Raw),
            '(?m)^\s*version\s*=\s*"([^"]+)"')
        if ($versionMatchV.Success) {
            $versionForFile = $versionMatchV.Groups[1].Value
        }
    }
    $versionFile = if ([string]::IsNullOrWhiteSpace($VersionFilePath)) {
        Join-Path $appRoot 'version.txt'
    }
    else {
        $VersionFilePath
    }
    if ($WhatIf) {
        Write-InstallLog "[WhatIf] would write version file: $versionFile ($versionForFile)"
    }
    else {
        [System.IO.File]::WriteAllText($versionFile, $versionForFile + "`r`n", (New-Object System.Text.UTF8Encoding $false))
        Write-InstallLog "version file written: $versionFile ($versionForFile)"
    }
}
catch {
    Write-InstallLog "WARNING: version file write failed: $($_.Exception.Message)"
}

# --- IFEO debugger registration ---------------------------------------------
# The wrapper is the Image File Execution Options Debugger for Blitz.exe, so
# every launch path (shortcut, autostart, updater relaunch) is intercepted
# before the real process starts. It lives under the app root, not the Blitz
# install directory, because the NSIS updater replaces that directory wholesale.
$blitzDir = $blitzDirResolved
$wrapperDir = Join-Path $appRoot 'wrapper'
$wrapperExe = Join-Path $wrapperDir 'BlitzNoAdsWrapper.exe'
$ifeoRegistered = 0
$ifeoSkipped = 0
$ifeoWouldRegister = 0

if ($SkipIfeo) {
    $resultIfeo = 'skipped'
    Write-InstallLog 'IFEO registration skipped (-SkipIfeo)'
}
elseif (-not $blitzFound) {
    $resultIfeo = 'skipped'
    Write-InstallLog "IFEO wrapper config and registration skipped: Blitz not found at $blitzExeResolved"
}
elseif (-not (Test-Path -LiteralPath $wrapperExe)) {
    $resultIfeo = 'failed'
    Write-InstallLog "WARNING: IFEO registration skipped: wrapper missing at $wrapperExe"
}
else {
    if ([string]::IsNullOrWhiteSpace($IfeoRootPath)) {
        $ifeoRoots = @(
            'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options',
            'HKLM:\SOFTWARE\Wow6432Node\Microsoft\Windows NT\CurrentVersion\Image File Execution Options'
        )
        $isAdmin = $false
        try {
            $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
            $principal = New-Object Security.Principal.WindowsPrincipal($identity)
            $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        }
        catch {
            $isAdmin = $false
        }
    }
    else {
        # Test override: one caller-supplied parent key (e.g. HKCU) instead of
        # the two machine-wide views, so the real Blitz registrations are never
        # touched and elevation is not needed.
        $ifeoRoots = @($IfeoRootPath)
        $isAdmin = $true
    }

    try {
        if ($WhatIf) {
            $configPath = Join-Path $wrapperDir 'wrapper.config.json'
            Write-InstallLog "[WhatIf] would write IFEO wrapper config: $configPath"
            Write-InstallLog '[WhatIf] would refresh hardlink: BlitzReal.exe is refreshed by the wrapper at first launch'
        }
        else {
            New-Item -ItemType Directory -Force -Path $wrapperDir | Out-Null
            $wrapperConfig = [ordered]@{
                TargetExeName = 'Blitz.exe'
                RealExeName   = 'BlitzReal.exe'
                InstallDir    = $blitzDir
                PacUrlFile    = (Join-Path $BuildDir 'blitz-pac-url.txt')
                ProxyPortFile = (Join-Path $BuildDir 'proxy-port.txt')
            }
            $configPath = Join-Path $wrapperDir 'wrapper.config.json'
            [System.IO.File]::WriteAllText(
                $configPath,
                ($wrapperConfig | ConvertTo-Json -Compress),
                (New-Object System.Text.UTF8Encoding($false)))
            Write-InstallLog "IFEO wrapper config: $configPath"
            Write-InstallLog 'hardlink: BlitzReal.exe is refreshed by the wrapper at first launch'
        }
    }
    catch {
        $wrapperConfigFailed = $true
        Write-InstallLog "WARNING: IFEO wrapper config failed: $($_.Exception.Message)"
    }

    foreach ($root in $ifeoRoots) {
        $keyPath = Join-Path $root 'Blitz.exe'
        if (-not $isAdmin) {
            Write-InstallLog "WARNING: IFEO not registered (not elevated): $keyPath"
            $ifeoSkipped++
            continue
        }

        $existing = $null
        try {
            $existing = [string](Get-ItemProperty -LiteralPath $keyPath -Name Debugger -ErrorAction Stop).Debugger
        }
        catch {
            $existing = $null
        }
        # A Debugger value owned by another tool is never overwritten: it could
        # be a debugger the user needs, and silently replacing it would break it.
        if (-not [string]::IsNullOrEmpty($existing) -and $existing -notlike '*BlitzNoAds*') {
            Write-InstallLog "WARNING: IFEO Debugger belongs to another tool; left alone: $keyPath ($existing)"
            $ifeoSkipped++
            continue
        }

        try {
            if ($WhatIf) {
                Write-InstallLog "[WhatIf] would register IFEO: $keyPath -> $wrapperExe"
                $ifeoWouldRegister++
            }
            else {
                New-Item -Path $keyPath -Force | Out-Null
                Set-ItemProperty -LiteralPath $keyPath -Name Debugger -Value ('"' + $wrapperExe + '"')
                Write-InstallLog "IFEO registered: $keyPath -> $wrapperExe"
                $ifeoRegistered++
            }
        }
        catch {
            Write-InstallLog "WARNING: IFEO registration failed: $keyPath - $($_.Exception.Message)"
            $ifeoSkipped++
        }
    }

    if ($WhatIf) {
        if ($ifeoWouldRegister -gt 0 -and $ifeoSkipped -eq 0 -and -not $wrapperConfigFailed) {
            $resultIfeo = 'ok'
        }
        else {
            $resultIfeo = 'failed'
        }
        Write-InstallLog "[WhatIf] IFEO summary: $ifeoWouldRegister would register, $ifeoSkipped skipped"
    }
    else {
        if ($ifeoRegistered -gt 0 -and $ifeoSkipped -eq 0 -and -not $wrapperConfigFailed) {
            $resultIfeo = 'ok'
        }
        else {
            $resultIfeo = 'failed'
        }
        Write-InstallLog "IFEO summary: $ifeoRegistered registered, $ifeoSkipped skipped"
    }
}

# --- step results ------------------------------------------------------------
# Setup reads this file after the run so the GUI/console can report partial
# success honestly instead of claiming every step worked. Best effort only:
# the exit code stays 0 either way to protect the updater flow.
if (-not $WhatIf) {
    $installResult = [ordered]@{
        pac                   = $resultPac
        shortcuts             = $resultShortcuts
        ifeo                  = $resultIfeo
        uninstallRegistration = $resultUninstallRegistration
        retarget              = $resultRetarget
    }
    try {
        New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
        $installResultPath = Join-Path $BuildDir 'install-result.json'
        [System.IO.File]::WriteAllText(
            $installResultPath,
            ($installResult | ConvertTo-Json -Compress),
            (New-Object System.Text.UTF8Encoding($false)))
        Write-InstallLog "install result: $installResultPath"
    }
    catch {
        Write-InstallLog "WARNING: could not write install result: $($_.Exception.Message)"
    }
}

# --- summary -----------------------------------------------------------------
$blitzExe = $blitzExeResolved
Write-InstallLog "install directory: $appRoot"
Write-InstallLog "wiring state: $StatePath"
if ($python) {
    Write-InstallLog 'python: found'
}
else {
    Write-InstallLog 'python: missing (PAC regeneration will use make_pac.ps1)'
}
if ($blitzFound) {
    Write-InstallLog "Blitz: $blitzExe"
}
else {
    Write-InstallLog "WARNING: Blitz.exe not found at $blitzExe; install Blitz before launching."
}
if ($WhatIf) {
    Write-InstallLog 'install WhatIf complete: no changes were made'
}
else {
    Write-InstallLog 'done'
}
exit 0
