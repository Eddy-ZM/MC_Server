"""Execute the real PowerShell policy with every firewall cmdlet mocked."""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


MOCKS=r'''
$ErrorActionPreference='Stop'
$script:Rules=@{};$script:NewCalls=0;$script:SetCalls=0;$script:Corrupt='';$script:Target=''
function Test-Corrupt($Rule) {return -not $script:Target -or $Rule.Name -like ('*'+$script:Target)}
function Get-NetFirewallRule {
 param($Name,$ErrorAction)
 if($script:Rules.ContainsKey($Name)){
  $copy=$script:Rules[$Name].PSObject.Copy()
  if(Test-Corrupt $copy){switch($script:Corrupt){
   'profile' {$copy.Profile='Domain'}
   'enabled' {$copy.Enabled='False'}
   'action' {$copy.Action=$(if($copy.Action -eq 'Allow'){'Block'}else{'Allow'})}
   'direction' {$copy.Direction='Outbound'}
   'group' {$copy.Group='Foreign application'}
  }}
  return $copy
 }
 if($ErrorAction -eq 'Stop'){throw 'Mock rule missing'}
}
function New-NetFirewallRule {
 param($Name,$DisplayName,$Group,$Enabled,$Action,$Direction,$Profile,$Program,$Protocol,$RemoteAddress,$LocalAddress='Any',$LocalPort='Any',$RemotePort='Any')
 $script:NewCalls++
 $rule=[pscustomobject]@{Name=$Name;Group=$Group;Enabled=$Enabled;Action=$Action;Direction=$Direction;Profile=$Profile;Program=$Program;Protocol=$Protocol;RemoteAddress=@($RemoteAddress);LocalAddress=@($LocalAddress);LocalPort=@($LocalPort);RemotePort=@($RemotePort)}
 $script:Rules[$Name]=$rule;return $rule
}
function Set-NetFirewallRule {
 param($Name,$Enabled,$Action,$Direction,$Profile,$Program,$Protocol,$RemoteAddress,$LocalAddress='Any',$LocalPort='Any',$RemotePort='Any')
 $script:SetCalls++
 $rule=$script:Rules[$Name]
 $rule.Enabled=$Enabled;$rule.Action=$Action;$rule.Direction=$Direction;$rule.Profile=$Profile;$rule.Program=$Program;$rule.Protocol=$Protocol;$rule.RemoteAddress=@($RemoteAddress)
 $rule.LocalAddress=@($LocalAddress);$rule.LocalPort=@($LocalPort);$rule.RemotePort=@($RemotePort)
 return $rule
}
function Get-NetFirewallApplicationFilter {
 param([Parameter(ValueFromPipeline)]$InputObject)
 process {return [pscustomobject]@{Program=$(if((Test-Corrupt $InputObject) -and $script:Corrupt -eq 'program'){'C:\foreign\java.exe'}else{$InputObject.Program})}}
}
function Get-NetFirewallAddressFilter {
 param([Parameter(ValueFromPipeline)]$InputObject)
 process {
  if($script:Corrupt -eq 'normalized-loopback' -and $InputObject.Name -like '*-AllowLoopbackInbound'){return [pscustomobject]@{RemoteAddress=@('127.0.0.1/32');LocalAddress=@('127.0.0.1/255.255.255.255')}}
  return [pscustomobject]@{RemoteAddress=$(if((Test-Corrupt $InputObject) -and $script:Corrupt -eq 'address'){@('Any')}else{$InputObject.RemoteAddress});LocalAddress=$(if((Test-Corrupt $InputObject) -and $script:Corrupt -eq 'local-address'){@('Any')}else{$InputObject.LocalAddress})}
 }
}
function Get-NetFirewallPortFilter {
 param([Parameter(ValueFromPipeline)]$InputObject)
 process {return [pscustomobject]@{Protocol=$(if((Test-Corrupt $InputObject) -and $script:Corrupt -eq 'protocol'){'UDP'}else{$InputObject.Protocol});LocalPort=$(if((Test-Corrupt $InputObject) -and $script:Corrupt -eq 'local-port'){'Any'}else{$InputObject.LocalPort});RemotePort=$(if((Test-Corrupt $InputObject) -and $script:Corrupt -eq 'remote-port'){'443'}else{$InputObject.RemotePort})}}
}
'''


