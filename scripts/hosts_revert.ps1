<#
.SYNOPSIS
    Removes the managed block from the Windows hosts file.

.DESCRIPTION
    Only lines inside a real managed block are removed: marker lines must start the line, so a
    user comment that merely contains "# BEGIN BLITZ NOADS" is left alone. A BEGIN marker with
    no END marker aborts without writing. The hosts file keeps its original encoding (UTF-8 with
    BOM, or the system ANSI codepage) and line-ending style, and a backup is taken before any
    write.

.PARAMETER Base
    Data directory used for the log file and backups. Defaults to %LOCALAPPDATA%\BlitzNoAds.

.PARAMETER HostsPath
    Hosts file to modify. Defaults to the system hosts file. Passing an explicit path is the
    only supported way to run this script without elevation (used by tests with temp files).
#>
param(
    [string]$Base = (Join-Path $env:LOCALAPPDATA 'BlitzNoAds'),
    [string]$HostsPath = ''
)

$ErrorActionPreference = 'Stop'

$begin = '# BEGIN BLITZ NOADS'
$end = '# END BLITZ NOADS'
$beginPattern = '^\s*# BEGIN BLITZ NOADS(\s|$)'
$endPattern = '^\s*# END BLITZ NOADS(\s|$)'
$defaultHostsPath = Join-Path $env:windir 'System32\drivers\etc\hosts'
$log = Join-Path $Base 'hosts-revert.log'

if ([string]::IsNullOrWhiteSpace($HostsPath)) {
    $HostsPath = $defaultHostsPath
}

# RunAsAdministrator was removed so tests can target a temp file. Any invocation that does not
# pass -HostsPath explicitly means "touch the real system file" and still needs elevation.
if (-not $PSBoundParameters.ContainsKey('HostsPath')) {
    $currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal -ArgumentList $currentIdentity
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Administrator rights are required to modify the system hosts file. Re-run this script from an elevated PowerShell, or pass -HostsPath to target a temporary file.'
    }
}

function Get-HostsFileData {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Hosts file not found: $Path"
    }

    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
    if ($hasBom) {
        $encoding = [System.Text.UTF8Encoding]::new($true)
        $text = $encoding.GetString($bytes, 3, $bytes.Length - 3)
    }
    elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
        $encoding = [System.Text.Encoding]::Unicode
        $text = $encoding.GetString($bytes, 2, $bytes.Length - 2)
    }
    elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) {
        $encoding = [System.Text.Encoding]::BigEndianUnicode
        $text = $encoding.GetString($bytes, 2, $bytes.Length - 2)
    }
    else {
        $encoding = [System.Text.Encoding]::Default
        $text = $encoding.GetString($bytes)
    }

    $newLine = "`r`n"
    $firstBreak = [regex]::Match($text, "\r\n|\n|\r")
    if ($firstBreak.Success -and $firstBreak.Value -eq "`n") {
        $newLine = "`n"
    }

    $lines = New-Object System.Collections.Generic.List[string]
    $rawLines = New-Object System.Collections.Generic.List[string]
    $pos = 0
    while ($pos -lt $text.Length) {
        $nextBreak = $text.IndexOfAny([char[]]@([char]13, [char]10), $pos)
        if ($nextBreak -lt 0) {
            $rawLines.Add($text.Substring($pos))
            $pos = $text.Length
            break
        }
        $end = $nextBreak + 1
        if ($text[$nextBreak] -eq [char]13 -and $end -lt $text.Length -and $text[$end] -eq [char]10) {
            $end++
        }
        $rawLines.Add($text.Substring($pos, $end - $pos))
        $pos = $end
    }
    foreach ($rawLine in $rawLines) {
        $lines.Add(($rawLine -replace '(\r\n|\r|\n)$', ''))
    }

    return [pscustomobject]@{
        Lines    = $lines
        RawLines = $rawLines
        Encoding = $encoding
        NewLine  = $newLine
    }
}

