"""Measured progress using temporary verified files and intercepted downloads."""
import io
from pathlib import Path
import unittest
from unittest import mock

import gateway_components as components
import gateway_instances as instances
from gateway_progress import CopyProgress, ProgressReporter
import test_gateway_components as component_fixtures
import test_gateway_instances as instance_fixtures


class ReporterTests(unittest.TestCase):
    def test_measured_ratio_and_unknown_totals_are_distinct(self):
        events=[];report=ProgressReporter(events.append)
        report.emit('copying','复制',completed=25,total=100,unit='bytes',force=True)
        report.emit('validating','校验',force=True)
        report.emit('downloading','下载',completed=12,total=None,unit='bytes',force=True)
        self.assertEqual(events[0]['percent'],25)
        self.assertIsNone(events[1]['percent']);self.assertIsNone(events[2]['percent'])
        self.assertEqual(events[2]['completed'],12);self.assertIsNone(events[2]['total'])

    def test_repeated_chunk_updates_are_throttled_but_phase_and_completion_are_immediate(self):
        now=[0.0];events=[];report=ProgressReporter(events.append,clock=lambda:now[0])
        for count in range(1000):report.emit('copying','复制',completed=count,total=2000,unit='bytes')
        self.assertEqual(len(events),1)
        now[0]=0.3;report.emit('copying','复制',completed=1000,total=2000,unit='bytes')
        report.emit('validating','校验',force=True)
        report.emit('copying','完成',completed=2000,total=2000,unit='bytes',finished=True,force=True)
        self.assertEqual(len(events),4);self.assertEqual(events[-1]['percent'],100)

    def test_observer_failure_cannot_break_copy_state(self):
        report=ProgressReporter(mock.Mock(side_effect=OSError('observer unavailable')))
        progress=CopyProgress(report,12,1);progress.begin('复制');progress.advance(12)
        progress.file_verified();progress.tree_verified()
        self.assertEqual((progress.completed_bytes,progress.completed_files),(12,1))

    def test_empty_files_use_verified_file_counts_and_cannot_complete_early(self):
        events=[];progress=CopyProgress(ProgressReporter(events.append),0,2)
        progress.begin('复制空文件');progress.advance(0);progress.file_verified();progress.tree_verified()
        self.assertFalse(any(event['percent']==100 for event in events))
        progress.file_verified();progress.tree_verified()
        self.assertEqual(events[-1]['unit'],'files');self.assertEqual(events[-1]['percent'],100)


class ComponentProgressTests(unittest.TestCase):
    def setUp(self):
        self.fixture=component_fixtures.DownloadTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.events=[];self.now=[0.0]
        self.enterContext(mock.patch.object(components,'ProgressReporter',side_effect=lambda callback:ProgressReporter(callback,clock=lambda:self.now[0])))

    def response(self,data,headers):
        outer=self
        class Response(io.BytesIO):
            def read(self,size=-1):
                outer.now[0]+=0.3
                return super().read(min(size,16) if size>=0 else 16)
        response=Response(data);response.headers=headers;response.geturl=lambda:self.fixture.item['url']
        opener=mock.Mock();opener.open.return_value=response
        return opener

    def fetch(self,opener):
        with mock.patch.object(components.urllib.request,'build_opener',return_value=opener):
            return components.fetch_component(self.fixture.item,self.fixture.root,progress=self.events.append,component_label='组件 1/2')

    def test_download_percentage_is_exact_bytes_and_final_state_requires_checksum(self):
        self.fetch(self.response(self.fixture.data,{'Content-Length':str(len(self.fixture.data))}))
        measured=[event for event in self.events if event['stage']=='downloading']
        self.assertGreater(len(measured),2)
        for event in measured:self.assertAlmostEqual(event['percent'],event['completed']*100/len(self.fixture.data))
        self.assertEqual(self.events[-1]['completed'],len(self.fixture.data))
        self.assertEqual(self.events[-1]['total'],len(self.fixture.data));self.assertEqual(self.events[-1]['percent'],100)
        self.assertIn('已下载并验证',self.events[-1]['message'])
        self.assertNotIn(str(self.fixture.root),str(self.events))

    def test_verified_cache_hit_is_measured_without_network(self):
        self.fetch(self.response(self.fixture.data,{}));self.events.clear()
        with mock.patch.object(components.urllib.request,'build_opener',side_effect=AssertionError('cache must avoid network')):
            components.fetch_component(self.fixture.item,self.fixture.root,progress=self.events.append)
        self.assertEqual(self.events[-1]['percent'],100);self.assertIn('缓存',self.events[-1]['message'])
        self.assertEqual(self.events[-1]['total'],len(self.fixture.data))

    def test_absent_or_invalid_length_never_invents_a_download_percentage(self):
        for raw in (None,'wrong','-1'):
            with self.subTest(raw=raw):
                # Independent cache path avoids the previous case being reused.
                cache=self.fixture.root/'fixture.jar'
                if cache.exists():cache.unlink()
                self.events.clear();headers={} if raw is None else {'Content-Length':raw}
                self.fetch(self.response(self.fixture.data,headers))
                self.assertTrue(all(event['percent'] is None for event in self.events if event['stage']=='downloading'))
                self.assertEqual(self.events[-1]['percent'],100)

    def test_failed_integrity_check_never_reports_completion_or_publishes_cache(self):
        with self.assertRaises(components.ComponentError):self.fetch(self.response(b'incorrect jar',{'Content-Length':'13'}))
        self.assertFalse(any(event['percent']==100 for event in self.events))
        self.assertFalse((self.fixture.root/'fixture.jar').exists())