@unittest.skipUnless(os.name=='nt','Windows PowerShell policy')
class GatewayNetworkPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=self.enterContext(tempfile.TemporaryDirectory(prefix='mc-gateway-firewall-policy-'))
        self.root=Path(self.temp).resolve();self.runtime_root=self.root/'runtimes'
        self.runtimes={}
        for number in (8,17,21,25):
            java=self.runtime_root/('java'+str(number))/'bin'/'java.exe';java.parent.mkdir(parents=True);java.write_bytes(b'ordinary-nonexecutable-test-fixture')
            self.runtimes['java'+str(number)]=str(java)
        work=Path(__file__).resolve().parent.parent
        # Source workspace keeps scripts beside panel-src; the public package
        # keeps tests/ and scripts/ beside panel/. Neither depends on cwd.
        candidates=(work/'gateway-network-policy.ps1',work/'scripts'/'gateway-network-policy.ps1',Path(__file__).resolve().parent/'scripts'/'gateway-network-policy.ps1')
        self.policy=next((path for path in candidates if path.is_file()),candidates[0])
        self.assertTrue(self.policy.is_file())

    @staticmethod
    def quote(value):return "'"+str(value).replace("'","''")+"'"

    def run_policy(self,body):
        script=self.root/'policy-fixture.ps1'
        setup='\n. '+self.quote(self.policy)+'\n$runtimeRoot='+self.quote(self.runtime_root)+'\n$runtimes='+self.quote(json.dumps(self.runtimes))+' | ConvertFrom-Json\n'
        script.write_text(MOCKS+setup+body,'utf-8-sig')
        executable=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result=subprocess.run([str(executable),'-NoProfile','-ExecutionPolicy','Bypass','-File',str(script)],capture_output=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        return json.loads(result.stdout)

    def test_all_runtimes_are_exact_inbound_blocks_and_idempotent(self):
        result=self.run_policy(r'''
$first=@(Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot)
$second=@(Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot)
[ordered]@{first=$first;second=$second;created=$script:NewCalls;updated=$script:SetCalls;rules=@($script:Rules.Values)} | ConvertTo-Json -Depth 8 -Compress
''')
        self.assertEqual(result['created'],8);self.assertEqual(result['updated'],8);self.assertEqual(result['first'],result['second'])
        self.assertEqual({rule['Program'] for rule in result['rules']},set(self.runtimes.values()))
        for rule in result['rules']:
            self.assertEqual(rule['Group'],'Minecraft Gateway Backend Containment')
            if rule['Action']=='Allow':
                self.assertTrue(rule['Name'].endswith('-AllowLoopbackInbound'))
                self.assertEqual((rule['Enabled'],rule['Direction'],rule['Profile'],rule['Protocol']),('True','Inbound','Any','TCP'))
                self.assertEqual(rule['LocalAddress'],['127.0.0.1']);self.assertEqual(rule['RemoteAddress'],['127.0.0.1'])
                self.assertEqual(rule['LocalPort'],['32000-65535']);self.assertEqual(rule['RemotePort'],['Any']);continue
            self.assertEqual((rule['Enabled'],rule['Direction'],rule['Action'],rule['Profile'],rule['Protocol']),('True','Inbound','Block','Any','Any'))
            self.assertEqual(set(rule['RemoteAddress']),{'0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::/1','8000::/1'})
            ranges=[value.split('-') for value in rule['RemoteAddress'] if '-' in value]
            blocked=lambda value:any(int(ipaddress.ip_address(a))<=int(ipaddress.ip_address(value))<=int(ipaddress.ip_address(b)) for a,b in ranges)
            for allowed in ('127.0.0.0','127.0.0.1','127.2.3.4','127.255.255.255'):self.assertFalse(blocked(allowed))
            for denied in ('0.0.0.0','100.100.100.100','126.255.255.255','128.0.0.0','192.168.1.1','255.255.255.255'):self.assertTrue(blocked(denied))
            ipv6=[ipaddress.ip_network(value) for value in rule['RemoteAddress'] if ':' in value]
            self.assertEqual(sum(network.num_addresses for network in ipv6),2**128)
            self.assertFalse(ipv6[0].overlaps(ipv6[1]))
            for address in ('::','::1','2001:db8::1','fc00::1','fe80::1','ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'):
                self.assertTrue(any(ipaddress.ip_address(address) in network for network in ipv6))

    def test_outside_root_and_non_java_runtime_rejected_without_mutation(self):
        outside=self.root/'foreign'/'java.exe';outside.parent.mkdir();outside.write_bytes(b'not-executed')
        other=self.runtime_root/'java21'/'bin'/'cmd.exe';other.write_bytes(b'not-executed')
        for path in (outside,other):
            self.runtimes={'java21':str(path)}
            result=self.run_policy("$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true};@{failed=$failed;created=$script:NewCalls;updated=$script:SetCalls} | ConvertTo-Json -Compress")
            self.assertEqual(result,{'failed':True,'created':0,'updated':0})

    def test_runtime_name_and_empty_registration_fail_closed(self):
        for runtimes in ({},{'foreign':next(iter(self.runtimes.values()))}):
            self.runtimes=runtimes
            result=self.run_policy("$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true};@{failed=$failed;created=$script:NewCalls} | ConvertTo-Json -Compress")
            self.assertEqual(result,{'failed':True,'created':0})

    def test_same_rule_name_with_foreign_group_is_never_changed(self):
        result=self.run_policy(r'''
$script:Rules['MinecraftImport-Gateway-java8-LoopbackOnly']=[pscustomobject]@{Name='MinecraftImport-Gateway-java8-LoopbackOnly';Group='Foreign application'}
$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true}
@{failed=$failed;created=$script:NewCalls;updated=$script:SetCalls;group=$script:Rules['MinecraftImport-Gateway-java8-LoopbackOnly'].Group} | ConvertTo-Json -Compress
''')
        self.assertEqual(result,{'failed':True,'created':0,'updated':0,'group':'Foreign application'})

    def test_wrong_program_or_address_readback_never_passes_verification(self):
        for corruption in ('program','address'):
            result=self.run_policy("$script:Corrupt="+self.quote(corruption)+";$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true};@{failed=$failed} | ConvertTo-Json -Compress")
            self.assertTrue(result['failed'])

    def test_tampered_profile_protocol_and_rule_state_readback_are_rejected(self):
        for corruption in ('profile','protocol','enabled','action','direction'):
            with self.subTest(corruption=corruption):
                result=self.run_policy("$script:Corrupt="+self.quote(corruption)+";$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true};@{failed=$failed} | ConvertTo-Json -Compress")
                self.assertTrue(result['failed'])

    def test_parent_junction_cannot_escape_dedicated_runtime_root(self):
        foreign=self.root/'foreign';(foreign/'bin').mkdir(parents=True);(foreign/'bin'/'java.exe').write_bytes(b'not-executed')
        junction=self.runtime_root/'redirected'
        self.runtimes={'java21':str(junction/'bin'/'java.exe')}
        result=self.run_policy('New-Item -ItemType Junction -Path '+self.quote(junction)+' -Target '+self.quote(foreign)+" | Out-Null\n$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true};@{failed=$failed;created=$script:NewCalls} | ConvertTo-Json -Compress")
        self.assertEqual(result,{'failed':True,'created':0})

    def test_loopback_allow_filter_tampering_never_passes(self):
        for corruption in ('program','address','local-address','local-port','remote-port','protocol','profile','enabled','action','direction','group'):
            with self.subTest(corruption=corruption):
                result=self.run_policy("$script:Target='-AllowLoopbackInbound';$script:Corrupt="+self.quote(corruption)+";$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true};@{failed=$failed} | ConvertTo-Json -Compress")
                self.assertTrue(result['failed'])

    def test_loopback_allow_accepts_equivalent_single_host_normalization(self):
        result=self.run_policy("$script:Corrupt='normalized-loopback';$names=@(Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot);@{count=$names.Count} | ConvertTo-Json -Compress")
        self.assertEqual(result['count'],8)

    def test_loopback_allow_foreign_rule_identity_is_preserved(self):
        result=self.run_policy(r'''
$name='MinecraftImport-Gateway-java8-AllowLoopbackInbound'
$script:Rules[$name]=[pscustomobject]@{Name=$name;Group='Foreign application'}
$failed=$false;try {Set-MinecraftGatewayInboundPolicy -Runtimes $runtimes -RuntimeRoot $runtimeRoot | Out-Null}catch {$failed=$true}
@{failed=$failed;group=$script:Rules[$name].Group;updated=$script:SetCalls} | ConvertTo-Json -Compress
''')
        self.assertEqual(result,{'failed':True,'group':'Foreign application','updated':0})


if __name__=='__main__':unittest.main()
