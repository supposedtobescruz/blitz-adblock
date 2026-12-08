# Shared wiring state helpers for retarget_shortcuts.ps1, repair_shortcuts.ps1
# and uninstall.ps1. Dot-source this file; it does not execute anything itself.
#
# The state records the first original target of every shortcut and Run value
# that was retargeted through launch_noads.ps1. First-seen values win so repeated
# retarget/repair runs never overwrite an original with launcher values.

[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseApprovedVerbs', '', Justification = 'Load-WiringState is part of the wiring state contract used by sibling scripts.')]
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseSingularNouns', '', Justification = 'Get-WiringShortcutDirs returns a list of directories by design.')]
param()

function Get-WiringShortcutDirs {
    $dirs = @(
        [Environment]::GetFolderPath('Desktop'),
        [Environment]::GetFolderPath('Programs'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
        (Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'),
        (Join-Path $env:PROGRAMDATA 'Microsoft\Windows\Start Menu\Programs'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'),
        (Join-Path $env:PROGRAMDATA 'Microsoft\Windows\Start Menu\Programs\StartUp')
    )
    return @($dirs | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) } | Select-Object -Unique)
}

function Get-WiringStatePath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Base
    )
    $buildDir = Join-Path $Base '..\build'
    return (Join-Path $buildDir 'wiring-state.json')
}

function New-WiringState {
    return [pscustomobject]@{
        version   = 1
        shortcuts = @()
        runValues = @()
    }
}

function Load-WiringState {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )
    if (-not (Test-Path -LiteralPath $Path)) {
        return (New-WiringState)
    }
    try {
        $raw = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
        if ([string]::IsNullOrWhiteSpace($raw)) {
            return (New-WiringState)
        }
        $parsed = ConvertFrom-Json -InputObject $raw -ErrorAction Stop
        if ($null -eq $parsed) {
            return (New-WiringState)
        }
        return [pscustomobject]@{
            version   = 1
            shortcuts = @($parsed.shortcuts)
            runValues = @($parsed.runValues)
        }
    }
    catch {
        return (New-WiringState)
    }
}

function Test-WiringShortcutSaved {
    param(
        $State,
        [string]$Path
    )
    foreach ($entry in @($State.shortcuts)) {
        if ($null -ne $entry -and ([string]$entry.path) -eq $Path) {
            return $true
        }
    }
    return $false
}

function Test-WiringRunValueSaved {
    param(
        $State,
        [string]$Name
    )
    foreach ($entry in @($State.runValues)) {
        if ($null -ne $entry -and ([string]$entry.name) -eq $Name) {
            return $true
        }
    }
    return $false
}

function Save-WiringState {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath,
        $State
    )
    if ($null -eq $State) {
        $State = New-WiringState
    }
    $dir = Split-Path -Parent $StatePath
    if (-not [string]::IsNullOrWhiteSpace($dir) -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $tempPath = $StatePath + '.tmp'
    $json = $State | ConvertTo-Json -Depth 6
    Set-Content -LiteralPath $tempPath -Value $json -Encoding UTF8 -Force
    Move-Item -LiteralPath $tempPath -Destination $StatePath -Force
}

function Save-WiringShortcut {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath,
        [Parameter(Mandatory = $true)]
        [string]$Path,
        [string]$TargetPath = '',
        [string]$Arguments = '',
        [string]$WorkingDirectory = '',
        [string]$IconLocation = '',
        [string]$Description = ''
    )
    $state = Load-WiringState -Path $StatePath
    if (Test-WiringShortcutSaved -State $state -Path $Path) {
        return
    }
    $entry = [pscustomobject]@{
        path             = $Path
        targetPath       = $TargetPath
        arguments        = $Arguments
        workingDirectory = $WorkingDirectory
        iconLocation     = $IconLocation
        description      = $Description
    }
    $state.shortcuts = @($state.shortcuts) + $entry
    Save-WiringState -StatePath $StatePath -State $state
}

function Save-WiringRunValue {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath,
        [Parameter(Mandatory = $true)]
        [string]$Name,
        [string]$Value = ''
    )
    $state = Load-WiringState -Path $StatePath
    if (Test-WiringRunValueSaved -State $state -Name $Name) {
        return
    }
    $entry = [pscustomobject]@{
        name  = $Name
        value = $Value
    }
    $state.runValues = @($state.runValues) + $entry
    Save-WiringState -StatePath $StatePath -State $state
}
