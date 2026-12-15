# PowerShell port of scripts/make_pac.py.
#
# Byte-for-byte parity for all three outputs is the acceptance criterion
# (tests/test_make_pac_ps_parity.py). Keep the algorithms in lockstep with the
# Python version: first-seen dedupe, lowercase, trailing-dot strip, label
# validation, Public Suffix List rejection, registrable-domain (eTLD+1)
# collapsing with implicit "*" and exception rules, ordinal sort, Python
# re.escape-compatible alternation, and urllib.parse.quote-compatible
# percent-encoding.
#
# Newlines: Python opens the outputs in text mode, so "\n" becomes the platform
# newline (CRLF on Windows). The same translation happens here at write time.

param(
    [string]$Domains = (Join-Path $PSScriptRoot '..\domains.txt'),
    [string]$Out = (Join-Path $PSScriptRoot '..\build')
)

$ErrorActionPreference = 'Stop'

$BlockProxy = 'PROXY 127.0.0.1:10009'
$PslPath = Join-Path $PSScriptRoot '..\data\public_suffix_list.dat'
$DataUrlPrefix = 'data:application/x-ns-proxy-autoconfig,'

function ConvertTo-IdnaHost([string]$Value) {
    # Mirror make_pac.py _idna_encode_host: IDNA-encode each label, keep the
    # original label on error.
    $idn = New-Object System.Globalization.IdnMapping
    $encoded = @()
    foreach ($label in $Value.Split('.')) {
        try {
            $encoded += $idn.GetAscii($label)
        }
        catch {
            $encoded += $label.ToLowerInvariant()
        }
    }
    return ($encoded -join '.')
}

function Read-PslRuleSet([string]$Path) {
    $exact = New-Object 'System.Collections.Generic.HashSet[string]'
    $wildcard = New-Object 'System.Collections.Generic.HashSet[string]'
    $exception = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($raw in [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith('//')) { continue }
        $rule = ($line -split '\s+')[0].ToLowerInvariant()
        if ($rule.StartsWith('!')) {
            [void]$exception.Add((ConvertTo-IdnaHost $rule.Substring(1)))
        }
        elseif ($rule.StartsWith('*.')) {
            [void]$wildcard.Add((ConvertTo-IdnaHost $rule.Substring(2)))
        }
        else {
            [void]$exact.Add((ConvertTo-IdnaHost $rule))
        }
    }
    return @{ Exact = $exact; Wildcard = $wildcard; Exception = $exception }
}

function ConvertTo-Host([string]$Value) {
    $hostName = $Value.Trim().ToLowerInvariant()
    if ($hostName.EndsWith('.')) { $hostName = $hostName.Substring(0, $hostName.Length - 1) }
    return $hostName
}

function Test-StrictIpv4Literal([string]$Value) {
    # Mirror Python ipaddress.IPv4Address: exactly four decimal octets,
    # 0-255, no leading zeros unless the octet is a single 0. Loose forms
    # .NET TryParse accepts (1.2.3, 010.0.0.1, 0x7f.0.0.1) are not IP
    # literals here and fall through to label validation as domains.
    $parts = $Value.Split('.')
    if ($parts.Length -ne 4) { return $false }
    foreach ($part in $parts) {
        if ($part -cnotmatch '^(0|[1-9][0-9]*)$') { return $false }
        if ([int]$part -gt 255) { return $false }
    }
    return $true
}

function Test-IpLiteral([string]$Value) {
    if ($Value.StartsWith('[') -and $Value.EndsWith(']') -and $Value.Length -gt 2) {
        $inner = $Value.Substring(1, $Value.Length - 2)
        if (Test-StrictIpv4Literal $inner) { return $true }
        $ipParsed = $null
        return [System.Net.IPAddress]::TryParse($inner, [ref]$ipParsed)
    }
    return (Test-StrictIpv4Literal $Value)
}

