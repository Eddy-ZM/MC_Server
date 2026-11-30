import json
import subprocess
import unittest
from unittest.mock import Mock,patch
from tailscale_devices import TailscaleDevices,DeviceIdentityUnavailable


class TailscaleDeviceTests(unittest.TestCase):
    def result(self,**updates):
        node={'ID':'node-stable-1','HostName':'Example computer','OS':'windows','TailscaleIPs':['100.64.1.2']}
        node.update(updates)
        return Mock(stdout=json.dumps({'BackendState':'Running','Self':{},'Peer':{'public-key':node}}).encode())

    def test_trusts_verified_node_not_ip_as_identity_and_caches_without_mutable_alias(self):
        resolver=TailscaleDevices('trusted-tailscale.exe')
        with patch('tailscale_devices.subprocess.run',return_value=self.result()) as run:
            first=resolver.resolve('100.64.1.2')
            self.assertEqual(first['key'],'tailscale:node-stable-1')
            first['tailscale']['hostname']='changed'
            self.assertEqual(resolver.resolve('100.64.1.2')['tailscale']['hostname'],'Example computer')
        self.assertEqual(run.call_count,1)
        self.assertEqual(run.call_args.args[0],['trusted-tailscale.exe','status','--json'])

    def test_same_device_changed_ip_keeps_stable_key_and_reused_ip_changes_key(self):
        resolver=TailscaleDevices()
        with patch('tailscale_devices.subprocess.run',return_value=self.result()):
            first=resolver.resolve('100.64.1.2')
        with patch('tailscale_devices.subprocess.run',return_value=self.result(TailscaleIPs=['100.64.1.3'])):
            second=resolver.resolve('100.64.1.3')
        self.assertEqual(first['key'],second['key'])
        resolver.checked_at=0
        with patch('tailscale_devices.subprocess.run',return_value=self.result(ID='different-node')):
            self.assertNotEqual(first['key'],resolver.resolve('100.64.1.2')['key'])

    def test_unverified_local_lan_unknown_or_failed_status_never_falls_back_to_ip(self):
        resolver=TailscaleDevices()
        for ip in ('192.168.1.1','invalid'):
            with self.assertRaises(DeviceIdentityUnavailable):resolver.resolve(ip)
        for failure in (OSError(),subprocess.TimeoutExpired('tailscale',5)):
            with patch('tailscale_devices.subprocess.run',side_effect=failure),self.assertRaises(DeviceIdentityUnavailable):
                resolver.resolve('100.64.1.2')
        with patch('tailscale_devices.subprocess.run',return_value=self.result()),self.assertRaises(DeviceIdentityUnavailable):
            resolver.resolve('100.64.9.9')

    def test_self_node_is_resolved_for_host_tailscale_address(self):
        data={'BackendState':'Running','Self':{'ID':'self-node','HostName':'host','OS':'windows','TailscaleIPs':['100.64.1.9']},'Peer':{}}
        with patch('tailscale_devices.subprocess.run',return_value=Mock(stdout=json.dumps(data).encode())):
            self.assertEqual(TailscaleDevices().resolve('100.64.1.9')['key'],'tailscale:self-node')
            self.assertEqual(TailscaleDevices().resolve('127.0.0.1')['key'],'tailscale:self-node')