function Set-HostsFileContent {
    param(
        [string]$Path,
        $Lines,
        $Encoding
    )

    # Entries carry their own terminators verbatim (or none at EOF), so the
    # write is a plain concatenation: mixed endings and a missing final
    # newline survive untouched.
    $text = [string]::Concat([string[]]$Lines)
    # Atomic write: stage beside the target, then replace/move over it in one
    # filesystem operation so an interrupted write never truncates hosts.
    $fullPath = [System.IO.Path]::GetFullPath($Path)
    $dir = [System.IO.Path]::GetDirectoryName($fullPath)
    $tempPath = Join-Path $dir ('.' + [System.IO.Path]::GetFileName($fullPath) + '.' +
        $PID + '.' + [guid]::NewGuid().ToString('N') + '.tmp')
    $replaceBackup = $tempPath + '.bak'
    try {
        [System.IO.File]::WriteAllText($tempPath, $text, $Encoding)
        if ([System.IO.File]::Exists($fullPath)) {
            # File.Replace needs a real backup path from PowerShell ($null fails
            # binding); it is deleted below, leaving the replaced target only.
            [System.IO.File]::Replace($tempPath, $fullPath, $replaceBackup)
            Remove-Item -LiteralPath $replaceBackup -Force -ErrorAction SilentlyContinue
        }
        else {
            [System.IO.File]::Move($tempPath, $fullPath)
        }
    }
    catch {
        if (Test-Path -LiteralPath $tempPath) {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
        throw
    }
}

function New-HostsBackup {
    param(
        [string]$Path,
        [string]$Base
    )

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $destination = Join-Path $Base "hosts-backup-$stamp-$suffix.txt"
    # Copy with overwrite disabled: the guid suffix makes collisions practically impossible,
    # and a collision should fail loudly instead of clobbering an older backup.
    [System.IO.File]::Copy($Path, $destination, $false)
    return $destination
}

function Remove-OldHostsBackup {
    param(
        [string]$Base,
        [int]$Keep = 5
    )

    # Keep only the newest backups; pruning is best-effort after a successful
    # new backup + write and must never fail the operation itself.
    try {
        $items = @(Get-ChildItem -LiteralPath $Base -Filter 'hosts-backup-*.txt' -File -ErrorAction SilentlyContinue |
            Sort-Object -Property @{ Expression = 'LastWriteTime'; Descending = $true }, @{ Expression = 'Name'; Descending = $true })
        if ($items.Count -le $Keep) { return }
        foreach ($item in $items[$Keep..($items.Count - 1)]) {
            Remove-Item -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue
        }
    }
    catch {
        Write-Verbose "Could not prune hosts backups in $Base : $($_.Exception.Message)"
    }
}

try {
    $hosts = Get-HostsFileData -Path $HostsPath

    # Anchor markers to the start of a line; substring matches inside user comments are data.
    $kept = New-Object System.Collections.Generic.List[string]
    $inBlock = $false
    $blockFound = $false
    foreach ($rawLine in $hosts.RawLines) {
        $line = $rawLine -replace '(\r\n|\r|\n)$', ''
        if (-not $inBlock -and $line -match $beginPattern) {
            $inBlock = $true
            $blockFound = $true
            continue
        }
        if ($inBlock) {
            if ($line -match $endPattern) {
                $inBlock = $false
            }
            continue
        }
        $kept.Add($rawLine)
    }
    if ($inBlock) {
        throw "Managed block marker '$begin' has no matching '$end'; aborted without changing $HostsPath."
    }

    if (-not $blockFound) {
        New-Item -ItemType Directory -Force -Path $Base | Out-Null
        'OK no managed block found' | Set-Content -LiteralPath $log -Encoding UTF8
        Write-Host 'no managed block found'
        exit 0
    }

    New-Item -ItemType Directory -Force -Path $Base | Out-Null
    $backup = New-HostsBackup -Path $HostsPath -Base $Base

    Set-HostsFileContent -Path $HostsPath -Lines $kept -Encoding $hosts.Encoding
    Remove-OldHostsBackup -Base $Base -Keep 5

    $isSystemHosts = $false
try { $isSystemHosts = ([System.IO.Path]::GetFullPath($HostsPath) -ieq [System.IO.Path]::GetFullPath($defaultHostsPath)) } catch { $isSystemHosts = ($HostsPath -eq $defaultHostsPath) }
if ($isSystemHosts) {
        ipconfig /flushdns | Out-Null
    }

    "OK reverted $(Get-Date -Format 'yyyy-MM-dd HH:mm') backup=$backup" |
        Set-Content -LiteralPath $log -Encoding UTF8
    Write-Host 'Hosts block removed.'
}
catch {
    $message = "ERROR: $($_.Exception.Message)"
    try {
        New-Item -ItemType Directory -Force -Path $Base | Out-Null
        Set-Content -LiteralPath $log -Value $message -Encoding UTF8
    }
    catch {
        # Logging must never mask the original failure.
        Write-Verbose "Could not write $log : $($_.Exception.Message)"
    }
    Write-Error $message -ErrorAction Continue
    exit 1
}
