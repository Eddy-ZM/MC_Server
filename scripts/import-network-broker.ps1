param([switch]$Once)
# Capability sentinel: windows-appcontainer-gateway-v1. Inbound-only dynamic WFP lease.
$ErrorActionPreference='Stop'
$panelConfig='D:\MinecraftStartPanel\config.json'
$serverRoot='D:\MinecraftServer'
$importRoot='D:\MinecraftImportWork'
$inboundLease=$null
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

# CheckNetIsolation -is registers a fixed provider GUID and accepts one SID;
# separate instances collide. One SYSTEM-owned dynamic session admits the exact
# registered SID set and automatically withdraws its filters on process exit.
# Mirrors Microsoft's inbound ALE/AppIsolation permission, narrowed to TCP,
# IPv4 localhost endpoints and the private backend port range. No outbound API.
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text.RegularExpressions;

public interface IMinecraftInboundEngine : IDisposable {
 void Begin(); ulong Add(string sid,bool gateway); void Delete(ulong id); void Commit(); void Abort();
}
public sealed class MinecraftInboundLease : IDisposable {
 readonly IMinecraftInboundEngine engine;
 Dictionary<string,ulong> filters=new Dictionary<string,ulong>(StringComparer.Ordinal);
 Dictionary<string,bool> policies=new Dictionary<string,bool>(StringComparer.Ordinal);
 bool disposed;
 public MinecraftInboundLease():this(new MinecraftNativeInboundEngine()){}
 public MinecraftInboundLease(IMinecraftInboundEngine engine){if(engine==null)throw new ArgumentNullException("engine");this.engine=engine;}
 public int Count {get{return filters.Count;}}
 public bool Closed {get{return disposed;}}
 public void Update(string[] input){Update(input,new string[0]);}
 public void Update(string[] gateways,string[] legacy){
  if(disposed)throw new ObjectDisposedException("MinecraftInboundLease");
  bool begun=false;
  try {
   if(gateways==null || legacy==null || gateways.Length+legacy.Length>1024)throw new ArgumentException("Invalid registered inbound SID set");
   SortedSet<string> wanted=new SortedSet<string>(StringComparer.Ordinal);
   Dictionary<string,bool> wantedPolicies=new Dictionary<string,bool>(StringComparer.Ordinal);
   foreach(bool gateway in new[]{true,false})foreach(string sid in gateway?gateways:legacy){
    if(sid==null || sid.Length>180 || !Regex.IsMatch(sid,@"\AS-1-15-2-(?:[0-9]+-){6}[0-9]+\z"))throw new ArgumentException("Invalid registered AppContainer SID");
    SecurityIdentifier parsed=new SecurityIdentifier(sid);
    if(parsed.Value!=sid)throw new ArgumentException("Noncanonical AppContainer SID");
    if(wantedPolicies.ContainsKey(sid)&&wantedPolicies[sid]!=gateway)throw new ArgumentException("Conflicting registered SID role");
    wanted.Add(sid);wantedPolicies[sid]=gateway;
   }
   bool unchanged=wanted.Count==filters.Count;
   foreach(string sid in wanted)if(!filters.ContainsKey(sid)||policies[sid]!=wantedPolicies[sid]){unchanged=false;break;}
   if(unchanged)return;
   Dictionary<string,ulong> next=new Dictionary<string,ulong>(filters,StringComparer.Ordinal);
   engine.Begin();begun=true;
   foreach(string sid in new List<string>(next.Keys))if(!wanted.Contains(sid)||policies[sid]!=wantedPolicies[sid]){engine.Delete(next[sid]);next.Remove(sid);}
   foreach(string sid in wanted)if(!next.ContainsKey(sid))next.Add(sid,engine.Add(sid,wantedPolicies[sid]));
   engine.Commit();begun=false;filters=next;policies=wantedPolicies;
  }catch{
   if(begun){try{engine.Abort();}catch{}}
   // Unknown registry or engine state must not retain a stale permission.
   Dispose();throw;
  }
 }
 public void Dispose(){if(disposed)return;disposed=true;filters.Clear();policies.Clear();engine.Dispose();}
}

