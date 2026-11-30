"""Structured, bounded dependency evidence without executing arbitrary fixes."""
import json
import unittest

import gateway_diagnostics as diagnostics


class GatewayDiagnosticTests(unittest.TestCase):
    def test_actual_dc_missing_mixin_identifies_verified_legacy_version(self):
        log='[main/ERROR]: Unable to launch\njava.lang.ClassNotFoundException: org.spongepowered.asm.launch.MixinTweaker\n\tat java.net.URLClassLoader.findClass(URLClassLoader.java:387)'
        result=diagnostics.diagnose_startup(log,minecraft='1.7.10')
        self.assertEqual(result['dependency'],'Mixin');self.assertEqual(result['required_version'],'0.7.11')
        self.assertEqual(result['missing_class'],'org.spongepowered.asm.launch.MixinTweaker')
        self.assertIn('0.7.11',result['summary']);self.assertNotIn('URLClassLoader',result['summary'])

    def test_slash_class_and_1122_use_only_the_known_profile(self):
        log='Caused by: java.lang.NoClassDefFoundError: org/spongepowered/asm/launch/MixinTweaker'
        result=diagnostics.diagnose_startup(log,minecraft='1.12.2')
        self.assertEqual(result['required_version'],'0.8.5')
        for version in ('1.20.1',None,{},'1.7.10\npassword=SECRET'):
            self.assertNotIn('required_version',diagnostics.diagnose_startup(log,minecraft=version))

    def test_unknown_missing_class_never_guesses_a_mod_or_version(self):
        result=diagnostics.diagnose_startup('java.lang.NoClassDefFoundError: example/library/UnknownClass',minecraft='1.7.10')
        self.assertEqual(result['code'],'missing_class');self.assertIsNone(result['dependency'])
        self.assertEqual(result['missing_class'],'example.library.UnknownClass');self.assertNotIn('required_version',result)
        self.assertIn('不能确认',result['summary'])

    def test_legacy_missing_mods_reports_exact_mod_id_and_version_range(self):
        for package in ('cpw.mods.fml.common','net.minecraftforge.fml.common'):
            log=package+'.MissingModsException: Mod example (Example) requires [baubles@[1.5.2,)]'
            result=diagnostics.diagnose_startup(log)
            self.assertEqual(result['dependency'],'baubles');self.assertEqual(result['required_version'],'[1.5.2,)')

    def test_mod_requires_reports_declared_dependency_and_version(self):
        log='Failure message: Mod example requires architectury 9.2.14 or above\nCurrently, architectury is not installed'
        result=diagnostics.diagnose_startup(log)
        self.assertEqual(result['dependency'],'architectury');self.assertEqual(result['required_version'],'9.2.14 or above')
        result=diagnostics.diagnose_startup('Mod example requires cloth_config [11.1,12.0)')
        self.assertEqual(result['dependency'],'cloth_config');self.assertEqual(result['required_version'],'[11.1,12.0)')

    def test_modern_declarative_report_keeps_exact_required_range(self):
        log="Missing or unsupported mandatory dependencies:\nMod ID: 'architectury', Requested by: 'example', Expected range: '[9.2.14,)', Actual version: '[MISSING]'"
        result=diagnostics.diagnose_startup(log)
        self.assertEqual(result['dependency'],'architectury');self.assertEqual(result['required_version'],'[9.2.14,)')
        wrong=log.replace('[MISSING]','8.0.0');self.assertIsNotNone(diagnostics.diagnose_startup(wrong))
        self.assertIsNone(diagnostics.diagnose_startup(wrong.replace('Missing or unsupported mandatory dependencies:','Dependency listing:')))

    def test_java_classfile_reports_required_and_current_versions(self):
        line='java.lang.UnsupportedClassVersionError: example/Main has been compiled by a more recent version of the Java Runtime (class file version 65.0), this version of the Java Runtime only recognizes class file versions up to 61.0'
        result=diagnostics.diagnose_startup(line)
        self.assertEqual(result['dependency'],'Java');self.assertEqual(result['required_version'],'21')
        self.assertEqual(result['current_version'],'17');self.assertIn('Java 21',result['summary'])
        legacy=diagnostics.diagnose_startup('java.lang.UnsupportedClassVersionError: example/Main : Unsupported major.minor version 52.0')
        self.assertEqual(legacy['required_version'],'8');self.assertNotIn('current_version',legacy)

    def test_java_error_has_priority_over_wrapper_missing_class(self):
        log='java.lang.NoClassDefFoundError: example/Main\nCaused by: java.lang.UnsupportedClassVersionError: class file version 69.0, this runtime only recognizes class file versions up to 65.0'
        result=diagnostics.diagnose_startup(log)
        self.assertEqual(result['required_version'],'25');self.assertEqual(result['current_version'],'21')

    def test_unrelated_info_and_initialization_errors_do_not_claim_missing_dependencies(self):
        for log in ('[main/INFO]: Mod example requires library 1.0',
                    'Mixin bootstrap version 0.8.5 initialized',
                    'java.lang.NoClassDefFoundError: Could not initialize class example.Main',
                    'class file version 65.0 metadata',
                    'java.lang.UnsupportedClassVersionError: unsupported input',
                    'java.lang.UnsupportedClassVersionError: Preview features are not enabled for example/Main (class file version 61.65535). Try running with --enable-preview',
                    'Documentation says Mod example requires library 1.0',
                    'Mod example requires library latest'):
            with self.subTest(log=log):self.assertIsNone(diagnostics.diagnose_startup(log))

    def test_paths_credentials_and_raw_trace_are_never_returned(self):
        secret='PRIVATE_PASSWORD_VALUE'
        log='C:\\Users\\PRIVATE\\mods\\broken.jar\npassword='+secret+'\njava.lang.ClassNotFoundException: example.library.Missing\n\tat C:\\PRIVATE\\trace'
        result=json.dumps(diagnostics.diagnose_startup(log),ensure_ascii=False)
        self.assertNotIn('PRIVATE',result);self.assertNotIn('password',result);self.assertNotIn('trace',result)
        for path in ('C:\\Users\\PRIVATE\\Bad.class','/home/private/Bad.class','\\\\host\\private\\Bad.class'):
            self.assertIsNone(diagnostics.diagnose_startup('java.lang.ClassNotFoundException: '+path))

    def test_dependency_version_capture_cannot_copy_secret_assignments(self):
        result=diagnostics.diagnose_startup('Mod example requires library 1.0 password=PRIVATE_SECRET_VALUE')
        self.assertEqual(result['required_version'],'1.0');self.assertNotIn('PRIVATE',str(result))
        result=diagnostics.diagnose_startup("Mod ID: 'password=PRIVATE_SECRET_VALUE', Expected range: '[1,)', Actual version: '[MISSING]'")
        self.assertIsNone(result)

    def test_input_tail_and_line_limits_and_types_are_bounded(self):
        known='java.lang.ClassNotFoundException: org.spongepowered.asm.launch.MixinTweaker'
        self.assertIsNone(diagnostics.diagnose_startup(known+'\n'+'X'*(diagnostics.MAX_LOG_CHARS+1)))
        self.assertIsNone(diagnostics.diagnose_startup(known+'X'*diagnostics.MAX_LINE_CHARS))
        self.assertIsNotNone(diagnostics.diagnose_startup('X'*diagnostics.MAX_LOG_CHARS+'\n'+known))
        for value in (None,{},b'log',1):self.assertIsNone(diagnostics.diagnose_startup(value))


if __name__=='__main__':unittest.main()
