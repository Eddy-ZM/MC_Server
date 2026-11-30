"""Original-byte encoding tests contain synthetic records, never player logs."""
import codecs
import unittest

from log_encoding import decode_log_bytes


class LogEncodingTests(unittest.TestCase):
    def test_utf8_chinese_ascii_and_emoji(self):
        text = '[12:00:00] 服务器已保存并关闭。玩家退出 🐱\r\n'
        self.assertEqual(decode_log_bytes(text.encode('utf-8')),text)

    def test_utf8_bom_and_empty_input(self):
        self.assertEqual(decode_log_bytes(codecs.BOM_UTF8+'启动成功\n'.encode()),'启动成功\n')
        self.assertEqual(decode_log_bytes(b''),'')
        self.assertEqual(decode_log_bytes(codecs.BOM_UTF8),'')

    def test_gbk_and_gb18030_chinese(self):
        text = '[INFO] 服务器将在一分钟后保存并关闭。\r\n'
        for encoding in ('gbk','gb18030'):
            with self.subTest(encoding=encoding):
                self.assertEqual(decode_log_bytes(text.encode(encoding)),text)
        extended = '扩展字符𠀀与表情😀\n'
        self.assertEqual(decode_log_bytes(extended.encode('gb18030')),extended)

    def test_utf16_boms_and_explicit_endian_hints(self):
        text = '[INFO] 中文记录😀\r\n下一行\n'
        for encoding,bom in (('utf-16-le',codecs.BOM_UTF16_LE),('utf-16-be',codecs.BOM_UTF16_BE)):
            with self.subTest(encoding=encoding):
                self.assertEqual(decode_log_bytes(bom+text.encode(encoding)),text)
                self.assertEqual(decode_log_bytes(text.encode(encoding),encoding_hint=encoding),text)
        self.assertEqual(decode_log_bytes(text.encode('utf-16'),encoding_hint='utf-16'),text)

    def test_complete_utf8_and_gbk_lines_can_be_mixed(self):
        first = '[INFO] UTF8中文启动\r\n'
        second = '[INFO] 旧版中文已保存\n'
        third = '[INFO] 最新中文退出😀\n'
        raw = first.encode()+second.encode('gbk')+third.encode()
        self.assertEqual(decode_log_bytes(raw),first+second+third)

    def test_incomplete_final_utf8_never_reinterprets_valid_prefix_as_gbk(self):
        prefix = '[INFO] 正常中文日志：'
        for character in ('中','😀'):
            encoded = character.encode()
            for end in range(1,len(encoded)):
                with self.subTest(character=character,end=end):
                    self.assertEqual(decode_log_bytes(prefix.encode()+encoded[:end]),prefix)
                    self.assertEqual(decode_log_bytes(prefix.encode()+encoded),prefix+character)

    def test_partial_utf8_after_newline_preserves_all_previous_records(self):
        first = '第一行中文\n'
        tail = '最后一行中文'
        raw = first.encode()+tail.encode()[:-1]
        self.assertEqual(decode_log_bytes(raw),first+tail[:-1])

    def test_incomplete_gbk_and_gb18030_final_codepoint_waits_for_next_poll(self):
        prefix = '旧服务器中文：'
        for character in ('中','𠀀'):
            raw = character.encode('gb18030')
            for end in range(1,len(raw)):
                with self.subTest(character=character,end=end):
                    self.assertEqual(decode_log_bytes(prefix.encode('gb18030')+raw[:end],encoding_hint='gb18030'),prefix)

    def test_utf16_partial_code_units_and_surrogate_pairs(self):
        prefix = '已保存：'
        for encoding,bom in (('utf-16-le',codecs.BOM_UTF16_LE),('utf-16-be',codecs.BOM_UTF16_BE)):
            encoded = '😀'.encode(encoding)
            for end in range(1,len(encoded)):
                with self.subTest(encoding=encoding,end=end):
                    self.assertEqual(decode_log_bytes(bom+prefix.encode(encoding)+encoded[:end]),prefix)

    def test_tail_starting_inside_utf8_or_gbk_character_discards_partial_record(self):
        for encoding in ('utf-8','gbk'):
            first = '第一条被截断记录含临时标记\n'
            second = '[INFO] 完整中文记录\r\n'
            raw = first.encode(encoding)[1:]+second.encode(encoding)
            self.assertEqual(decode_log_bytes(raw,start_truncated=True),second)

    def test_truncated_single_record_is_hidden_until_another_record_arrives(self):
        self.assertEqual(decode_log_bytes(b'partial record',start_truncated=True),'')
        self.assertEqual(decode_log_bytes('尾部中文'.encode()[1:],start_truncated=True),'')

    def test_utf16_tail_with_odd_byte_start_is_realigned_after_newline(self):
        for encoding in ('utf-16-le','utf-16-be'):
            first = '丢弃这一部分\r\n'
            second = '显示完整中文行😀\r\n'
            raw = first.encode(encoding)[1:]+second.encode(encoding)
            self.assertEqual(decode_log_bytes(raw,encoding_hint=encoding,start_truncated=True),second)

    def test_cr_only_tail_and_line_endings_preserved(self):
        self.assertEqual(decode_log_bytes(b'partial\rnext\r',start_truncated=True),'next\r')
        text = '第一行\r第二行\r\n第三行\n'
        self.assertEqual(decode_log_bytes(text.encode('gbk')),text)

    def test_hints_aliases_bom_precedence_and_invalid_hints(self):
        text = '服务器中文\n'
        self.assertEqual(decode_log_bytes(text.encode('gbk'),encoding_hint='cp936'),text)
        self.assertEqual(decode_log_bytes(codecs.BOM_UTF8+text.encode(),encoding_hint='gbk'),text)
        with self.assertRaises(ValueError):decode_log_bytes(b'abc',encoding_hint='utf-16')
        with self.assertRaises(ValueError):decode_log_bytes(b'abc',encoding_hint='unknown-codec')
        with self.assertRaises(ValueError):decode_log_bytes(b'abc',encoding_hint='latin-1')

    def test_existing_mojibake_text_is_not_rewritten(self):
        text = '鏂囧瓧已经保存为UTF8，不能自动猜改\n'
        self.assertEqual(decode_log_bytes(text.encode()),text)

    def test_bytes_like_inputs_and_bad_input_type(self):
        raw = '中文'.encode()
        self.assertEqual(decode_log_bytes(bytearray(raw)),'中文')
        self.assertEqual(decode_log_bytes(memoryview(raw)),'中文')
        with self.assertRaises(TypeError):decode_log_bytes('already decoded')


if __name__=='__main__':
    unittest.main()
