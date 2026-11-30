"""Resolve the actual TCP source to a verified node in the local Tailscale map."""
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time


class DeviceIdentityUnavailable(ValueError):
    pass


class TailscaleDevices:
    def __init__(self, executable=None):
        self.executable = str(executable or Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'Tailscale'/'tailscale.exe')
        self.lock = threading.RLock()
        self.checked_at = 0
        self.nodes = {}

    def resolve(self, address):
        try:
            address = str(ipaddress.ip_address(address))
            local = ipaddress.ip_address(address).is_loopback
            if not local and ipaddress.ip_address(address) not in ipaddress.ip_network('100.64.0.0/10'):
                raise ValueError()
        except ValueError:
            raise DeviceIdentityUnavailable('须通过 Tailscale 或主机本地连接后登录。') from None
        with self.lock:
            now = time.monotonic()
            if now-self.checked_at > 5 or address not in self.nodes:
                # No shell or user-controlled command arguments. Never trust a
                # claimed device ID, forwarded header, hostname or source IP alone.
                try:
                    result = subprocess.run([self.executable,'status','--json'],capture_output=True,timeout=5,
                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),check=True)
                    if len(result.stdout)>4*1024**2:
                        raise ValueError()
                    data=json.loads(result.stdout)
                    if data.get('BackendState')!='Running' or not isinstance(data.get('Peer',{}),dict):
                        raise ValueError()
                    nodes={}
                    for node in [data.get('Self',{}),*data.get('Peer',{}).values()]:
                        if not isinstance(node,dict):continue
                        stable=str(node.get('ID') or node.get('NodeID') or '')
                        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',stable):continue
                        for candidate in node.get('TailscaleIPs',[]):
                            try:ip=str(ipaddress.ip_address(candidate))
                            except ValueError:continue
                            identity={'key':'tailscale:'+stable,'tailscale':{
                                'node_id':stable,'hostname':str(node.get('HostName',''))[:128],
                                'os':str(node.get('OS',''))[:64],'ip':ip}}
                            if ip in nodes and nodes[ip]['key']!=identity['key']:
                                raise ValueError()
                            nodes[ip]=identity
                            if node is data.get('Self'):
                                nodes['127.0.0.1']=identity
                                nodes['::1']=identity
                    self.nodes,self.checked_at=nodes,now
                except (OSError,subprocess.SubprocessError,ValueError,TypeError):
                    self.nodes={};self.checked_at=0
                    raise DeviceIdentityUnavailable('暂时无法核实 Tailscale 设备身份，请稍后重试或联系管理员。') from None
            identity=self.nodes.get(address)
            if identity is None:
                raise DeviceIdentityUnavailable('未能核实此 Tailscale 设备，请联系管理员。')
            return {'key':identity['key'],'tailscale':dict(identity['tailscale'])}
