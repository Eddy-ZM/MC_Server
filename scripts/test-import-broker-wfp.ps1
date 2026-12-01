param([string]$BrokerPath=(Join-Path $PSScriptRoot 'import-network-broker.ps1'),[string]$SdkAbiJson)
# No native engine is constructed. Compile inline production types and exercise
# their real reconciler against an in-memory transactional engine only.
$ErrorActionPreference='Stop'
$text=[IO.File]::ReadAllText($BrokerPath)
$blocks=[regex]::Matches($text,"(?s)Add-Type -TypeDefinition @'\r?\n(.*?)\r?\n'@")
if($blocks.Count -ne 2){throw 'Expected exactly the identity and inbound WFP source blocks'}
$testSource=@'
using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
public sealed class MinecraftFakeInboundEngine : IMinecraftInboundEngine {
 public Dictionary<string,ulong> Live=new Dictionary<string,ulong>();
 public Dictionary<string,bool> Narrow=new Dictionary<string,bool>();
 Dictionary<string,bool> stagedNarrow;
 Dictionary<string,ulong> staged;ulong serial;
 public List<string> Trace=new List<string>();
 public int FailAddAt,Adds;public bool FailCommit,FailDelete,FailAbort,Closed;
 public void Begin(){Trace.Add("begin");staged=new Dictionary<string,ulong>(Live);stagedNarrow=new Dictionary<string,bool>(Narrow);}
 public ulong Add(string sid,bool gateway){Trace.Add("add");if(FailAddAt>0 && ++Adds==FailAddAt)throw new Exception("fixture add failure");ulong id=++serial;staged.Add(sid,id);stagedNarrow.Add(sid,gateway);return id;}
 public void Delete(ulong id){Trace.Add("delete");if(FailDelete)throw new Exception("fixture delete failure");string key=staged.Single(x=>x.Value==id).Key;staged.Remove(key);stagedNarrow.Remove(key);}
 public void Commit(){Trace.Add("commit");if(FailCommit)throw new Exception("fixture commit failure");Live=staged;Narrow=stagedNarrow;staged=null;}
 public void Abort(){Trace.Add("abort");staged=null;if(FailAbort)throw new Exception("fixture abort failure");}
 public void Dispose(){Trace.Add("close");Closed=true;Live.Clear();Narrow.Clear();staged=null;}
}
public static class MinecraftInboundSelfTest {
 static int checks;
 const string A="S-1-15-2-1-2-3-4-5-6-7",B="S-1-15-2-8-9-10-11-12-13-14",C="S-1-15-2-15-16-17-18-19-20-21";
 static void Need(bool value,string text){if(!value)throw new Exception(text);checks++;}
 static void Throws(Action action){bool failed=false;try{action();}catch{failed=true;}Need(failed,"Expected safe rejection");}
 public static int Run(){
  MinecraftNativeInboundEngine.ValidateAbi();Need(MinecraftNativeInboundEngine.Layout().Count==15,"all ABI fields validated");
  var engine=new MinecraftFakeInboundEngine();var lease=new MinecraftInboundLease(engine);
  lease.Update(new[]{A,B});Need(lease.Count==2&&engine.Live.Count==2,"two distinct simultaneous SIDs admitted");Need(engine.Trace.SequenceEqual(new[]{"begin","add","add","commit"}),"one transaction for a SID set");
  ulong first=engine.Live[A];int trace=engine.Trace.Count;
  lease.Update(new[]{B,A,A});Need(engine.Trace.Count==trace,"unchanged reordered/deduplicated set makes no native calls");
  lease.Update(new[]{A,B,C});Need(lease.Count==3&&engine.Live[A]==first,"adding another world preserves healthy existing lease");
  lease.Update(new[]{A,C});Need(lease.Count==2&&!engine.Live.ContainsKey(B)&&engine.Live[A]==first,"remove only departed SID");
  lease.Update(new string[0]);Need(lease.Count==0&&engine.Live.Count==0&&!engine.Closed,"empty registry revokes all but retains owner session");
  lease.Dispose();trace=engine.Trace.Count;lease.Dispose();Need(engine.Closed&&trace==engine.Trace.Count,"disposal is idempotent");Throws(()=>lease.Update(new[]{A}));
  foreach(string invalid in new[]{"S-1-15-2-1","S-1-5-18","*",null,"S-1-15-2-01-2-3-4-5-6-7","S-1-15-2-4294967296-2-3-4-5-6-7"}){
   engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);lease.Update(new[]{A});
   var invalidLease=lease;Throws(()=>invalidLease.Update(new[]{invalid}));Need(lease.Closed&&engine.Closed&&engine.Live.Count==0,"invalid/well-known SID closes all stale permission");
  }
  engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);engine.FailAddAt=2;
  var addLease=lease;Throws(()=>addLease.Update(new[]{A,B}));Need(engine.Trace.Contains("abort")&&engine.Closed&&engine.Live.Count==0,"partial add aborts and fails closed");
  engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);lease.Update(new[]{A});engine.FailCommit=true;
  var commitLease=lease;Throws(()=>commitLease.Update(new[]{A,B}));Need(engine.Trace.Contains("abort")&&engine.Closed&&lease.Closed,"commit failure aborts then withdraws previous filters");
  engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);lease.Update(new[]{A});engine.FailDelete=true;
  var deleteLease=lease;Throws(()=>deleteLease.Update(new string[0]));Need(engine.Trace.Contains("abort")&&engine.Closed,"delete failure does not retain stale SID");
  engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);engine.FailAddAt=1;engine.FailAbort=true;
  var abortLease=lease;Throws(()=>abortLease.Update(new[]{A}));Need(engine.Closed,"abort failure still closes dynamic engine");
  engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);
  var limitLease=lease;Throws(()=>limitLease.Update(new string[1025]));Need(engine.Closed,"registered SID cap fails closed");
  var conditions=MinecraftNativeInboundEngine.BuildConditions(new IntPtr(123),new IntPtr(456));
  Need(conditions.Length==6,"all six AND conditions present");
  Need(conditions[0].field==new Guid("71bc78fa-f17c-4997-a602-6abb261f351c")&&conditions[0].match==0&&conditions[0].value.type==13&&conditions[0].value.pointer==new IntPtr(123),"exact AppContainer SID condition");
  Need(conditions[1].field==new Guid("632ce23b-5167-435c-86d7-e903684aa80c")&&conditions[1].match==6&&conditions[1].value.type==3&&conditions[1].value.number==1,"IS_LOOPBACK all-set condition");
  Need(conditions[2].value.type==1&&conditions[2].value.number==6,"TCP only");
  Need(conditions[3].value.type==3&&conditions[3].value.number==0x7f000001&&conditions[4].value.number==0x7f000001,"both IPv4 endpoints exactly 127.0.0.1 in host order");
  Need(conditions[5].match==5&&conditions[5].value.type==0x102&&conditions[5].value.pointer==new IntPtr(456),"native bounded port range condition");
  var range=MinecraftNativeInboundEngine.BuildRange();Need(range.low.type==2&&range.high.type==2&&range.low.number==32000&&range.high.number==65535,"backend port bounds exact");
  var filter=MinecraftNativeInboundEngine.BuildFilter(new IntPtr(1),new IntPtr(2),new IntPtr(3));
  Need(filter.provider==IntPtr.Zero&&filter.flags==0,"no shared provider registration or persistent/bypass flag");
  Need(filter.layer==new Guid("e1cd9fe7-f4b5-4273-96c0-592e487b8650")&&filter.sublayer==new Guid("ffe221c3-92a8-4564-a59f-dafb70756020"),"only native inbound AppIsolation layer");
  Need(filter.action==0x1002&&filter.count==6&&filter.weight.type==4,"native inbound permit uses bounded six-condition conjunction");
  Need(filter.key!=Guid.Empty&&filter.key!=MinecraftNativeInboundEngine.BuildFilter(IntPtr.Zero,IntPtr.Zero,IntPtr.Zero).key,"filter keys unique per object");
  var imports=typeof(MinecraftNativeInboundEngine).GetMethods(BindingFlags.Static|BindingFlags.NonPublic).Where(x=>Attribute.IsDefined(x,typeof(DllImportAttribute))).Select(x=>x.Name).ToArray();
  Need(imports.Length==7&&!imports.Any(x=>x.Contains("NetworkIsolation")||x.Contains("Provider")),"only transactional WFP inbound APIs imported");
  engine=new MinecraftFakeInboundEngine();lease=new MinecraftInboundLease(engine);lease.Update(new[]{A,B},new[]{C});
  Need(lease.Count==3&&engine.Narrow[A]&&engine.Narrow[B]&&!engine.Narrow[C],"two gateways and one legacy source coexist with correct policy");
  trace=engine.Trace.Count;lease.Update(new[]{B,A},new[]{C});Need(trace==engine.Trace.Count,"mixed role set unchanged remains quiet");
  ulong previous=engine.Live[A];lease.Update(new[]{B},new[]{A,C});Need(!engine.Narrow[A]&&engine.Live[A]!=previous,"role change replaces only that SID atomically");
  Need(MinecraftNativeInboundEngine.BuildConditions(new IntPtr(1),IntPtr.Zero,false).Length==2,"legacy source keeps exactly native SID+IS_LOOPBACK conditions");
  Need(MinecraftNativeInboundEngine.BuildFilter(IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,2).count==2,"legacy filter does not inherit gateway constraints");
  var conflictLease=lease;Throws(()=>conflictLease.Update(new[]{A},new[]{A}));Need(engine.Closed,"conflicting trusted roles fail closed");
  return checks;
 }
}
'@
$combined="using System.Linq;"+[Environment]::NewLine+"using System.Reflection;"+[Environment]::NewLine+$blocks[1].Groups[1].Value+[regex]::Replace($testSource,'(?m)^using [^;]+;\r?\n','')
Add-Type -TypeDefinition $combined -ErrorAction Stop
$checks=[MinecraftInboundSelfTest]::Run()
if($SdkAbiJson){
    $native=[IO.File]::ReadAllText($SdkAbiJson)|ConvertFrom-Json
    $managed=[MinecraftNativeInboundEngine]::Layout()
    foreach($property in $native.PSObject.Properties){if($managed[$property.Name] -ne $property.Value){throw ('SDK ABI mismatch: '+$property.Name)}}
}
if($text -match 'LoopbackExempt\s+-a\b|NetworkIsolationSetAppContainerConfig|ProcessStartInfo'){
    throw 'Broker must not start per-SID helpers or create outbound exemptions'
}
[ordered]@{passed=$checks;nativeEngineOpened=$false;firewallChanges=$false;sdkAbiCompared=[bool]$SdkAbiJson;multiSidAtomic=$true}|ConvertTo-Json -Compress
