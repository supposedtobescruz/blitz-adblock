# Silently checks the Blitz launchers and restores the launcher wiring when a
# Blitz update rewrote them. Scans the same directories as retarget_shortcuts.ps1
# and records first-seen originals in build\wiring-state.json.
#
# Each shortcut and Run value is handled independently: state-save and Save()
# failures leave that item untouched and are printed as FAILED lines. Repair is
# a best-effort background safety, so the exit code stays 0.
param(
    [string]$Base = $PSScriptRoot,
    [switch]$SkipAutostart,
    [string[]]$ShortcutDirs = @(),
    [string]$StatePath = ''
)

$ErrorActionPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot 'wiring_state.ps1')
if (-not $ShortcutDirs) {
    $ShortcutDirs = Get-WiringShortcutDirs
}
if ([string]::IsNullOrWhiteSpace($StatePath)) {
    $StatePath = Get-WiringStatePath -Base $Base
}

$launcher = Join-Path $Base 'launch_noads.ps1'
if (-not (Test-Path $launcher)) { exit 0 }

$blitzExe = Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$launchArgs = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $launcher + '"'

$repaired = 0
$failures = 0

function Repair-Shortcut([string]$Path, [string]$StateFile) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    # Local strict mode for the critical section: a swallowed state-save or
    # Save() error must not be mistaken for a successful repair.
    $ErrorActionPreference = 'Stop'
    try {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($Path)
        if ($shortcut.TargetPath -like '*Blitz.exe' -and $shortcut.Arguments -notlike '*launch_noads.ps1*') {
            # Records the original first; if this fails the shortcut is left
            # untouched so a later run can still capture the true original.
            Save-WiringShortcut -StatePath $StateFile -Path $Path `
                -TargetPath ([string]$shortcut.TargetPath) `
                -Arguments ([string]$shortcut.Arguments) `
                -WorkingDirectory ([string]$shortcut.WorkingDirectory) `
                -IconLocation ([string]$shortcut.IconLocation) `
                -Description ([string]$shortcut.Description)
            $shortcut.TargetPath = $powershell
            $shortcut.Arguments = $launchArgs
            $shortcut.WorkingDirectory = Split-Path $blitzExe -Parent
            if (Test-Path $blitzExe) { $shortcut.IconLocation = "$blitzExe,0" }
            $shortcut.Description = 'Blitz with ad domains routed to a dead proxy (Blitz process only)'
            $shortcut.Save()
            Write-Host "repaired: $Path"
            $script:repaired++
        }
    }
    catch {
        $script:failures++
        Write-Host "FAILED: $Path - $($_.Exception.Message)"
    }
}

foreach ($dir in $ShortcutDirs) {
    if (-not (Test-Path $dir)) { continue }
    Get-ChildItem $dir -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        Repair-Shortcut -Path $_.FullName -StateFile $StatePath
    }
}

if (-not $SkipAutostart) {
    $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $properties = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    if ($properties) {
        foreach ($property in $properties.PSObject.Properties) {
            try {
                if ($property.Name -like 'PS*') { continue }
                $value = [string]$property.Value
                if ($value -notlike '*Blitz.exe*') { continue }
                if ($value -like '*launch_noads.ps1*') { continue }
                $extra = ''
                if ($value -match '--autostart') { $extra = ' -BlitzArgs "--autostart"' }
                Save-WiringRunValue -StatePath $StatePath -Name $property.Name -Value $value
                Set-ItemProperty -Path $runKey -Name $property.Name -Value ('"' + $powershell + '" ' + $launchArgs + $extra) -ErrorAction Stop
                Write-Host "repaired Run value: $($property.Name)"
                $script:repaired++
            }
            catch {
                $script:failures++
                Write-Host "FAILED: Run value $($property.Name) - $($_.Exception.Message)"
            }
        }
    }
}

Write-Host "done: $repaired repair(s), $failures failure(s)"
exit 0