class CopyProgressTests(unittest.TestCase):
    def setUp(self):
        self.fixture=instance_fixtures.GatewayInstanceTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)

    def prepare(self,events,**kwargs):
        value=self.fixture
        return instances.prepare_group(value.entry,value.snapshot,value.target,value.components,value.ports,progress=events.append,**kwargs)

    def test_group_copy_total_is_exact_for_all_runtime_world_and_template_copies(self):
        value=self.fixture;template=value.source/'world-template';template.mkdir();(template/'level.dat').write_bytes(b'template bytes')
        events=[];manifest=self.prepare(events)
        copied=[event for event in events if event['stage']=='copying' and event['percent'] is not None]
        # Count the actual files copied, excluding generated per-instance config
        # changes. The base runtime copied to each backend still has source props.
        original_scan=instances._scan_tree(value.source,skip=instances._source_skip([Path('world'),Path('First_world_backup')],set()))
        base_scan=instances._scan_tree(value.target/'base-runtime')
        world_bytes=sum(instances._scan_tree(value.source/name)['bytes'] for name in ('world','First_world_backup'))
        expected=original_scan['bytes']+base_scan['bytes']*3+world_bytes+len(b'template bytes')
        self.assertTrue(copied);self.assertTrue(all(event['total']==expected for event in copied))
        self.assertTrue(all(event['percent']==event['completed']*100/expected for event in copied))
        self.assertEqual(copied[-1]['completed'],expected);self.assertEqual(copied[-1]['percent'],100)
        messages=' '.join(event['message'] for event in events)
        for text in ('大厅运行文件','存档 #1 世界数据','存档 #2 世界数据','存档模板','一致性检查'):self.assertIn(text,messages)
        self.assertEqual(events[-1]['stage'],'complete');self.assertEqual(events[-1]['percent'],100)
        self.assertNotIn(str(value.root),str(events));self.assertEqual(manifest['status'],'prepared')

    def test_hash_failure_retains_original_and_never_claims_copy_complete(self):
        value=self.fixture;source=value.root/'copy-source';source.mkdir();(source/'saved.dat').write_bytes(b'player progress')
        scan=instances._scan_tree(source);events=[]
        progress=CopyProgress(ProgressReporter(events.append),scan['bytes'],len(scan['files']))
        with mock.patch.object(instances,'_digest',return_value='bad checksum'):
            with self.assertRaises(instances.InstanceError):instances._copy_tree(source,value.root/'copy-target',progress=progress)
        self.assertFalse(any(event['percent']==100 for event in events))
        self.assertEqual((source/'saved.dat').read_bytes(),b'player progress')

    def test_failure_after_copy_reports_validation_but_never_group_complete(self):
        events=[]
        with self.assertRaises(instances.InstanceError):self.prepare(events,guard=mock.Mock(side_effect=[True,False]))
        self.assertTrue(any(event['stage']=='validating' for event in events))
        self.assertFalse(any(event['stage']=='complete' for event in events))
        self.assertFalse(self.fixture.target.exists())
        self.assertEqual(self.fixture.snapshot_files(self.fixture.source),self.fixture.original)

    def test_callback_exception_does_not_change_transaction_result(self):
        value=self.fixture
        result=instances.prepare_group(value.entry,value.snapshot,value.target,value.components,value.ports,
                                       progress=mock.Mock(side_effect=RuntimeError('observer failed')))
        self.assertEqual(result['status'],'prepared')
        self.assertEqual(value.snapshot_files(value.source),value.original)

    def test_idempotent_existing_copy_does_not_report_new_copy_work(self):
        self.prepare([]);events=[];self.prepare(events)
        self.assertFalse(any(event['stage']=='copying' for event in events))


if __name__=='__main__':unittest.main()
