# Trusted SYSTEM-only firewall policy. Dot-source this file; no top-level mutation.
function ConvertTo-MinecraftIPv4Number([string]$Address) {
    $parsed=$null
    if(-not [Net.IPAddress]::TryParse($Address,[ref]$parsed) -or $parsed.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork){throw 'Expected a literal IPv4 address.'}
    $b=$parsed.GetAddressBytes()
    return ([uint64]$b[0]*16777216+[uint64]$b[1]*65536+[uint64]$b[2]*256+[uint64]$b[3])
}
function ConvertFrom-MinecraftIPv4Number([uint64]$Number) {
    if($Number -gt 4294967295){throw 'IPv4 number outside address space.'}
    return (([uint64][Math]::Floor($Number/16777216)),([uint64][Math]::Floor($Number/65536)%256),([uint64][Math]::Floor($Number/256)%256),($Number%256) -join '.')
}
function Test-MinecraftPublicIPv4([string]$Address) {
    try {$n=ConvertTo-MinecraftIPv4Number $Address} catch {return $false}
    # Exclude private, loopback, link-local, CGNAT, documentation, multicast,
    # benchmarking and special-use addresses even if DNS is misconfigured.
    $ranges=@(@('0.0.0.0','0.255.255.255'),@('10.0.0.0','10.255.255.255'),@('100.64.0.0','100.127.255.255'),@('127.0.0.0','127.255.255.255'),@('169.254.0.0','169.254.255.255'),@('172.16.0.0','172.31.255.255'),@('192.0.0.0','192.0.0.255'),@('192.0.2.0','192.0.2.255'),@('192.168.0.0','192.168.255.255'),@('198.18.0.0','198.19.255.255'),@('198.51.100.0','198.51.100.255'),@('203.0.113.0','203.0.113.255'),@('224.0.0.0','255.255.255.255'))
    foreach($range in $ranges){if($n -ge (ConvertTo-MinecraftIPv4Number $range[0]) -and $n -le (ConvertTo-MinecraftIPv4Number $range[1])){return $false}}
    return $true
}
function Get-MinecraftIPv4Complement([string[]]$Allowed) {
    $numbers=@($Allowed | ForEach-Object {ConvertTo-MinecraftIPv4Number $_} | Sort-Object -Unique)
    $result=New-Object 'Collections.Generic.List[string]'
    [uint64]$cursor=0
    foreach($number in $numbers){
        if($number -gt $cursor){
            $end=[uint64]$number-1
            if($cursor -eq $end){$result.Add((ConvertFrom-MinecraftIPv4Number $cursor))}
            else {$result.Add((ConvertFrom-MinecraftIPv4Number $cursor)+'-'+(ConvertFrom-MinecraftIPv4Number $end))}
        }
        $cursor=[uint64]$number+1
    }
    if($cursor -le 4294967295){
        if($cursor -eq 4294967295){$result.Add('255.255.255.255')}
        else {$result.Add((ConvertFrom-MinecraftIPv4Number $cursor)+'-255.255.255.255')}
    }
    return $result.ToArray()
}
function ConvertTo-MinecraftFirewallPrefixes([string[]]$Ranges) {
    $result=New-Object 'Collections.Generic.List[string]'
    foreach($range in $Ranges){
        $parts=$range.Split('-')
        [uint64]$cursor=ConvertTo-MinecraftIPv4Number $parts[0]
        [uint64]$end=if($parts.Length -eq 2){ConvertTo-MinecraftIPv4Number $parts[1]}else{$cursor}
        while($cursor -le $end){
            [uint64]$size=1
            while($size -lt 4294967296 -and $cursor%($size*2) -eq 0 -and ($cursor+$size*2-1) -le $end){$size*=2}
            $prefix=32-[int][Math]::Log($size,2)
            $result.Add((ConvertFrom-MinecraftIPv4Number $cursor)+'/'+$prefix)
            $cursor+=$size
        }
    }
    return $result.ToArray()
}
function Normalize-MinecraftFirewallAddress([string]$Value) {
    $parts=$Value.Split('/')
    if($parts.Length -eq 2 -and $parts[1] -eq '32' -and $parts[0].Contains('.')){return $parts[0]}
    if($parts.Length -eq 2 -and $parts[1].Contains('.')){
        $bits=([Net.IPAddress]::Parse($parts[1]).GetAddressBytes() | ForEach-Object {[Convert]::ToString($_,2)}) -join ''
        return $parts[0]+'/'+@($bits.ToCharArray() | Where-Object {$_ -eq '1'}).Count
    }
    return $Value
}
function Set-MinecraftAuthRule {
    param([string]$Name,[string]$Program,[string]$Action,[string]$Protocol,[string[]]$RemoteAddress,[string[]]$RemotePort,[string]$Description)
    $rule=Get-NetFirewallRule -Name $Name -ErrorAction SilentlyContinue
    if($rule -and $rule.Description -ne $Description){throw 'A dedicated firewall rule name is owned by a different configuration.'}
    $parameters=@{Name=$Name;Enabled='True';Direction='Outbound';Action=$Action;Profile='Any';Program=$Program;Protocol=$Protocol;RemoteAddress=$RemoteAddress;Description=$Description;ErrorAction='Stop'}
    if($RemotePort){$parameters.RemotePort=$RemotePort}
    if($rule){Set-NetFirewallRule @parameters | Out-Null}
    else {New-NetFirewallRule @parameters -DisplayName $Name | Out-Null}
}
function Test-MinecraftAuthRule {
    param([string]$Name,[string]$Program,[string]$Action,[string]$Protocol,[string[]]$RemoteAddress,[string[]]$RemotePort)
    $rule=Get-NetFirewallRule -Name $Name -ErrorAction Stop
    $application=$rule | Get-NetFirewallApplicationFilter
    $address=$rule | Get-NetFirewallAddressFilter
    $port=$rule | Get-NetFirewallPortFilter
    if($rule.Enabled.ToString() -ne 'True' -or $rule.Direction.ToString() -ne 'Outbound' -or $rule.Action.ToString() -ne $Action -or $application.Program -ne $Program -or $port.Protocol -ne $Protocol){throw 'Dedicated authentication firewall rule verification failed.'}
    # Windows canonicalizes all-address literals and CIDR netmasks. Ranges and
    # individual allowlist IPv4 literals otherwise round-trip unchanged.
    $actual=@($address.RemoteAddress | ForEach-Object {Normalize-MinecraftFirewallAddress $_})
    $wanted=@($RemoteAddress | ForEach-Object {Normalize-MinecraftFirewallAddress $_})
    if(@(Compare-Object @($wanted | Sort-Object) @($actual | Sort-Object)).Count){throw 'Authentication firewall address coverage differs from the requested policy.'}
    if($RemotePort -and @(Compare-Object @($RemotePort | Sort-Object) @($port.RemotePort | Sort-Object)).Count){throw 'Authentication firewall port coverage differs from the requested policy.'}
}
function Update-MinecraftAuthFirewall {
    [CmdletBinding()]
    param()
    $ErrorActionPreference='Stop'
    $domains=@('sessionserver.mojang.com','api.minecraftservices.com','api.mojang.com','authserver.mojang.com')
    $requiredDomains=@('sessionserver.mojang.com','api.minecraftservices.com')
    $hosts=[ordered]@{}
    $allowed=@()
    $ready=$false
    $failureType=$null
    $programs=[ordered]@{}
    foreach($major in @(8,17,21,25)){$programs['java'+$major]='D:\MinecraftImportWork\runtimes\java'+$major+'\bin\java.exe'}
    $baseDescription='Minecraft importer AppContainer dedicated runtime outbound deny'
    try {
        foreach($hostName in $domains){
            try {$addresses=@(Resolve-DnsName -Name $hostName -Type A -DnsOnly -ErrorAction Stop | Where-Object {$_.Type -eq 'A'} | ForEach-Object {$_.IPAddress} | Where-Object {Test-MinecraftPublicIPv4 $_} | Sort-Object -Unique)}
            catch {$addresses=@()}
            $hosts[$hostName]=$addresses
            if(-not $addresses.Count -and $hostName -in $requiredDomains){throw 'A required official authentication hostname has no public IPv4 answer.'}
            $allowed+= $addresses
        }
        $allowed=@($allowed | Sort-Object -Unique)
        if($allowed.Count -gt 256){throw 'Unexpectedly large authentication DNS answer set.'}
        # Azure's authentication edge rotates individual addresses on every
        # lookup. Permit only the observed public /24 edge networks on 443,
        # rather than allowing arbitrary Internet or private network access.
        $edgeNetworks=@($allowed | ForEach-Object {($_.Split('.')[0..2] -join '.')+'.0/24'} | Sort-Object -Unique)
        $edgeAddresses=@(foreach($network in $edgeNetworks){
            $prefix=$network.Split('/')[0].Split('.')[0..2] -join '.'
            foreach($last in 0..255){$prefix+'.'+$last}
        })
        # The Windows provider rejects an IPv6 /0 even though it accepts /1;
        # also express broad IPv4 boundary ranges as exact CIDR prefixes.
        $blocked=@(ConvertTo-MinecraftFirewallPrefixes (Get-MinecraftIPv4Complement $edgeAddresses))+@('::/1','8000::/1')
        $unchanged=$false
        try {
            $previous=Get-Content -LiteralPath 'D:\MinecraftImportWork\auth-network-health.json' -Raw -Encoding UTF8 | ConvertFrom-Json
            $unchanged=$previous.ready -and $previous.policy -eq 'official-auth-https-ipv4-v1' -and $null -ne $previous.edge_networks -and @(Compare-Object @($previous.edge_networks | Sort-Object) @($edgeNetworks | Sort-Object)).Count -eq 0
        } catch {}
        if(-not $unchanged){
            foreach($name in $programs.Keys){
                Set-MinecraftAuthRule -Name "MinecraftImport-$name-BlockOutbound" -Program $programs[$name] -Action Block -Protocol Any -RemoteAddress Any -Description $baseDescription
            }
        }
        foreach($name in $programs.Keys){
            $program=$programs[$name]
            if(-not $unchanged){
                Set-MinecraftAuthRule -Name "MinecraftImport-$name-BlockTcpNonHttps" -Program $program -Action Block -Protocol TCP -RemoteAddress Any -RemotePort @('1-442','444-65535') -Description 'Minecraft importer official authentication TCP port restriction'
                Set-MinecraftAuthRule -Name "MinecraftImport-$name-BlockUdp" -Program $program -Action Block -Protocol UDP -RemoteAddress Any -Description 'Minecraft importer official authentication UDP restriction'
                Set-MinecraftAuthRule -Name "MinecraftImport-$name-AllowAuthHttps" -Program $program -Action Allow -Protocol TCP -RemoteAddress $edgeNetworks -RemotePort @('443') -Description 'Minecraft importer official authentication HTTPS allowlist'
            }
            Test-MinecraftAuthRule -Name "MinecraftImport-$name-BlockTcpNonHttps" -Program $program -Action Block -Protocol TCP -RemoteAddress @('Any') -RemotePort @('1-442','444-65535')
            Test-MinecraftAuthRule -Name "MinecraftImport-$name-BlockUdp" -Program $program -Action Block -Protocol UDP -RemoteAddress @('Any')
            Test-MinecraftAuthRule -Name "MinecraftImport-$name-AllowAuthHttps" -Program $program -Action Allow -Protocol TCP -RemoteAddress $edgeNetworks -RemotePort @('443')
        }
        # Only after every tightening/allow rule has been verified, replace the
        # temporary all-block with the IPv4 complement and all IPv6 block.
        foreach($name in $programs.Keys){
            if(-not $unchanged){Set-MinecraftAuthRule -Name "MinecraftImport-$name-BlockOutbound" -Program $programs[$name] -Action Block -Protocol Any -RemoteAddress $blocked -Description $baseDescription}
            Test-MinecraftAuthRule -Name "MinecraftImport-$name-BlockOutbound" -Program $programs[$name] -Action Block -Protocol Any -RemoteAddress $blocked
        }
        $ready=$true
    } catch {
        $failureType=$_.Exception.GetType().FullName
        ($_ | Format-List * -Force | Out-String) | Set-Content -LiteralPath 'D:\MinecraftImportWork\auth-firewall-failure-private.log' -Encoding UTF8
        # Fail closed on partial mutation or DNS failure. Only these four
        # dedicated executables are affected; existing server Java is untouched.
        foreach($name in $programs.Keys){
            try {Set-MinecraftAuthRule -Name "MinecraftImport-$name-BlockOutbound" -Program $programs[$name] -Action Block -Protocol Any -RemoteAddress Any -Description $baseDescription} catch {}
        }
    } finally {
        $health=[ordered]@{ready=$ready;last_update=[DateTimeOffset]::UtcNow.ToString('o');hosts=$hosts;ipv4=$allowed;edge_networks=$edgeNetworks;noPasswords=$true;policy='official-auth-https-ipv4-v1';failure_type=$failureType}
        $health | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath 'D:\MinecraftImportWork\auth-network-health.json' -Encoding UTF8
    }
    return [pscustomobject]$health
}
