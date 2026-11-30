"""Current-attempt evidence and public redaction regressions; no game process."""
import json
import unittest

from import_diagnostics import diagnose_failure, public_diagnosis, MAX_DETAIL_CHARS


MARKER = '[09:14:25] [Server thread/ERROR] [minecraft/MinecraftServer]: Encountered an unexpected exception\n'


class ImportDiagnosticTests(unittest.TestCase):
    def diagnosis(self, text, **outcome):
        return diagnose_failure({'passed':False,'log_tail':text,**outcome}, {'java_major':17})

    def fatal(self, cause, mod='Example (example)'):
        return MARKER+'Caught exception from '+mod+'\nCaused by: '+cause+'\n'

    def test_client_class_failure_preserves_first_mod_and_excludes_cleanup_failure(self):
        log=('Caused by: java.lang.OutOfMemoryError: old optional integration\n'+
             self.fatal('java.lang.NoClassDefFoundError: net/minecraft/client/multiplayer/WorldClient','Tombstone (tombstone)')+
             'Caught exception from Applied Energistics 2 (appliedenergistics2)\nCaused by: java.lang.NullPointerException\n')
        report=self.diagnosis(log,timed_out=True)
        self.assertEqual(report['code'],'client_only_class');self.assertEqual(report['mod'],'Tombstone (tombstone)')
        self.assertIn('WorldClient',report['details']);self.assertNotIn('Applied Energistics',report['details'])
        self.assertNotIn('old optional',report['details']);self.assertFalse(report['automatic_repair'])

    def test_at_least_ten_explicit_failure_categories_are_distinct(self):
        cases=[('net.minecraftforge.fml.common.MissingModsException: missing required fixture','missing_dependencies'),
               ('Missing or unsupported mandatory dependencies: fixture','missing_dependencies'),
               ('net.minecraftforge.fml.common.DuplicateModsFoundException: fixture','duplicate_mods'),
               ('java.lang.UnsupportedClassVersionError: class file version 65.0, this runtime only recognizes class file versions up to 61.0','java_version'),
               ('java.lang.OutOfMemoryError: Java heap space','out_of_memory'),
               ('java.net.BindException: Address already in use: bind','bind_failure'),
               ('com.electronwill.nightconfig.core.io.ParsingException: invalid value at line 10','invalid_configuration'),
               ('java.util.zip.ZipException: zip END header not found','invalid_archive'),
               ('java.lang.NoClassDefFoundError: package/example/NeededClass','missing_class'),
               ('java.nio.file.AccessDeniedException: fixture.config','file_access'),
               ('java.lang.IllegalStateException: fixture broke','server_crash')]
        for cause,code in cases:
            with self.subTest(cause=cause):
                report=self.diagnosis(self.fatal(cause))
                self.assertEqual(report['code'],code);self.assertTrue(report['suggestions'])
                self.assertEqual(set(report),{'code','title','summary','mod','details','suggestions','automatic_repair'})
                self.assertFalse(report['automatic_repair'])

    def test_java_diagnosis_keeps_class_file_versions_and_trusted_runtime_requirement(self):
        report=self.diagnosis(self.fatal('java.lang.UnsupportedClassVersionError: class file version 65.0; only recognizes class file versions up to 61.0'))
        self.assertIn('65.0',report['details']);self.assertIn('61.0',report['details'])
        self.assertIn('Java 17',''.join(report['suggestions']))

    def test_warn_and_optional_mod_errors_cannot_become_timeout_root_cause(self):
        log=('[09:14:20] [Server thread/ERROR] [OptionalMod]: optional plugin unavailable\n'
             'Caused by: java.lang.NoClassDefFoundError: net/minecraft/client/OptionalClass\n'
             '[09:14:22] [Server thread/WARN] [minecraft/MinecraftServer]: Encountered an unexpected exception\n')
        report=self.diagnosis(log,timed_out=True)
        self.assertEqual(report['code'],'startup_timeout');self.assertEqual(report['details'],'')
        self.assertEqual(report['mod'],'')

    def test_first_cause_takes_priority_over_later_trace_categories(self):
        log=self.fatal('java.lang.OutOfMemoryError: Java heap space')+'at optional/net/minecraft/client/Ignored\n'
        self.assertEqual(self.diagnosis(log)['code'],'out_of_memory')

    def test_modern_fatal_marker_has_generic_crash_advice(self):
        report=self.diagnosis('[09:14:25] [ServerMain/ERROR]: Failed to start the minecraft server\njava.lang.IllegalStateException: unavailable\n')
        self.assertEqual(report['code'],'server_crash');self.assertIn('IllegalStateException',report['details'])

    def test_structured_startup_reason_survives_log_tail_rotation(self):
        report=self.diagnosis('unrelated shutdown output',startup_failure='服务端启动异常：Caught exception from Tombstone (tombstone)；java.lang.NoClassDefFoundError: net/minecraft/client/multiplayer/WorldClient')
        self.assertEqual(report['code'],'client_only_class');self.assertEqual(report['mod'],'Tombstone (tombstone)')

    def test_successful_outcome_does_not_diagnose_recoverable_errors(self):
        report=diagnose_failure({'passed':True,'log_tail':self.fatal('java.lang.OutOfMemoryError: optional')})
        self.assertEqual(report['code'],'not_failed');self.assertEqual(report['details'],'');self.assertEqual(report['suggestions'],[])

    def test_disk_resource_and_unavailable_sandbox_have_explicit_actions(self):
        cases=[({'resource_failure':'Insufficient free disk space for isolated execution'},'insufficient_disk'),
               ({'resource_failure':'The isolated sandbox exceeded its disk allowance'},'resource_limit'),
               ({'status':'sandbox_unavailable','message':'Cannot establish containment'},'sandbox_unavailable')]
        for outcome,code in cases:
            with self.subTest(code=code):self.assertEqual(diagnose_failure(outcome)['code'],code)

    def test_direct_jvm_launcher_and_bind_failures_are_clear_even_if_timeout_is_set(self):
        for text,code in [('Error: Unable to access jarfile server.jar','invalid_archive'),
                          ('[09:14:25] [Server thread/WARN]: **** FAILED TO BIND TO PORT!','bind_failure'),
                          ('Exception in thread "Server thread" java.lang.OutOfMemoryError: Java heap space','out_of_memory')]:
            with self.subTest(text=text):self.assertEqual(self.diagnosis(text,timed_out=True)['code'],code)

    def test_windows_unix_unc_and_quoted_paths_are_not_in_report(self):
        paths=[r'C:\Users\Private User\pack\secret.toml','/home/person/pack/config.toml','/root-config.toml',
               '/arbitrary/private/config.toml',r'\\host\private\config.toml','"/home/person/Private Folder/config.toml"']
        for file in paths:
            with self.subTest(path=file):
                report=self.diagnosis(self.fatal('com.electronwill.nightconfig.core.io.ParsingException: '+file))
                output=json.dumps(report,ensure_ascii=False)
                self.assertIn('本机路径已隐藏',output)
                for private in ['Private User','/home/person','/arbitrary/private',r'\\host\private','Private Folder']:
                    self.assertNotIn(private,output)

    def test_secret_assignments_json_bearer_and_url_credentials_are_redacted(self):
        sensitive=[('password=privatePass123','privatePass123'),('rcon.password="private password with spaces"','private password with spaces'),
                   ('"api_key": "privateApiKey"','privateApiKey'),('token=privateToken','privateToken'),
                   ('Authorization: Bearer privateBearer','privateBearer'),('登录密码：私有口令','私有口令'),
                   ('pass\u200bword=obfuscatedSecret','obfuscatedSecret'),
                   ('https://privateuser:privatepassword@example.invalid/file','privatepassword')]
        for raw,secret in sensitive:
            with self.subTest(raw=raw):
                report=self.diagnosis(self.fatal('java.lang.IllegalStateException: '+raw))
                self.assertNotIn(secret,json.dumps(report,ensure_ascii=False))

    def test_fields_are_bounded_and_control_characters_removed(self):
        report=self.diagnosis(self.fatal('java.lang.IllegalStateException: '+('x'*5000)+'\x00\x01',mod='bad\x00mod'+('x'*2000)))
        self.assertLessEqual(len(report['details']),MAX_DETAIL_CHARS)
        self.assertLessEqual(len(report['mod']),160);self.assertLessEqual(len(report['summary']),500)
        self.assertNotIn('\x00',json.dumps(report));self.assertNotIn('\x01',json.dumps(report))
        report=self.diagnosis(self.fatal('java.lang.IllegalStateException: bad\x85\u202e\ud800value'))
        output=json.dumps(report,ensure_ascii=False)
        self.assertNotIn('\x85',output);self.assertNotIn('\u202e',output);self.assertNotIn('\ud800',output)
        output.encode('utf-8')

    def test_non_dict_and_unknown_failures_require_manual_review(self):
        for outcome in (None,[],{'log_tail':None},{'log_tail':'unrecognized shutdown','exit_code':1}):
            with self.subTest(outcome=outcome):
                report=diagnose_failure(outcome)
                self.assertEqual(report['code'],'unknown_failure');self.assertFalse(report['automatic_repair'])
                self.assertIn('已验证',''.join(report['suggestions']))

    def test_preparation_api_error_has_complete_package_and_admin_configuration_advice(self):
        report=diagnose_failure({'startup_failure':'已检查包内模组，仍有 2 项缺失，主机未配置 CurseForge API','stage':'preparing'})
        self.assertEqual(report['code'],'download_configuration')
        self.assertIn('完整客户端',''.join(report['suggestions']))
        self.assertIn('管理员',''.join(report['suggestions']))
        self.assertFalse(report['automatic_repair'])
        failed=diagnose_failure({'startup_failure':'依赖文件校验失败，请重新导入'})
        self.assertEqual(failed['code'],'dependency_download')

    def test_unknown_pipeline_phase_errors_are_not_claimed_as_game_startup_crashes(self):
        phases={'analyzing':('analysis_failure','分析'), 'preparing':('preparation_failure','准备'),
                'packaging':('client_packaging_failure','客户端下载'), 'registering':('registration_failure','登记')}
        for stage,(code,title_part) in phases.items():
            with self.subTest(stage=stage):
                report=diagnose_failure({'startup_failure':'整合包元数据无法安全分析；文件 /private/config.json；password=private-value',
                                         'stage':stage,'log_tail':''})
                self.assertEqual(report['code'],code);self.assertNotEqual(report['code'],'server_crash')
                self.assertIn(title_part,report['title']);self.assertIn('整合包元数据无法安全分析',report['details'])
                self.assertNotIn('/private/config',report['details']);self.assertNotIn('private-value',report['details'])
                self.assertEqual(public_diagnosis(report),report)
        configured=diagnose_failure({'startup_failure':'主机未配置 CurseForge API','stage':'preparing'})
        self.assertEqual(configured['code'],'download_configuration')
        download=diagnose_failure({'startup_failure':'依赖文件校验失败','stage':'packaging'})
        self.assertEqual(download['code'],'dependency_download')

    def test_testing_stage_keeps_real_startup_class_and_generic_crash_diagnosis(self):
        for failure,code in [('服务端启动异常：Caught exception from Tombstone (tombstone)；java.lang.NoClassDefFoundError: net/minecraft/client/multiplayer/WorldClient','client_only_class'),
                             ('服务端启动异常：Caught exception from Fixture (fixture)；java.lang.IllegalStateException: invalid state','server_crash')]:
            with self.subTest(code=code):
                report=diagnose_failure({'stage':'testing','startup_failure':failure,'log_tail':''})
                self.assertEqual(report['code'],code)

    def test_persisted_report_is_allowlisted_redacted_and_bounded_again(self):
        report={'code':'server_crash','title':'标题'+'x'*300,'summary':'password=hidden-summary',
                'mod':'file "C:/Users/private/mod.jar"',
                'details':'token=hidden-token /home/person/private.cfg\x00 '+('x'*4000),
                'suggestions':['api_key=private-key']*10,'automatic_repair':False,
                'command':['delete','everything'],'nested':{'password':'must-not-leak'}}
        safe=public_diagnosis(report)
        self.assertEqual(set(safe),{'code','title','summary','mod','details','suggestions','automatic_repair'})
        self.assertLessEqual(len(safe['title']),120);self.assertLessEqual(len(safe['details']),MAX_DETAIL_CHARS)
        self.assertEqual(len(safe['suggestions']),8)
        text=json.dumps(safe,ensure_ascii=False)
        for secret in ('hidden-summary','hidden-token','private-key','/home/person','C:/Users/private','must-not-leak','\x00'):
            self.assertNotIn(secret,text)

    def test_persisted_report_rejects_bad_core_types_without_coercing_nested_objects(self):
        base={'code':'server_crash','title':'失败','summary':'原因','mod':'','details':'','suggestions':[],'automatic_repair':False}
        bad=[None,[],{},dict(base,code='bad/<script>'),dict(base,title=[]),dict(base,summary={}),
             dict(base,mod={}),dict(base,details=[]),dict(base,suggestions='text'),
             dict(base,suggestions=[{'password':'secret'}]),dict(base,automatic_repair='true')]
        for value in bad:
            with self.subTest(value=value):self.assertIsNone(public_diagnosis(value))
        self.assertEqual(public_diagnosis(base),base)
        minimal=public_diagnosis({'code':'unknown_failure','title':'未通过','summary':'需人工检查'})
        self.assertEqual(minimal['suggestions'],[]);self.assertFalse(minimal['automatic_repair'])


if __name__=='__main__':unittest.main()