function Assert-ValidHost([string]$HostName) {
    if (-not $HostName) { throw 'empty hostname' }
    if ($HostName.Length -gt 253) { throw "hostname too long: $HostName" }
    if (Test-IpLiteral $HostName) {
        throw "IP literal in domain list: $HostName"
    }
    foreach ($label in $HostName.Split('.')) {
        if (-not $label) { throw "empty label in hostname: $HostName" }
        if ($label.Length -gt 63) { throw "label too long in hostname: $HostName" }
        if ($label -cnotmatch '^[a-z0-9_-]+$') {
            throw "invalid character in hostname: $HostName"
        }
    }
}

function Get-PublicSuffixLength([string[]]$Labels, $Rules) {
    # Verbatim mirror of make_pac.py _public_suffix_length: the prevailing rule
    # is the LONGEST match among exact/wildcard/exception rules (ties go to the
    # exception); an exception winner drops its leftmost label. Never return
    # early on an exception: a longer exact match elsewhere must still win.
    $count = $Labels.Length
    $best = 0
    $bestIsException = $false
    for ($i = 0; $i -lt $count; $i++) {
        $candidate = ($Labels[$i..($count - 1)] -join '.')
        $length = $count - $i
        if ($Rules.Exception.Contains($candidate)) {
            if ($length -gt $best -or ($length -eq $best -and -not $bestIsException)) {
                $best = $length
                $bestIsException = $true
            }
        }
        if ($Rules.Exact.Contains($candidate)) {
            if ($length -gt $best -or ($length -eq $best -and -not $bestIsException)) {
                $best = $length
                $bestIsException = $false
            }
        }
    }
    for ($i = 0; $i -lt ($count - 1); $i++) {
        $tail = ($Labels[($i + 1)..($count - 1)] -join '.')
        if ($Rules.Wildcard.Contains($tail)) {
            $length = $count - $i
            if ($length -gt $best -or ($length -eq $best -and -not $bestIsException)) {
                $best = $length
                $bestIsException = $false
            }
        }
    }
    if ($best -eq 0) { return 1 }
    if ($bestIsException) { return $best - 1 }
    return $best
}

function Test-PublicSuffix([string]$HostName, $Rules) {
    $hostName = ConvertTo-Host $HostName
    Assert-ValidHost $hostName
    $labels = $hostName.Split('.')
    return ($labels.Length -le (Get-PublicSuffixLength $labels $Rules))
}

function Get-RegistrableDomain([string]$HostName, $Rules) {
    $hostName = ConvertTo-Host $HostName
    Assert-ValidHost $hostName
    $labels = $hostName.Split('.')
    $suffixLength = Get-PublicSuffixLength $labels $Rules
    if ($labels.Length -le $suffixLength) { return $hostName }
    return ($labels[($labels.Length - $suffixLength - 1)..($labels.Length - 1)] -join '.')
}

function Read-DomainList([string]$Path, $Rules) {
    $seen = New-Object 'System.Collections.Generic.HashSet[string]'
    $domains = New-Object 'System.Collections.Generic.List[string]'
    foreach ($line in [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)) {
        $raw = $line.Trim()
        if (-not $raw -or $raw.StartsWith('#')) { continue }
        $domain = ConvertTo-Host $raw
        Assert-ValidHost $domain
        if (Test-PublicSuffix $domain $Rules) {
            throw "public suffix in domain list: $domain"
        }
        if ($seen.Add($domain)) { [void]$domains.Add($domain) }
    }
    return $domains
}

function Get-BaseDomainList([string[]]$DomainList, $Rules) {
    $bases = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($domain in $DomainList) {
        [void]$bases.Add((Get-RegistrableDomain $domain $Rules))
    }
    $sorted = [string[]]@($bases)
    [System.Array]::Sort($sorted, [System.StringComparer]::Ordinal)
    return , $sorted
}

function ConvertTo-RegexEscaped([string]$Value) {
    # Mirrors Python's re.escape (_special_chars_map): prefix backslash to
    # ()[]{}?*+-|^$\.&~# and to whitespace characters.
    $special = '()[]{}?*+-|^$\.&~# '
    $builder = New-Object System.Text.StringBuilder
    foreach ($ch in $Value.ToCharArray()) {
        if ($special.IndexOf($ch) -ge 0 -or [char]::IsWhiteSpace($ch)) {
            [void]$builder.Append([char]92)
        }
        [void]$builder.Append($ch)
    }
    return $builder.ToString()
}

