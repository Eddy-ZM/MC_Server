import hashlib
import http.server
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from downloads import DownloadCatalog
from panel import format_log_dates


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = b'PK' + bytes(range(256)) * 10000
        (self.root / 'test-client.zip').write_bytes(self.data)
        self.meta = {'filename':'test-client.zip','name':'Test Client','version':'1.0',
                     'size':len(self.data),'sha256':hashlib.sha256(self.data).hexdigest()}
        self.publish()
        self.catalog = DownloadCatalog(self.root)

    def publish(self):
        (self.root / 'catalog.json').write_text(json.dumps({'packages':{'test':self.meta}}),'utf-8')

    def handler(self, range_value=None, if_range=None):
        handler = Mock()
        handler.wfile = io.BytesIO()
        handler.headers = {}
        if range_value:
            handler.headers['Range'] = range_value
        if if_range:
            handler.headers['If-Range'] = if_range
        return handler

    def test_public_metadata_has_no_local_path(self):
        items = self.catalog.public_list()
        self.assertEqual(items[0]['download_url'], '/api/downloads/test')
        self.assertNotIn('filename', items[0])
        self.assertNotIn(str(self.root), json.dumps(items))

    def test_full_download_and_bounded_writes(self):
        handler = self.handler()
        chunks = []
        handler.wfile = Mock()
        handler.wfile.write.side_effect = lambda data: chunks.append(data)
        self.catalog.serve(handler,'test')
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(b''.join(chunks),self.data)
        self.assertLessEqual(max(map(len,chunks)),1024*1024)
        self.assertIn(('Content-Disposition','attachment; filename="test-client.zip"'),[c.args for c in handler.send_header.call_args_list])

    def test_head_has_length_and_no_body(self):
        handler=self.handler('bytes=0-9')
        self.catalog.serve(handler,'test',head_only=True)
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(handler.wfile.getvalue(),b'')
        self.assertIn(('Content-Length',str(len(self.data))),[c.args for c in handler.send_header.call_args_list])

    def test_range_suffix_and_open_ended(self):
        for value,expected in [('bytes=2-11',self.data[2:12]),('bytes=-17',self.data[-17:]),('bytes=2560000-',self.data[2560000:])]:
            with self.subTest(value=value):
                handler=self.handler(value)
                self.catalog.serve(handler,'test')
                handler.send_response.assert_called_once_with(206)
                self.assertEqual(handler.wfile.getvalue(),expected)

    def test_invalid_range_is_416(self):
        for value in ('bytes=9-1','bytes=999999999-','bytes=-0','bytes=0-1,3-4','bytes=-','bytes='+'9'*5000+'-'):
            with self.subTest(value=value[:40]):
                handler=self.handler(value)
                self.catalog.serve(handler,'test')
                handler.send_response.assert_called_once_with(416)
                self.assertEqual(handler.wfile.getvalue(),b'')

    def test_if_range_mismatch_returns_full_file(self):
        handler=self.handler('bytes=0-9','"old-checksum"')
        self.catalog.serve(handler,'test')
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(handler.wfile.getvalue(),self.data)

    def test_unknown_and_traversal_cannot_open_files(self):
        for key in ('unknown','../test','test.zip','catalog.json'):
            handler=self.handler()
            self.catalog.serve(handler,key)
            self.assertEqual(handler.respond.call_args.args[0],404)
            handler.send_response.assert_not_called()

    def test_catalog_cannot_escape_or_serve_non_zip(self):
        for name in ('../outside.zip','secret.json','C:\\secret.zip','bad\nname.zip'):
            self.meta['filename']=name
            self.publish()
            self.catalog.stamp=None
            self.assertEqual(self.catalog.public_list(),[])

    def test_changed_size_hides_and_rejects_download(self):
        self.catalog.public_list()
        (self.root/'test-client.zip').write_bytes(b'changed')
        handler=self.handler()
        self.catalog.serve(handler,'test')
        self.assertEqual(handler.respond.call_args.args[0],404)

    def test_cancelled_transfer_releases_capacity(self):
        handler=self.handler()
        handler.wfile=Mock()
        handler.wfile.write.side_effect=BrokenPipeError()
        self.catalog.serve(handler,'test')
        good=self.handler()
        self.catalog.serve(good,'test')
        self.assertEqual(good.wfile.getvalue(),self.data)


class DateTests(unittest.TestCase):
    def test_formats_chinese_english_and_iso_dates(self):
        self.assertEqual(format_log_dates('[2410月2026 12:34:56]'),'[24/10/2026 12:34:56]')
        self.assertEqual(format_log_dates('[24Nov2026 12:34:56]'),'[24/11/2026 12:34:56]')
        self.assertEqual(format_log_dates('[2026-11-24 12:34:56]'),'[24/11/2026 12:34:56]')
        self.assertEqual(format_log_dates('[01Feb2026]'),'[01/02/2026]')

    def test_invalid_and_time_only_dates_stay_unchanged(self):
        for text in ('[12:34:56]','[31Feb2026]','[2026-99-99]','[24/11/2026]'):
            self.assertEqual(format_log_dates(text),text)


if __name__=='__main__':
    unittest.main()
