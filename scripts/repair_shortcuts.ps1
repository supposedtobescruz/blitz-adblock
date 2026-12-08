# Silently checks the Blitz launchers and restores the launcher wiring when a
# Blitz update rewrote them. Scans the same directories as retarget_shortcuts.ps1
# and records first-seen originals in build\wiring-state.json.
# Exit code is always 0 unless an unexpected error occurs.
param(
    [string]$Base = $PSScriptRoot,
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

function Repair-Shortcut([string]$Path, [string]$StateFile) {
    if (-not (Test-Path $Path)) { return }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    if ($shortcut.TargetPath -like '*Blitz.exe' -and $shortcut.Arguments -notlike '*launch_noads.ps1*') {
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
    }
}

foreach ($dir in $ShortcutDirs) {
    if (-not (Test-Path $dir)) { continue }
    Get-ChildItem $dir -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        Repair-Shortcut -Path $_.FullName -StateFile $StatePath
    }
}

$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$properties = Get-ItemProperty -Path $runKey
if ($properties) {
    foreach ($property in $properties.PSObject.Properties) {
        if ($property.Name -like 'PS*') { continue }
        $value = [string]$property.Value
        if ($value -notlike '*Blitz.exe*') { continue }
        if ($value -like '*launch_noads.ps1*') { continue }
        $extra = ''
        if ($value -match '--autostart') { $extra = ' -BlitzArgs "--autostart"' }
        Save-WiringRunValue -StatePath $StatePath -Name $property.Name -Value $value
        Set-ItemProperty -Path $runKey -Name $property.Name -Value ('"' + $powershell + '" ' + $launchArgs + $extra)
        Write-Host "repaired Run value: $($property.Name)"
    }
}

exit 0
