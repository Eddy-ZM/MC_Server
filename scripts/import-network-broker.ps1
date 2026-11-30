param([switch]$Once)
# Capability sentinel: windows-appcontainer-gateway-v1. Inbound -is only.
$ErrorActionPreference='Stop'
$panelConfig='D:\MinecraftStartPanel\config.json'
$serverRoot='D:\MinecraftServer'
$importRoot='D:\MinecraftImportWork'
$helpers=@{}
$lastAuthUpdate=[DateTime]::MinValue
$authPolicy=Join-Path $PSScriptRoot 'import-auth-firewall.ps1'
# Read-only -Once mode must not change firewall policy.
if(-not $Once){
    if(-not(Test-Path -LiteralPath $authPolicy -PathType Leaf)){throw 'The protected authentication firewall policy is missing.'}
    . $authPolicy
}
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class MinecraftContainerSid {
 [DllImport("shell32.dll", CharSet=CharSet.Unicode,SetLastError=true)] static extern IntPtr CommandLineToArgvW(string command,out int count);
 [DllImport("userenv.dll", CharSet=CharSet.Unicode)] static extern int DeriveAppContainerSidFromAppContainerName(string name,out IntPtr sid);
 [DllImport("advapi32.dll", CharSet=CharSet.Unicode,SetLastError=true)] static extern bool ConvertSidToStringSid(IntPtr sid,out IntPtr text);
 [DllImport("advapi32.dll")] static extern IntPtr FreeSid(IntPtr sid);
 [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr value);
 public static string Derive(string name) {
  IntPtr sid=IntPtr.Zero,text=IntPtr.Zero;
  try { if(DeriveAppContainerSidFromAppContainerName(name,out sid)!=0) throw new Exception("Cannot derive container SID");
   if(!ConvertSidToStringSid(sid,out text)) throw new Exception("Cannot format container SID");
   return Marshal.PtrToStringUni(text);
  } finally {if(text!=IntPtr.Zero) LocalFree(text);if(sid!=IntPtr.Zero) FreeSid(sid);}
 }
 public static string[] Arguments(string command) {
  int count; IntPtr vector=CommandLineToArgvW(command,out count);
  if(vector==IntPtr.Zero || count>132) throw new Exception("Invalid process arguments");
  try {string[] args=new string[count];for(int i=0;i<count;i++) args[i]=Marshal.PtrToStringUni(Marshal.ReadIntPtr(vector,i*IntPtr.Size));return args;}
  finally {LocalFree(vector);}
 }
}
'@

function Read-ProtectedJson([string]$Path,[long]$Limit=16777216) {
    $full=[IO.Path]::GetFullPath($Path)
    if(-not [string]::Equals($full,$Path,[StringComparison]::OrdinalIgnoreCase)){throw 'Noncanonical protected path'}
    $current=$full
    while($current -and $current -ne [IO.Path]::GetPathRoot($current)){
        $item=Get-Item -LiteralPath $current -Force -ErrorAction Stop
        if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Redirected protected path'}
        $current=[IO.Path]::GetDirectoryName($current)
    }
    $item=Get-Item -LiteralPath $full -Force -ErrorAction Stop
    if($item.PSIsContainer -or $item.Length -gt $Limit){throw 'Invalid protected document'}
    $bytes=[IO.File]::ReadAllBytes($full)
    if($bytes.Length -gt $Limit){throw 'Oversized protected document'}
    return @{Raw=$bytes;Value=([Text.Encoding]::UTF8.GetString($bytes).TrimStart([char]0xfeff) | ConvertFrom-Json)}
}

function Get-PathDigest([string]$Path) {
    $characters=$Path.ToCharArray()
    for($i=0;$i -lt $characters.Length;$i++){
        $code=[int]$characters[$i]
        if($code -ge 65 -and $code -le 90){$characters[$i]=[char]($code+32)}
    }
    $sha=[Security.Cryptography.SHA256]::Create()
    try {return ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes((-join $characters))))).Replace('-','').ToLowerInvariant().Substring(0,32)} finally {$sha.Dispose()}
}

function Assert-PlainPath([string]$Path) {
    $full=[IO.Path]::GetFullPath($Path)
    if(-not [string]::Equals($full,$Path,[StringComparison]::OrdinalIgnoreCase)){throw 'Noncanonical instance path'}
    $current=$full
    while($current -and $current -ne [IO.Path]::GetPathRoot($current)){
        $item=Get-Item -LiteralPath $current -Force -ErrorAction Stop
        if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Redirected instance path'}
        $current=[IO.Path]::GetDirectoryName($current)
    }
}

