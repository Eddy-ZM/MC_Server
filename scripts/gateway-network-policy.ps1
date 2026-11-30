# Dedicated import runtimes are entry backends. Host proxy Java is separate.
function Set-MinecraftGatewayInboundPolicy {
    param([Parameter(Mandatory)]$Runtimes,[string]$RuntimeRoot='D:\MinecraftImportWork\runtimes')
    $addresses=@('0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::/0')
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
    }
    if(-not $names.Count){throw 'No dedicated runtimes were registered'}
    return $names
}
