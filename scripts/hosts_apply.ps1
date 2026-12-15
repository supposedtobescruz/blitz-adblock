<#
.SYNOPSIS
    Applies a system-wide DNS block for Blitz ad/tracker domains via the Windows hosts file.

.DESCRIPTION
    Reads domains.txt, removes a previous managed block (if present), writes a new one between
    marker lines, then flushes the DNS cache. A timestamped backup of the hosts file is created
    next to this script's data directory.

    The hosts file is read and written back with its original encoding (UTF-8 with BOM, or the
    system ANSI codepage) and its original line-ending style, so comments and entries containing
    non-ASCII characters survive the round trip. Marker lines are only recognised when they
    start the line; a managed block with a BEGIN marker but no END marker aborts before any
    write, leaving the file untouched.

.PARAMETER Base
    Data directory. Defaults to %LOCALAPPDATA%\BlitzNoAds.

.PARAMETER DomainsFile
    Domain list. Defaults to ..\domains.txt relative to this script.

.PARAMETER HostsPath
    Hosts file to modify. Defaults to the system hosts file. Passing an explicit path is the
    only supported way to run this script without elevation (used by tests with temp files).
#>
param(
    [string]$Base = (Join-Path $env:LOCALAPPDATA 'BlitzNoAds'),
    [string]$DomainsFile = (Join-Path $PSScriptRoot '..\domains.txt'),
    [string]$HostsPath = ''
)

$ErrorActionPreference = 'Stop'

$begin = '# BEGIN BLITZ NOADS'
$end = '# END BLITZ NOADS'
$beginPattern = '^\s*# BEGIN BLITZ NOADS(\s|$)'
$endPattern = '^\s*# END BLITZ NOADS(\s|$)'
$defaultHostsPath = Join-Path $env:windir 'System32\drivers\etc\hosts'
$log = Join-Path $Base 'hosts-apply.log'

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

function Test-DomainEntry {
    param([string]$Name)

    if ([string]::IsNullOrWhiteSpace($Name)) {
        return $false
    }
    if ($Name.Length -gt 253) {
        return $false
    }
    $parsedAddress = $null
    [void][System.Net.IPAddress]::TryParse($Name, [ref]$parsedAddress)
    if ($null -ne $parsedAddress) {
        return $false
    }
    if ($Name -ieq 'localhost') {
        return $false
    }
    foreach ($label in $Name.Split('.')) {
        if ($label.Length -eq 0 -or $label.Length -gt 63) {
            return $false
        }
        if ($label -notmatch '^[a-z0-9_-]+$') {
            return $false
        }
    }
    return $true
}

try {
    $hosts = Get-HostsFileData -Path $HostsPath

    # Anchor markers to the start of a line; substring matches inside user comments are data.
    $kept = New-Object System.Collections.Generic.List[string]
    $inBlock = $false
    foreach ($rawLine in $hosts.RawLines) {
        $line = $rawLine -replace '(\r\n|\r|\n)$', ''
        if (-not $inBlock -and $line -match $beginPattern) {
            $inBlock = $true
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

    $validDomains = New-Object System.Collections.Generic.List[string]
    $seenDomains = New-Object System.Collections.Generic.HashSet[string]
    $skipped = 0
    foreach ($raw in (Get-Content -LiteralPath $DomainsFile)) {
        $domain = $raw.Trim().ToLowerInvariant()
        if ($domain -eq '' -or $domain.StartsWith('#')) {
            continue
        }
        if ($domain.EndsWith('.')) {
            $domain = $domain.Substring(0, $domain.Length - 1)
        }
        if (-not (Test-DomainEntry -Name $domain)) {
            $skipped++
            Write-Warning "Skipping invalid domain entry: $domain"
            continue
        }
        if ($seenDomains.Add($domain)) {
            $validDomains.Add($domain)
        }
    }

    if ($validDomains.Count -eq 0) {
        throw "No valid domains remain in $DomainsFile; aborted without changing $HostsPath."
    }

    New-Item -ItemType Directory -Force -Path $Base | Out-Null
    $backup = New-HostsBackup -Path $HostsPath -Base $Base

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($line in $kept) {
        $out.Add($line)
    }
    if ($out.Count -gt 0 -and $out[$out.Count - 1] -notmatch '(\r|\n)$') {
        $out[$out.Count - 1] = $out[$out.Count - 1] + $hosts.NewLine
    }
    $out.Add("$begin - Blitz ad/tracker block - $(Get-Date -Format 'yyyy-MM-dd HH:mm')" + $hosts.NewLine)
    foreach ($domain in $validDomains) {
        $out.Add('0.0.0.0 ' + $domain + $hosts.NewLine)
        # Legacy behaviour added a www. variant for every entry. Keep that for real
        # multi-label names only, and never double it for entries that already start
        # with www.
        $labels = $domain.Split('.')
        if ($labels.Count -ge 2 -and $labels[0] -ne 'www') {
            $out.Add('0.0.0.0 www.' + $domain + $hosts.NewLine)
        }
    }
    $out.Add($end + $hosts.NewLine)

    Set-HostsFileContent -Path $HostsPath -Lines $out -Encoding $hosts.Encoding
    Remove-OldHostsBackup -Base $Base -Keep 5

    $isSystemHosts = $false
try { $isSystemHosts = ([System.IO.Path]::GetFullPath($HostsPath) -ieq [System.IO.Path]::GetFullPath($defaultHostsPath)) } catch { $isSystemHosts = ($HostsPath -eq $defaultHostsPath) }
if ($isSystemHosts) {
        ipconfig /flushdns | Out-Null
    }

    $count = 0
    foreach ($line in $out) {
        if ($line -match '^0\.0\.0\.0\s') {
            $count++
        }
    }
    "OK $stamp entries=$count domains=$($validDomains.Count) skipped=$skipped backup=$backup" |
        Set-Content -LiteralPath $log -Encoding UTF8
    Write-Host "Blocked $($validDomains.Count) domains ($count hosts entries, $skipped skipped)."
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