function Get-GatewayProfiles($Config) {
    $result=@{}
    $worker=(Read-ProtectedJson (Join-Path $importRoot 'worker-config.json') 65536).Value
    if($worker.backend -cne 'windows-appcontainer-v1' -or $worker.active_process_limit -ne 1 -or $worker.production_firewall_verified -ne $true -or $worker.gateway_backend_support -cne 'windows-appcontainer-gateway-v1'){return $result}
    $state=(Read-ProtectedJson (Join-Path (Split-Path -Parent $panelConfig) 'gateway-state\gateways.json')).Value
    if($state.schema -ne 1 -or @($state.groups.PSObject.Properties).Count -gt 256){return $result}
    foreach($property in $state.groups.PSObject.Properties){
        try {
            $id=$property.Name;$group=$property.Value
            if($id -cnotmatch '^[a-z0-9-]{1,40}$' -or $group.id -cne $id){continue}
            $root=Join-Path $serverRoot ('.panel-gateways\'+$id)
            if($group.root -cne $root){continue}
            $document=Read-ProtectedJson (Join-Path $root 'gateway-group.json') 33554432
            $sha=[Security.Cryptography.SHA256]::Create()
            try {$checksum=([BitConverter]::ToString($sha.ComputeHash($document.Raw))).Replace('-','').ToLowerInvariant()} finally {$sha.Dispose()}
            $manifest=$document.Value
            if($group.manifest_sha256 -cne $checksum -or $manifest.group_id -cne $id -or $manifest.group_root -cne $root -or $manifest.source_managed -ne $true){continue}
            $sources=@($Config.servers | Where-Object {$_.id -ceq $id})
            if($sources.Count -ne 1 -or $sources[0].managed -ne $true -or $manifest.source_cwd -cne $sources[0].cwd){continue}
            $source=$sources[0]
            if(-not [string]::Equals([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($source.cwd)),$serverRoot,[StringComparison]::OrdinalIgnoreCase)){continue}
            if((Read-ProtectedJson (Join-Path $source.cwd '.isolated-server.json') 65536).Value.backend -cne 'windows-appcontainer-v1'){continue}
            $trusted=@($worker.runtimes.PSObject.Properties | ForEach-Object {$_.Value})
            foreach($slot in $manifest.instances.PSObject.Properties){
                try {
                    $instanceId=$slot.Name;$instance=$slot.Value
                    if($instanceId -cnotmatch '^(lobby|[1-9][0-9]{0,6})$'){continue}
                    $leaf=if($instanceId -ceq 'lobby'){'lobby'}else{'world-'+$instanceId}
                    $cwd=Join-Path $root ('instances\'+$leaf)
                    if($instance.id -cne $instanceId -or $instance.cwd -cne $cwd -or $instance.relative_cwd -cne ('instances/'+$leaf) -or $trusted -cnotcontains $instance.java){continue}
                    if(-not $instance.java.StartsWith((Join-Path $importRoot 'runtimes\'),[StringComparison]::OrdinalIgnoreCase) -or [IO.Path]::GetFileName($instance.java) -ine 'java.exe'){continue}
                    Assert-PlainPath $cwd
                    Assert-PlainPath $instance.java
                    # Registry is outside every AppContainer-writable tree.
                    $digest=Get-PathDigest $cwd
                    $private=Join-Path $importRoot ('managed\gateway-'+$digest)
                    $record=(Read-ProtectedJson (Join-Path $private 'instance.json') 65536).Value
                    $intent=(Read-ProtectedJson (Join-Path $private 'intent.json') 65536).Value
                    if($record.state -cne 'running' -or $record.kind -cne 'backend' -or $record.group_id -cne $id -or $record.instance_id -cne $instanceId -or $record.manifest_sha256 -cne $checksum -or $record.cwd -cne $cwd -or $record.java -cne $instance.java -or $record.generation -cnotmatch '^[a-f0-9]{32}$'){continue}
                    if($intent.state -cne 'launching' -or $intent.generation -cne $record.generation -or $intent.manifest_sha256 -cne $checksum -or $intent.group_id -cne $id -or $intent.instance_id -cne $instanceId){continue}
                    $pidValue=[int]$record.pid
                    if($pidValue -le 0){continue}
                    $process=Get-Process -Id $pidValue -ErrorAction Stop
                    $created=($process.StartTime.ToUniversalTime()-[DateTime]'1970-01-01T00:00:00Z').TotalSeconds
                    if([Math]::Abs($created-[double]$record.created) -gt 0.005){continue}
                    $native=Get-CimInstance Win32_Process -Filter ('ProcessId='+$pidValue) -ErrorAction Stop
                    if(-not [string]::Equals($native.ExecutablePath,$instance.java,[StringComparison]::OrdinalIgnoreCase)){continue}
                    $actual=[MinecraftContainerSid]::Arguments($native.CommandLine)
                    $temp=Join-Path $cwd '.sandbox-tmp'
                    $expected=@($instance.java,'-Djava.net.preferIPv4Stack=true',('-Djava.io.tmpdir='+$temp),('-Djna.tmpdir='+$temp))+@($instance.args)
                    if($actual.Count -ne $expected.Count){continue}
                    $equal=$true
                    for($i=0;$i -lt $actual.Count;$i++){if($actual[$i] -cne $expected[$i]){$equal=$false;break}}
                    if(-not $equal){continue}
                    $profile='ZiwenMu.MinecraftImport.gateway.'+$digest
                    $sid=[MinecraftContainerSid]::Derive($profile)
                    if($sid -match '^S-1-15-2-(\d+-){6}\d+$'){$result[$sid]=$profile}
                } catch {continue}
            }
        } catch {continue}
    }
    return $result
}

function Get-RegisteredProfiles {
    $result=@{}
    if(-not(Test-Path -LiteralPath $panelConfig -PathType Leaf)){return $result}
    $config=(Read-ProtectedJson $panelConfig).Value
    foreach($entry in $config.servers){
        if($entry.managed -ne $true -or $entry.cwd -isnot [string]){continue}
        $cwd=$entry.cwd
        try {
            $full=[IO.Path]::GetFullPath($cwd)
            if(-not [string]::Equals($full,$cwd,[StringComparison]::OrdinalIgnoreCase)){continue}
            if(-not [string]::Equals([IO.Path]::GetDirectoryName($full),$serverRoot,[StringComparison]::OrdinalIgnoreCase)){continue}
            $directory=Get-Item -LiteralPath $full -Force -ErrorAction Stop
            $rootItem=Get-Item -LiteralPath $serverRoot -Force -ErrorAction Stop
            if(-not $directory.PSIsContainer -or ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) -or ($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint)){continue}
            $markerPath=Join-Path $full '.isolated-server.json'
            $markerItem=Get-Item -LiteralPath $markerPath -Force -ErrorAction Stop
            if($markerItem.PSIsContainer -or ($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $markerItem.Length -gt 65536){continue}
            $marker=Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if($marker.backend -ne 'windows-appcontainer-v1'){continue}
            # Same ASCII-only normalization and UTF-8 SHA256 as isolated_worker.profile_name.
            $characters=$full.ToCharArray()
            for($i=0;$i -lt $characters.Length;$i++){
                $code=[int]$characters[$i]
                if($code -ge 65 -and $code -le 90){$characters[$i]=[char]($code+32)}
            }
            $sha=[Security.Cryptography.SHA256]::Create()
            try {$digest=([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes((-join $characters))))).Replace('-','').ToLowerInvariant().Substring(0,32)} finally {$sha.Dispose()}
            $profile='ZiwenMu.MinecraftImport.server.'+$digest
            $sid=[MinecraftContainerSid]::Derive($profile)
            if($sid -notmatch '^S-1-15-2-(\d+-){6}\d+$'){continue}
            $result[$sid]=$profile
        } catch {
            # Invalid or concurrently edited registration fails closed. Do not
            # print uploaded names, markers, configuration contents or secrets.
            continue
        }
    }
    try {$gateway=Get-GatewayProfiles $config;foreach($sid in $gateway.Keys){$result[$sid]=$gateway[$sid]}} catch {}
    return $result
}

try {
    do {
        if(-not $Once -and ([DateTime]::UtcNow-$lastAuthUpdate).TotalSeconds -ge 300){
            Update-MinecraftAuthFirewall | Out-Null
            $lastAuthUpdate=[DateTime]::UtcNow
        }
        try {$registered=Get-RegisteredProfiles} catch {$registered=@{}}
        if($Once){[ordered]@{registeredProfiles=@($registered.Values);registeredSids=@($registered.Keys);outboundExemptionsAdded=$false;gatewayBackendSupport='windows-appcontainer-gateway-v1'} | ConvertTo-Json -Depth 3;break}
        foreach($sid in @($helpers.Keys)){
            if(-not $registered.ContainsKey($sid) -or $helpers[$sid].HasExited){
                if(-not $helpers[$sid].HasExited){$helpers[$sid].Kill()}
                $helpers[$sid].Dispose();$helpers.Remove($sid)
            }
        }
        foreach($sid in $registered.Keys){
            if($helpers.ContainsKey($sid)){continue}
            $info=New-Object Diagnostics.ProcessStartInfo
            $info.FileName=Join-Path $env:SystemRoot 'System32\CheckNetIsolation.exe'
            $info.Arguments='LoopbackExempt -is -p='+$sid
            $info.UseShellExecute=$false;$info.CreateNoWindow=$true
            $process=New-Object Diagnostics.Process
            $process.StartInfo=$info
            if($process.Start()){$helpers[$sid]=$process}else{$process.Dispose()}
        }
        Start-Sleep -Seconds 3
    } while($true)
} finally {
    foreach($process in $helpers.Values){
        if(-not $process.HasExited){$process.Kill()}
        $process.Dispose()
    }
}
