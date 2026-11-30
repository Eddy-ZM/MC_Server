param([switch]$Once)
$ErrorActionPreference='Stop'
$panelConfig='D:\MinecraftStartPanel\config.json'
$serverRoot='D:\MinecraftServer'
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
}
'@

function Get-RegisteredProfiles {
    $result=@{}
    if(-not(Test-Path -LiteralPath $panelConfig -PathType Leaf)){return $result}
    $config=Get-Content -LiteralPath $panelConfig -Raw -Encoding UTF8 | ConvertFrom-Json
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
    return $result
}

try {
    do {
        if(-not $Once -and ([DateTime]::UtcNow-$lastAuthUpdate).TotalSeconds -ge 300){
            Update-MinecraftAuthFirewall | Out-Null
            $lastAuthUpdate=[DateTime]::UtcNow
        }
        try {$registered=Get-RegisteredProfiles} catch {$registered=@{}}
        if($Once){[ordered]@{registeredProfiles=@($registered.Values);registeredSids=@($registered.Keys);outboundExemptionsAdded=$false} | ConvertTo-Json -Depth 3;break}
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
