$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'import-auth-firewall.ps1')
function Assert-True($Value,[string]$Message){if(-not $Value){throw $Message}}
foreach($address in @('0.0.0.0','10.2.3.4','100.100.100.100','127.0.0.1','169.254.1.1','172.16.1.1','192.168.1.1','198.18.0.1','224.0.0.1','255.255.255.255','::1')){
    Assert-True (-not(Test-MinecraftPublicIPv4 $address)) ('Non-public answer accepted: '+$address)
}
Assert-True (Test-MinecraftPublicIPv4 '8.8.8.8') 'Public answer rejected'
$ranges=@(Get-MinecraftIPv4Complement @('1.1.1.1','1.1.1.2','8.8.8.8'))
Assert-True (($ranges -join ';') -eq '0.0.0.0-1.1.1.0;1.1.1.3-8.8.8.7;8.8.8.9-255.255.255.255') 'Complement coverage has a gap or includes an allowed IP'
Assert-True ((@(Get-MinecraftIPv4Complement @()) -join '') -eq '0.0.0.0-255.255.255.255') 'Empty complement is not a full block'
Assert-True ((@(Get-MinecraftIPv4Complement @('0.0.0.0','255.255.255.255')) -join '') -eq '0.0.0.1-255.255.255.254') 'Complement boundary calculation is incorrect'

# All functions capable of side effects are replaced before invoking updater.
$script:mutations=New-Object 'Collections.Generic.List[object]'
$script:dnsFail=$false
$script:legacyDnsFail=$false
$script:health=$null
function Set-MinecraftAuthRule {
    param($Name,$Program,$Action,$Protocol,$RemoteAddress,$RemotePort,$Description)
    $script:mutations.Add([pscustomobject]@{Name=$Name;Program=$Program;Action=$Action;Protocol=$Protocol;RemoteAddress=@($RemoteAddress);RemotePort=@($RemotePort)})
}
function Test-MinecraftAuthRule {param($Name,$Program,$Action,$Protocol,$RemoteAddress,$RemotePort)}
function Resolve-DnsName {
    param($Name,$Type,[switch]$DnsOnly,$ErrorAction)
    if($script:dnsFail){throw 'Mock DNS failure'}
    if($script:legacyDnsFail -and $Name -in @('api.mojang.com','authserver.mojang.com')){throw 'Mock retired legacy hostname'}
    [pscustomobject]@{Type='A';IPAddress='13.107.246.40'}
    [pscustomobject]@{Type='A';IPAddress='10.1.2.3'}
}
function Set-Content {
    param($LiteralPath,$Encoding,[Parameter(ValueFromPipeline=$true)]$Value)
    process { if($LiteralPath -like '*private.log'){$script:diagnostic=$Value;return};$script:health=$Value | ConvertFrom-Json }
}
function Get-Content {param($LiteralPath,[switch]$Raw,$Encoding) if($script:health){return ($script:health | ConvertTo-Json -Depth 5)};throw 'No saved mock policy'}
$result=Update-MinecraftAuthFirewall
if(-not $result.ready){throw $script:diagnostic}
Assert-True $result.ready 'Mock successful update did not become ready'
Assert-True ($result.hosts.Count -eq 4 -and $result.ipv4.Count -eq 1 -and $result.ipv4[0] -eq '13.107.246.40') 'DNS allowlist accepted a private address or omitted a required hostname'
Assert-True ($script:mutations.Count -eq 20) 'Unexpected firewall mutation count'
foreach($item in $script:mutations.GetRange(0,4)){
    Assert-True ($item.Name -like '*-BlockOutbound' -and $item.Action -eq 'Block' -and $item.RemoteAddress[0] -eq 'Any') 'The policy did not tighten all runtimes before opening authentication access'
}
foreach($item in $script:mutations.GetRange(16,4)){
    Assert-True ($item.RemoteAddress -contains '::/1' -and $item.RemoteAddress -contains '8000::/1') 'IPv6 was not fully blocked'
    Assert-True ($item.Program -match '^D:\\MinecraftImportWork\\runtimes\\java(8|17|21|25)\\bin\\java\.exe$') 'A firewall rule targeted an existing server runtime'
}
$script:mutations.Clear()
$result=Update-MinecraftAuthFirewall
Assert-True ($result.ready -and $script:mutations.Count -eq 0) 'Unchanged address networks unnecessarily interrupted authentication access'
$script:legacyDnsFail=$true;$script:mutations.Clear()
$result=Update-MinecraftAuthFirewall
Assert-True ($result.ready -and $result.hosts['api.mojang.com'].Count -eq 0 -and $result.hosts['authserver.mojang.com'].Count -eq 0) 'Optional legacy DNS failure blocked required authentication access'
$script:dnsFail=$true;$script:mutations.Clear()
$result=Update-MinecraftAuthFirewall
Assert-True (-not $result.ready -and -not $script:health.ready) 'DNS failure did not fail closed'
Assert-True ($script:mutations.Count -eq 4) 'DNS failure did not recover every runtime to full block'
foreach($item in $script:mutations){Assert-True ($item.Action -eq 'Block' -and $item.RemoteAddress[0] -eq 'Any') 'DNS failure opened access'}
'PASS: public-address filtering, exact complement boundaries, tighten-first mutation order, four fixed runtime scope, IPv6 deny, DNS fail-closed; no real firewall or files changed.'