function New-FullPac([string[]]$DomainList) {
    $entries = @($DomainList | ForEach-Object { '"' + $_ + '"' })
    $arrayText = $entries -join (",`n  ")
    $text = '// Blitz ad block - only effective when passed via --proxy-pac-url' + "`n"
    $text += 'var BLOCKED = [' + "`n" + '  ' + $arrayText + "`n" + '];' + "`n"
    $text += 'function FindProxyForURL(url, host) {' + "`n"
    $text += '  host = host.toLowerCase().replace(/\.$/, "");' + "`n"
    $text += '  for (var i = 0; i < BLOCKED.length; i++) {' + "`n"
    $text += '    var d = BLOCKED[i];' + "`n"
    $text += '    if (host === d || host.slice(-(d.length + 1)) === "." + d) {' + "`n"
    $text += '      return "' + $BlockProxy + '";' + "`n"
    $text += '    }' + "`n"
    $text += '  }' + "`n"
    $text += '  return "DIRECT";' + "`n"
    $text += '}' + "`n"
    return $text
}

function New-CompactPac([string[]]$DomainList, $Rules) {
    $bases = Get-BaseDomainList $DomainList $Rules
    $alternation = @($bases | ForEach-Object { ConvertTo-RegexEscaped $_ }) -join '|'
    return (
        'function FindProxyForURL(u,h){h=h.toLowerCase().replace(/\.$/,"");' +
        'return/(^|\.)(' + $alternation + ')$/.test(h)?"' + $BlockProxy + '":"DIRECT"}'
    )
}

function ConvertTo-DataUrl([string]$Pac) {
    # urllib.parse.quote(safe="-._~!$&'()*+,;=:@/?"), UTF-8, uppercase %XX.
    $safe = '-._~!$&''()*+,;=:@/?'
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($Pac)
    $builder = New-Object System.Text.StringBuilder
    foreach ($b in $bytes) {
        $isAlnum = (($b -ge 48 -and $b -le 57) -or
            ($b -ge 65 -and $b -le 90) -or
            ($b -ge 97 -and $b -le 122))
        if ($isAlnum -or $safe.IndexOf([char]$b) -ge 0) {
            [void]$builder.Append([char]$b)
        }
        else {
            [void]$builder.Append(('%' + ('{0:X2}' -f $b)))
        }
    }
    return $DataUrlPrefix + $builder.ToString()
}

try {
    $rules = Read-PslRuleSet $PslPath
    $domainList = @(Read-DomainList $Domains $rules)
}
catch {
    [Console]::Error.WriteLine("ERROR: $($_.Exception.Message)")
    exit 1
}

if ($domainList.Length -eq 0) {
    [Console]::Error.WriteLine("no domains in $Domains")
    exit 1
}

[void][System.IO.Directory]::CreateDirectory($Out)

$fullPac = New-FullPac $domainList
$compactPac = New-CompactPac $domainList $rules
$dataUrl = ConvertTo-DataUrl $compactPac

$outputs = [ordered]@{
    'blitz.pac' = $fullPac
    'blitz-min.pac' = $compactPac
    'blitz-pac-url.txt' = $dataUrl
}

$newline = [System.Environment]::NewLine
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
foreach ($name in $outputs.Keys) {
    $text = $outputs[$name]
    $path = Join-Path $Out $name
    $onDisk = $text.Replace("`n", $newline)
    # Atomic: write a unique temp file next to the target, then rename over it.
    # A launcher reading at the same time sees the old complete file or the new
    # complete file, never a truncated one. Move-Item leaves no temp behind.
    $tempPath = Join-Path $Out ('.' + $name + '.' + $PID + '.' +
        [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [System.IO.File]::WriteAllText($tempPath, $onDisk, $utf8NoBom)
        Move-Item -LiteralPath $tempPath -Destination $path -Force
    }
    catch {
        if (Test-Path -LiteralPath $tempPath) {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
        throw
    }
    Write-Output ('{0,-18} {1,6} bytes' -f $name, $text.Length)
}

Write-Output ('domains={0} bases={1}' -f $domainList.Length,
    (Get-BaseDomainList $domainList $rules).Length)