public sealed class MinecraftNativeInboundEngine : IMinecraftInboundEngine {
 [StructLayout(LayoutKind.Sequential)] public struct Display {public IntPtr name,description;}
 [StructLayout(LayoutKind.Sequential)] public struct Session {public Guid key;public Display display;public uint flags,timeout,pid;public IntPtr sid,username;public int kernel;}
 [StructLayout(LayoutKind.Explicit,Size=16)] public struct Value {
  [FieldOffset(0)] public uint type;[FieldOffset(8)] public ulong number;[FieldOffset(8)] public IntPtr pointer;
 }
 [StructLayout(LayoutKind.Sequential)] public struct Condition {public Guid field;public uint match;public Value value;}
 [StructLayout(LayoutKind.Sequential)] public struct Range {public Value low,high;}
 [StructLayout(LayoutKind.Explicit,Size=200)] public struct Filter {
  [FieldOffset(0)] public Guid key;[FieldOffset(16)] public Display display;[FieldOffset(32)] public uint flags;
  [FieldOffset(40)] public IntPtr provider;[FieldOffset(64)] public Guid layer;[FieldOffset(80)] public Guid sublayer;
  [FieldOffset(96)] public Value weight;[FieldOffset(112)] public uint count;[FieldOffset(120)] public IntPtr conditions;
  [FieldOffset(128)] public uint action;[FieldOffset(152)] public Guid context;[FieldOffset(168)] public IntPtr reserved;
  [FieldOffset(176)] public ulong id;[FieldOffset(184)] public Value effective;
 }
 static readonly Guid Layer=new Guid("e1cd9fe7-f4b5-4273-96c0-592e487b8650"),Sublayer=new Guid("ffe221c3-92a8-4564-a59f-dafb70756020");
 static readonly Guid Package=new Guid("71bc78fa-f17c-4997-a602-6abb261f351c"),Flags=new Guid("632ce23b-5167-435c-86d7-e903684aa80c");
 static readonly Guid Protocol=new Guid("3971ef2b-623e-4f9a-8cb1-6e79b806b9a7"),Local=new Guid("d9ee00de-c1ef-4617-bfe3-ffd8f5a08957");
 static readonly Guid Remote=new Guid("b235ae9a-1d64-49b8-a44c-5ff3d9095045"),Port=new Guid("0c1ba1af-5765-453f-af22-a8f791ac775b");
 IntPtr handle;
 [DllImport("fwpuclnt.dll",CharSet=CharSet.Unicode)] static extern uint FwpmEngineOpen0(string server,uint auth,IntPtr identity,ref Session session,out IntPtr engine);
 [DllImport("fwpuclnt.dll")] static extern uint FwpmEngineClose0(IntPtr engine);
 [DllImport("fwpuclnt.dll")] static extern uint FwpmTransactionBegin0(IntPtr engine,uint flags);
 [DllImport("fwpuclnt.dll")] static extern uint FwpmTransactionCommit0(IntPtr engine);
 [DllImport("fwpuclnt.dll")] static extern uint FwpmTransactionAbort0(IntPtr engine);
 [DllImport("fwpuclnt.dll")] static extern uint FwpmFilterAdd0(IntPtr engine,ref Filter filter,IntPtr descriptor,out ulong id);
 [DllImport("fwpuclnt.dll")] static extern uint FwpmFilterDeleteById0(IntPtr engine,ulong id);
 static void Check(uint result){if(result!=0)throw new Win32Exception(unchecked((int)result),"Registered inbound WFP operation failed: 0x"+result.ToString("x8"));}
 public static Dictionary<string,int> Layout(){return new Dictionary<string,int>{
  {"Session.size",Marshal.SizeOf(typeof(Session))},{"Value.size",Marshal.SizeOf(typeof(Value))},{"Condition.size",Marshal.SizeOf(typeof(Condition))},{"Range.size",Marshal.SizeOf(typeof(Range))},{"Filter.size",Marshal.SizeOf(typeof(Filter))},
  {"Session.flags",(int)Marshal.OffsetOf(typeof(Session),"flags")},{"Session.sid",(int)Marshal.OffsetOf(typeof(Session),"sid")},
  {"Condition.value",(int)Marshal.OffsetOf(typeof(Condition),"value")},{"Filter.layer",(int)Marshal.OffsetOf(typeof(Filter),"layer")},
  {"Filter.conditions",(int)Marshal.OffsetOf(typeof(Filter),"conditions")},{"Filter.action",(int)Marshal.OffsetOf(typeof(Filter),"action")},
  {"Filter.context",(int)Marshal.OffsetOf(typeof(Filter),"context")},{"Filter.reserved",(int)Marshal.OffsetOf(typeof(Filter),"reserved")},{"Filter.id",(int)Marshal.OffsetOf(typeof(Filter),"id")},{"Filter.effective",(int)Marshal.OffsetOf(typeof(Filter),"effective")}};}
 public static void ValidateAbi(){
  if(IntPtr.Size!=8)throw new PlatformNotSupportedException("64-bit inbound broker required");
  var values=Layout();var expected=new Dictionary<string,int>{{"Session.size",72},{"Value.size",16},{"Condition.size",40},{"Range.size",32},{"Filter.size",200},{"Session.flags",32},{"Session.sid",48},{"Condition.value",24},{"Filter.layer",64},{"Filter.conditions",120},{"Filter.action",128},{"Filter.context",152},{"Filter.reserved",168},{"Filter.id",176},{"Filter.effective",184}};
  foreach(var item in expected)if(values[item.Key]!=item.Value)throw new PlatformNotSupportedException("Inbound WFP ABI mismatch");
 }
 public MinecraftNativeInboundEngine(){
  ValidateAbi();Session session=new Session{key=Guid.NewGuid(),flags=1,timeout=3000};
  Check(FwpmEngineOpen0(null,0xffffffff,IntPtr.Zero,ref session,out handle));
 }
 void Open(){if(handle==IntPtr.Zero)throw new ObjectDisposedException("MinecraftNativeInboundEngine");}
 public void Begin(){Open();Check(FwpmTransactionBegin0(handle,0));}
 public void Commit(){Open();Check(FwpmTransactionCommit0(handle));}
 public void Abort(){Open();Check(FwpmTransactionAbort0(handle));}
 public void Delete(ulong id){Open();Check(FwpmFilterDeleteById0(handle,id));}
 static Condition Match(Guid field,uint match,uint type,ulong number){return new Condition{field=field,match=match,value=new Value{type=type,number=number}};}
 public static Condition[] BuildConditions(IntPtr sid,IntPtr range){return BuildConditions(sid,range,true);}
 public static Condition[] BuildConditions(IntPtr sid,IntPtr range,bool gateway){
  if(!gateway)return new Condition[]{new Condition{field=Package,match=0,value=new Value{type=13,pointer=sid}},Match(Flags,6,3,1)};
  return new Condition[]{
  new Condition{field=Package,match=0,value=new Value{type=13,pointer=sid}},Match(Flags,6,3,1),Match(Protocol,0,1,6),
  Match(Local,0,3,0x7f000001),Match(Remote,0,3,0x7f000001),new Condition{field=Port,match=5,value=new Value{type=0x102,pointer=range}}};}
 public static Range BuildRange(){return new Range{low=new Value{type=2,number=32000},high=new Value{type=2,number=65535}};}
 public static Filter BuildFilter(IntPtr conditions,IntPtr weight,IntPtr name){return BuildFilter(conditions,weight,name,6);}
 public static Filter BuildFilter(IntPtr conditions,IntPtr weight,IntPtr name,uint count){return new Filter{
  key=Guid.NewGuid(),display=new Display{name=name},layer=Layer,sublayer=Sublayer,weight=new Value{type=4,pointer=weight},
  count=count,conditions=conditions,action=0x1002};}
 public ulong Add(string sid,bool gateway){
  Open();List<IntPtr> memory=new List<IntPtr>();
  try{
   SecurityIdentifier identity=new SecurityIdentifier(sid);byte[] bytes=new byte[identity.BinaryLength];identity.GetBinaryForm(bytes,0);
   IntPtr sidMemory=Marshal.AllocHGlobal(bytes.Length);memory.Add(sidMemory);Marshal.Copy(bytes,0,sidMemory,bytes.Length);
   IntPtr range=Marshal.AllocHGlobal(32);memory.Add(range);Marshal.StructureToPtr(BuildRange(),range,false);
   Condition[] values=BuildConditions(sidMemory,range,gateway);IntPtr conditions=Marshal.AllocHGlobal(40*values.Length);memory.Add(conditions);
   for(int i=0;i<values.Length;i++)Marshal.StructureToPtr(values[i],IntPtr.Add(conditions,40*i),false);
   IntPtr weight=Marshal.AllocHGlobal(8);memory.Add(weight);Marshal.WriteInt64(weight,-1);
   IntPtr name=Marshal.StringToHGlobalUni("Minecraft registered inbound loopback");memory.Add(name);
   Filter filter=BuildFilter(conditions,weight,name,(uint)values.Length);ulong id;Check(FwpmFilterAdd0(handle,ref filter,IntPtr.Zero,out id));return id;
  }finally{for(int i=memory.Count-1;i>=0;i--)Marshal.FreeHGlobal(memory[i]);}
 }
 public void Dispose(){if(handle==IntPtr.Zero)return;IntPtr value=handle;handle=IntPtr.Zero;Check(FwpmEngineClose0(value));}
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
    if(-not $Once){$inboundLease=New-Object MinecraftInboundLease}
    do {
        if(-not $Once -and ([DateTime]::UtcNow-$lastAuthUpdate).TotalSeconds -ge 300){
            Update-MinecraftAuthFirewall | Out-Null
            $lastAuthUpdate=[DateTime]::UtcNow
        }
        try {$registered=Get-RegisteredProfiles} catch {$registered=@{}}
        if($Once){[ordered]@{registeredProfiles=@($registered.Values);registeredSids=@($registered.Keys);outboundExemptionsAdded=$false;gatewayBackendSupport='windows-appcontainer-gateway-v1'} | ConvertTo-Json -Depth 3;break}
        $gatewaySids=@($registered.Keys|Where-Object{$registered[$_] -cmatch '^ZiwenMu[.]MinecraftImport[.]gateway[.][a-f0-9]{32}$'})
        $legacySids=@($registered.Keys|Where-Object{$registered[$_] -cmatch '^ZiwenMu[.]MinecraftImport[.]server[.][a-f0-9]{32}$'})
        if($gatewaySids.Count+$legacySids.Count -ne $registered.Count){throw 'Registered inbound role cannot be verified'}
        $inboundLease.Update([string[]]$gatewaySids,[string[]]$legacySids)
        Start-Sleep -Seconds 3
    } while($true)
} finally {
    if($null -ne $inboundLease){$inboundLease.Dispose()}
}
