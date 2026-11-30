# Dedicated import runtimes are entry backends. Host proxy Java is separate.
function Set-MinecraftGatewayInboundPolicy {
    param([Parameter(Mandatory)]$Runtimes,[string]$RuntimeRoot='D:\MinecraftImportWork\runtimes')
    # Use nonzero IPv6 prefixes accepted by this host's existing auth rules.
    # Two /1 networks cover all IPv6 without the failing /0 notation.
    $addresses=@('0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::/1','8000::/1')
    $names=@()
    foreach($property in $Runtimes.PSObject.Properties){
        if($property.Name -notmatch '^java[0-9]{1,2}$' -or $property.Value -isnot [string]){throw 'Unexpected dedicated runtime registration'}
        $program=[IO.Path]::GetFullPath($property.Value)
        $prefix=[IO.Path]::GetFullPath($RuntimeRoot).TrimEnd('\')+'\'
        if(-not $program.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase) -or [IO.Path]::GetFileName($program) -ne 'java.exe'){throw 'Gateway runtime is outside the dedicated directory'}
        $item=Get-Item -LiteralPath $program -Force
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Gateway runtime is not an ordinary executable'}
        $ancestor=[IO.DirectoryInfo]::new([IO.Path]::GetDirectoryName($program))
        while($null -ne $ancestor){
            $parentItem=Get-Item -LiteralPath $ancestor.FullName -Force
            if(-not $parentItem.PSIsContainer -or ($parentItem.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Gateway runtime ancestor is redirected'}
            $ancestor=$ancestor.Parent
        }
        $name='MinecraftImport-Gateway-'+$property.Name+'-LoopbackOnly'
        $rule=Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
        if($rule){
            if($rule.Group -ne 'Minecraft Gateway Backend Containment'){throw 'Unexpected firewall rule identity'}
            Set-NetFirewallRule -Name $name -Enabled True -Action Block -Direction Inbound -Profile Any -Program $program -Protocol Any -RemoteAddress $addresses | Out-Null
        } else {
            New-NetFirewallRule -Name $name -DisplayName $name -Group 'Minecraft Gateway Backend Containment' -Enabled True -Action Block -Direction Inbound -Profile Any -Program $program -Protocol Any -RemoteAddress $addresses | Out-Null
        }
        $rule=Get-NetFirewallRule -Name $name -ErrorAction Stop
        $application=$rule | Get-NetFirewallApplicationFilter
        $address=$rule | Get-NetFirewallAddressFilter
        $port=$rule | Get-NetFirewallPortFilter
        if($rule.Enabled.ToString() -ne 'True' -or $rule.Action.ToString() -ne 'Block' -or $rule.Direction.ToString() -ne 'Inbound' -or $rule.Profile.ToString() -ne 'Any' -or $port.Protocol.ToString() -notin @('Any','256') -or $application.Program -ne $program -or
           (@($address.RemoteAddress | Sort-Object) -join '|') -ne (@($addresses | Sort-Object) -join '|')){throw 'Gateway loopback-only inbound rule verification failed'}
        $names += $name
        # AppContainer still obeys the host's default inbound Block policy.
        # Permit only the host proxy/RCON's exact IPv4 loopback endpoints and
        # the reserved backend port range, never Tailnet/public connections.
        $allowName='MinecraftImport-Gateway-'+$property.Name+'-AllowLoopbackInbound'
        $allow=Get-NetFirewallRule -Name $allowName -ErrorAction SilentlyContinue
        if($allow){
            if($allow.Group -ne 'Minecraft Gateway Backend Containment'){throw 'Unexpected loopback allow rule identity'}
            Set-NetFirewallRule -Name $allowName -Enabled True -Action Allow -Direction Inbound -Profile Any -Program $program -Protocol TCP -LocalAddress '127.0.0.1' -RemoteAddress '127.0.0.1' -LocalPort '32000-65535' -RemotePort Any | Out-Null
        } else {
            New-NetFirewallRule -Name $allowName -DisplayName $allowName -Group 'Minecraft Gateway Backend Containment' -Enabled True -Action Allow -Direction Inbound -Profile Any -Program $program -Protocol TCP -LocalAddress '127.0.0.1' -RemoteAddress '127.0.0.1' -LocalPort '32000-65535' -RemotePort Any | Out-Null
        }
        $allow=Get-NetFirewallRule -Name $allowName -ErrorAction Stop
        $allowApplication=$allow | Get-NetFirewallApplicationFilter
        $allowAddress=$allow | Get-NetFirewallAddressFilter
        $allowPort=$allow | Get-NetFirewallPortFilter
        $singleLoopback=@('127.0.0.1','127.0.0.1/32','127.0.0.1/255.255.255.255')
        if($allow.Name -ne $allowName -or $allow.Group -ne 'Minecraft Gateway Backend Containment' -or $allow.Enabled.ToString() -ne 'True' -or $allow.Action.ToString() -ne 'Allow' -or $allow.Direction.ToString() -ne 'Inbound' -or $allow.Profile.ToString() -ne 'Any' -or $allowApplication.Program -ne $program -or
           $allowPort.Protocol.ToString() -notin @('TCP','6') -or (@($allowPort.LocalPort) -join '|') -ne '32000-65535' -or (@($allowPort.RemotePort) -join '|') -ne 'Any' -or
           @($allowAddress.LocalAddress).Count -ne 1 -or @($allowAddress.RemoteAddress).Count -ne 1 -or $allowAddress.LocalAddress -notin $singleLoopback -or $allowAddress.RemoteAddress -notin $singleLoopback){throw 'Gateway exact loopback TCP allow rule verification failed'}
        $names += $allowName
    }
    if(-not $names.Count){throw 'No dedicated runtimes were registered'}
    return $names
}
