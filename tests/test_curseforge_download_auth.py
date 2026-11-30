"""Offline checks for CurseForge CDN authentication and credential boundaries."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.request

import pack_prepare as prepare
from pack_analysis import PackError


class Response(io.BytesIO):
    def __init__(self,data,url):
        super().__init__(data)
        self.url=url

    def geturl(self):return self.url


class CurseForgeAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='cf-auth-test-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.key='offline-test-key-never-log'
        self.enterContext(patch.object(prepare.shutil,'disk_usage',return_value=Mock(free=100*1024**3)))

    def download(self,url,key=''):
        opener=Mock()
        opener.open.return_value=Response(b'fixture',url)
        with patch.object(prepare.urllib.request,'build_opener',return_value=opener):
            prepare.fetch(url,self.root/'artifact.jar',curseforge_api_key=key)
        return opener.open.call_args.args[0]

    def test_initial_auth_only_reaches_exact_curseforge_api_and_cdn_hosts(self):
        for host in sorted(prepare.CURSEFORGE_AUTH_HOSTS):
            with self.subTest(host=host):
                path=self.root/'artifact.jar'
                if path.exists():path.unlink()
                request=self.download('https://'+host+'/fixture.jar',self.key)
                self.assertEqual(request.get_header('X-api-key'),self.key)
                self.assertNotIn(self.key,request.full_url)

    def test_other_supported_sources_receive_no_key(self):
        for host in ('cdn.modrinth.com','libraries.minecraft.net'):
            with self.subTest(host=host):
                path=self.root/'artifact.jar'
                if path.exists():path.unlink()
                request=self.download('https://'+host+'/fixture.jar',self.key)
                self.assertIsNone(request.get_header('X-api-key'))

    def test_unsupported_initial_url_never_opens_network(self):
        with patch.object(prepare.urllib.request,'build_opener') as network:
            for url in ('https://edge.forgecdn.net.evil.invalid/f.jar','https://evil.invalid/f.jar'):
                with self.subTest(url=url),self.assertRaises(PackError):
                    prepare.fetch(url,self.root/'artifact.jar',curseforge_api_key=self.key)
        network.assert_not_called()

    def redirect(self,source,target,key=True):
        request=urllib.request.Request(source)
        if key:request.add_header('x-api-key',self.key)
        return prepare.OfficialRedirects().redirect_request(request,None,302,'Found',{},target)

    def test_redirect_between_trusted_curseforge_hosts_keeps_key(self):
        redirected=self.redirect('https://mediafilez.forgecdn.net/a','https://edge.forgecdn.net/b')
        self.assertEqual(redirected.get_header('X-api-key'),self.key)

    def test_redirect_to_other_supported_host_strips_key_permanently(self):
        redirected=self.redirect('https://edge.forgecdn.net/a','https://cdn.modrinth.com/b')
        self.assertIsNone(redirected.get_header('X-api-key'))
        final=prepare.OfficialRedirects().redirect_request(redirected,None,302,'Found',{},'https://edge.forgecdn.net/c')
        self.assertIsNone(final.get_header('X-api-key'))

    def test_redirect_from_non_curseforge_host_cannot_carry_key(self):
        redirected=self.redirect('https://cdn.modrinth.com/a','https://edge.forgecdn.net/b')
        self.assertIsNone(redirected.get_header('X-api-key'))

    def test_redirect_to_untrusted_host_is_rejected(self):
        with self.assertRaises(PackError):
            self.redirect('https://edge.forgecdn.net/a','https://evil.invalid/b')

    def test_missing_key_keeps_existing_download_behavior(self):
        self.assertIsNone(self.download('https://edge.forgecdn.net/a').get_header('X-api-key'))

    def test_verified_cache_needs_no_network_even_with_key(self):
        target=self.root/'cached.jar'
        target.write_bytes(b'cached')
        with patch.object(prepare.urllib.request,'build_opener') as network:
            result=prepare.fetch('https://edge.forgecdn.net/a',target,
                {'sha1':hashlib.sha1(b'cached').hexdigest()},curseforge_api_key=self.key)
        self.assertEqual(result,target)
        network.assert_not_called()

    def materialize(self,download_url):
        destination=self.root/'prepared'
        (destination/'mods').mkdir(parents=True)
        artifact=self.root/'cached.jar'
        artifact.write_bytes(b'fixture')
        meta={'fileName':'fixture.jar','hashes':[{'algo':1,'value':hashlib.sha1(b'fixture').hexdigest()}],
              'fileLength':7,'downloadUrl':download_url}
        opener=Mock()
        opener.open.return_value=Response(json.dumps({'data':meta}).encode(),'https://api.curseforge.com/v1/mods/1/files/2')
        notify=Mock()
        stdout,stderr=io.StringIO(),io.StringIO()
        with patch.object(prepare,'resolve_references',return_value={'warnings':[],'bundled':0,'missing':[{'project_id':1,'file_id':2}]}),\
                patch.dict(prepare.os.environ,{'CURSEFORGE_API_KEY':self.key}),\
                patch.object(prepare.urllib.request,'build_opener',return_value=opener),\
                patch.object(prepare,'matches_file',return_value=False),\
                patch.object(prepare,'fetch',return_value=artifact) as fetch,\
                contextlib.redirect_stdout(stdout),contextlib.redirect_stderr(stderr):
            prepare.materialize_manifest({'references':[{'project_id':1,'file_id':2}]},self.root,destination,self.root/'cache',notify)
        self.assertNotIn(self.key,stdout.getvalue()+stderr.getvalue()+str(notify.call_args_list))
        self.assertEqual(opener.open.call_args.args[0].get_header('X-api-key'),self.key)
        self.assertTrue((destination/'mods'/'fixture.jar').is_file())
        return fetch

    def test_manifest_passes_metadata_key_to_cdn_download_without_logging(self):
        fetch=self.materialize('https://edge.forgecdn.net/files/1/2/fixture.jar')
        self.assertEqual(fetch.call_args.kwargs,{'curseforge_api_key':self.key})

    def test_no_download_url_reports_manual_completion_without_key(self):
        with self.assertRaises(PackError) as error:
            self.materialize(None)
        self.assertIn('第三方下载地址',str(error.exception))
        self.assertNotIn(self.key,str(error.exception))

    def test_complete_bundled_manifest_does_not_need_api_key_or_network(self):
        destination=self.root/'prepared'
        (destination/'mods').mkdir(parents=True)
        with patch.object(prepare,'resolve_references',return_value={'warnings':[],'bundled':1,'missing':[]}),\
                patch.object(prepare.urllib.request,'build_opener') as network,\
                patch.dict(prepare.os.environ,{},clear=True):
            prepare.materialize_manifest({'references':[{'project_id':1,'file_id':2}]},self.root,destination,self.root/'cache',Mock())
        network.assert_not_called()


if __name__=='__main__':unittest.main()
