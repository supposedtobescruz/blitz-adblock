# Shared wiring state helpers for retarget_shortcuts.ps1, repair_shortcuts.ps1
# and uninstall.ps1. Dot-source this file; it does not execute anything itself.
#
# The state records the first original target of every shortcut and Run value
# that was retargeted through launch_noads.ps1. First-seen values win so repeated
# retarget/repair runs never overwrite an original with launcher values.
#
# Every save reloads the state while holding an exclusive lock file and merges
# first-seen entries before the atomic replace, so parallel writers cannot lose
# each other's records. A corrupt state file is reported and thrown instead of
# being silently replaced, so callers can skip the affected item.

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
            # An empty file carries no recorded originals; treat it like a
            # missing state file instead of a parse failure.
            return (New-WiringState)
        }
        $parsed = ConvertFrom-Json -InputObject $raw -ErrorAction Stop
        if ($null -eq $parsed -or $parsed -isnot [pscustomobject]) {
            throw "wiring state top-level JSON is not an object: $Path"
        }
        foreach ($field in @('shortcuts', 'runValues')) {
            $prop = $parsed.PSObject.Properties[$field]
            if ($null -ne $prop -and $null -ne $prop.Value -and
                $prop.Value -isnot [array] -and $prop.Value -isnot [pscustomobject]) {
                throw "wiring state field '$field' has wrong type: $Path"
            }
        }
        return [pscustomobject]@{
            version   = 1
            shortcuts = @($parsed.shortcuts)
            runValues = @($parsed.runValues)
        }
    }
    catch {
        Write-Warning "wiring state is corrupt: $Path - $($_.Exception.Message)"
        throw "wiring state is corrupt: $Path"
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

function Open-WiringStateLock {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath
    )
    $dir = Split-Path -Parent $StatePath
    if (-not [string]::IsNullOrWhiteSpace($dir) -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $lockPath = $StatePath + '.lock'
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            $stream = [IO.File]::Open(
                $lockPath,
                [IO.FileMode]::OpenOrCreate,
                [IO.FileAccess]::ReadWrite,
                [IO.FileShare]::None
            )
            return [pscustomobject]@{
                Path   = $lockPath
                Stream = $stream
            }
        }
        catch {
            Start-Sleep -Milliseconds 100
        }
    }
    throw "state lock timeout: $lockPath"
}

function Close-WiringStateLock {
    param(
        $Lock
    )
    if ($null -eq $Lock) { return }
    $stream = $Lock.Stream
    if ($null -ne $stream) {
        try { $stream.Dispose() }
        catch { Write-Verbose "lock dispose failed: $($_.Exception.Message)" }
    }
    # The lock file is deliberately left in place: deleting it here would let
    # a waiter create a fresh lock file in the dispose-to-delete window,
    # breaking mutual exclusion. An empty .lock file is harmless; the next
    # OpenOrCreate reuses it.
}

function Write-WiringStateFile {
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
    # Unique per process and save: a shared fixed .tmp would let parallel
    # writers clobber each other's temp file before the atomic replace.
    $suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $tempPath = $StatePath + '.tmp-' + $PID + '-' + $suffix
    try {
        $json = $State | ConvertTo-Json -Depth 6
        Set-Content -LiteralPath $tempPath -Value $json -Encoding UTF8 -Force -ErrorAction Stop
        Move-Item -LiteralPath $tempPath -Destination $StatePath -Force -ErrorAction Stop
    }
    finally {
        if (Test-Path -LiteralPath $tempPath) {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Save-WiringState {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath,
        $State
    )
    $lock = Open-WiringStateLock -StatePath $StatePath
    try {
        Write-WiringStateFile -StatePath $StatePath -State $State
    }
    finally {
        Close-WiringStateLock -Lock $lock
    }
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
    $lock = Open-WiringStateLock -StatePath $StatePath
    try {
        # Reload inside the lock so a concurrent writer's entry is merged
        # rather than overwritten.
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
        Write-WiringStateFile -StatePath $StatePath -State $state
    }
    finally {
        Close-WiringStateLock -Lock $lock
    }
}

function Save-WiringRunValue {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StatePath,
        [Parameter(Mandatory = $true)]
        [string]$Name,
        [string]$Value = ''
    )
    $lock = Open-WiringStateLock -StatePath $StatePath
    try {
        # Reload inside the lock so a concurrent writer's entry is merged
        # rather than overwritten.
        $state = Load-WiringState -Path $StatePath
        if (Test-WiringRunValueSaved -State $state -Name $Name) {
            return
        }
        $entry = [pscustomobject]@{
            name  = $Name
            value = $Value
        }
        $state.runValues = @($state.runValues) + $entry
        Write-WiringStateFile -StatePath $StatePath -State $state
    }
    finally {
        Close-WiringStateLock -Lock $lock
    }
}
