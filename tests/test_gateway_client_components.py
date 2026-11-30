import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import gateway_client_components as module


class ClientComponentTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.jar=self.root/'selector-forge-1.20.1.jar'
        self.meta={'component':module.COMPONENT,'protocol':1,'minecraft':'1.20.1','loader':'forge','version':'1.1.0'}
        with zipfile.ZipFile(self.jar,'w') as archive:archive.writestr(module.MARKER,json.dumps(self.meta))
        self.item={'minecraft':'1.20.1','loader':'forge','filename':self.jar.name,'sha256':hashlib.sha256(self.jar.read_bytes()).hexdigest()}
        self.catalog={'schema':1,'components':[self.item]}
        self.save()

    def save(self):
        (self.root/'catalog.json').write_text(json.dumps(self.catalog),'utf-8')

    def test_exact_mc_loader_and_marker_are_required(self):
        self.assertEqual(module.select_component('1.20.1','forge',root=self.root)['path'],str(self.jar))
        self.assertIsNone(module.select_component('1.21.1','forge',root=self.root))
        self.assertIsNone(module.select_component('1.20.1','fabric',root=self.root))
        with self.assertRaises(module.ClientComponentError):module.select_component('1.21.1','forge',root=self.root,required=True)

    def test_tampered_or_path_escaped_artifact_is_not_usable(self):
        self.jar.write_bytes(self.jar.read_bytes()+b'changed')
        with self.assertRaises(module.ClientComponentError):module.select_component('1.20.1','forge',root=self.root)
        self.item['filename']='../outside.jar';self.save()
        with self.assertRaises(module.ClientComponentError):module.select_component('1.20.1','forge',root=self.root)

    def test_client_export_preserves_unrelated_mods_and_replaces_own_component(self):
        other=self.root/'content.jar';other.write_bytes(b'original mod')
        mapping={'mods/content.jar':other,'mods/old-selector.jar':self.jar}
        analysis={'minecraft':'1.20.1','loader_kind':'forge','gateway_entry_required':True}
        module.add_to_client_export(analysis,mapping,root=self.root)
        self.assertEqual(mapping,{'mods/content.jar':other,'mods/'+self.jar.name:self.jar})
        self.assertEqual(other.read_bytes(),b'original mod')

    def test_missing_registry_remains_optional_until_gateway_is_required(self):
        (self.root/'catalog.json').unlink()
        self.assertIsNone(module.select_component('1.20.1','forge',root=self.root))
        with self.assertRaises(module.ClientComponentError):module.select_component('1.20.1','forge',root=self.root,required=True)

    def test_duplicate_profile_and_wrong_jar_marker_are_rejected(self):
        self.catalog['components'].append(dict(self.item));self.save()
        with self.assertRaises(module.ClientComponentError):module.select_component('1.20.1','forge',root=self.root)

    def archive(self,*,loader='forge-47.4.0',extra=None):
        source=self.root/'client.zip'
        manifest={'manifestType':'minecraftModpack','minecraft':{'version':'1.20.1','modLoaders':[{'id':loader,'primary':True}]},'overrides':'overrides'}
        with zipfile.ZipFile(source,'w',zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json',json.dumps(manifest))
            archive.writestr('overrides/mods/content.jar',b'original mod')
            archive.writestr('overrides/config/game.cfg',b'original config')
            for name,data in (extra or {}).items():archive.writestr(name,data)
        return source

    def test_archive_upgrade_keeps_every_original_byte_and_manifest(self):
        source=self.archive(extra={'overrides/mods/old-selector.jar':self.jar.read_bytes()})
        before=source.read_bytes();destination=self.root/'new.zip'
        report=module.upgrade_client_archive(source,destination,root=self.root)
        self.assertEqual(source.read_bytes(),before)
        with zipfile.ZipFile(source) as old,zipfile.ZipFile(destination) as new:
            for name in ('manifest.json','overrides/mods/content.jar','overrides/config/game.cfg'):
                self.assertEqual(new.read(name),old.read(name))
            self.assertNotIn('overrides/mods/old-selector.jar',new.namelist())
            self.assertEqual(new.read('overrides/mods/'+self.jar.name),self.jar.read_bytes())
            self.assertIsNone(new.testzip())
        self.assertEqual(report['sha256'],hashlib.sha256(destination.read_bytes()).hexdigest())

    def test_archive_upgrade_rejects_unknown_loader_without_output(self):
        destination=self.root/'new.zip'
        with self.assertRaises(module.ClientComponentError):module.upgrade_client_archive(self.archive(loader='fabric-0.16.9'),destination,root=self.root)
        self.assertFalse(destination.exists())

    def test_archive_upgrade_does_not_replace_unrelated_component_named_file(self):
        source=self.archive(extra={'overrides/mods/'+self.jar.name:b'unrelated'})
        with self.assertRaises(module.ClientComponentError):module.upgrade_client_archive(source,self.root/'new.zip',root=self.root)

    def test_archive_upgrade_never_deletes_existing_destination(self):
        destination=self.root/'new.zip';destination.write_bytes(b'protected')
        with self.assertRaises(module.ClientComponentError):module.upgrade_client_archive(self.archive(),destination,root=self.root)
        self.assertEqual(destination.read_bytes(),b'protected')
        self.catalog['components']=[self.item]
        with zipfile.ZipFile(self.jar,'w') as archive:archive.writestr(module.MARKER,json.dumps(dict(self.meta,loader='fabric')))
        self.item['sha256']=hashlib.sha256(self.jar.read_bytes()).hexdigest();self.save()
        with self.assertRaises(module.ClientComponentError):module.select_component('1.20.1','forge',root=self.root)


if __name__=='__main__':unittest.main()
