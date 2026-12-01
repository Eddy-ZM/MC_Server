"""Exercise the real broker reconciler without opening Windows filtering APIs."""
import json
import os
from pathlib import Path
import subprocess
import unittest


@unittest.skipUnless(os.name=='nt','Windows PowerShell ABI tests')
class NativeBrokerTests(unittest.TestCase):
    def test_transactional_multi_sid_reconciler_and_sdk_layout(self):
        here=Path(__file__).resolve().parent
        roots=(here.parent,here.parent/'scripts')
        scripts=next(root for root in roots if (root/'test-import-broker-wfp.ps1').is_file())
        executable=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result=subprocess.run([str(executable),'-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
            '-File',str(scripts/'test-import-broker-wfp.ps1'),'-BrokerPath',str(scripts/'import-network-broker.ps1'),
            '-SdkAbiJson',str(scripts/'broker-wfp-abi.json')],capture_output=True,text=True,timeout=90)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        report=json.loads(result.stdout.strip().splitlines()[-1])
        self.assertGreaterEqual(report['passed'],50)
        self.assertFalse(report['nativeEngineOpened']);self.assertFalse(report['firewallChanges'])
        self.assertTrue(report['sdkAbiCompared']);self.assertTrue(report['multiSidAtomic'])


if __name__=='__main__':unittest.main()
