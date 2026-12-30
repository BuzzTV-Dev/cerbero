"""Host-independent guards for the iOS dynamic framework linker."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('ios_framework', Path(__file__).with_name('build-ios-framework.py'))
framework = importlib.util.module_from_spec(spec)
spec.loader.exec_module(framework)
spec = importlib.util.spec_from_file_location('ios_bundle', Path(__file__).with_name('verify-ios-bundle.py'))
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)


class FrameworkBoundaryTests(unittest.TestCase):
    def test_dependency_closure_force_loads_only_sdk_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            (prefix / 'lib/gstreamer-1.0').mkdir(parents=True)
            plugin = prefix / 'lib/gstreamer-1.0/libgstapp.a'
            core = prefix / 'lib/libgstreamer-1.0.a'
            plugin.touch()
            core.touch()
            archives, options = framework.link_inputs([
                '-L' + str(plugin.parent), '-lgstapp', '-L' + str(core.parent),
                '-lgstreamer-1.0', '-lgstapp', '-Wl,-export_dynamic', '-lm', '-framework', 'CoreMedia',
            ], prefix)
            self.assertEqual(archives, [plugin.resolve(), core.resolve()])
            self.assertEqual(options, ['-lm', '-framework', 'CoreMedia'])
            with self.assertRaisesRegex(ValueError, 'outside the SDK'):
                framework.link_inputs(['-L/opt/homebrew/lib', '-lssl'], prefix)
            with self.assertRaisesRegex(ValueError, 'Missing SDK archive'):
                framework.link_inputs(['-lssl'], prefix)

    def test_ships_the_licenses_of_what_is_linked_only(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix, output = Path(directory) / 'sdk', Path(directory) / 'out'
            for name in framework.GSTREAMER_LICENSE_FOLDERS | {'ca-certificates', 'ffmpeg', 'openssl', 'x264'}:
                (prefix / 'share/licenses' / name).mkdir(parents=True)
            archives = [prefix / 'lib' / name for name in ('libgstlibav.a', 'libavcodec.a', 'libssl.a', 'libcrypto.a')]
            framework.copy_licenses(archives, prefix, output)
            shipped = {path.name for path in (output / 'licenses').iterdir()}
            self.assertEqual(shipped, framework.GSTREAMER_LICENSE_FOLDERS
                             | {'ca-certificates', 'ffmpeg', 'openssl', 'notices'})
            self.assertIn('Independent JPEG Group', (output / 'licenses/notices/ijg.txt').read_text())

    def test_every_license_folder_belongs_to_a_recipe(self):
        recipes = Path(__file__).resolve().parents[2] / 'recipes'
        for name in {*framework.LICENSE_FOLDERS.values(), *framework.GSTREAMER_LICENSE_FOLDERS, 'ffmpeg'}:
            self.assertTrue((recipes / f'{name}.recipe').is_file(), name)

    def test_refuses_a_library_whose_license_is_not_known(self):
        with self.assertRaisesRegex(ValueError, 'libx264.a'):
            framework.license_folders([Path('/sdk/lib/libx264.a')])

    def test_ffmpeg_archives_are_linked_on_demand(self):
        # Each FFmpeg library has its own copy of shared tables; force-loading
        # them all fails with duplicate symbols.
        names = ['libgstlibav.a', 'libavcodec.a', 'libavformat.a', 'libavutil.a',
                 'libavfilter.a', 'libswresample.a', 'libswscale.a', 'libavif.a']
        options = framework.archive_linker_options([Path('/sdk/lib') / name for name in names])
        forced = [option for before, option in zip(options[1:], options[2:])
                  if option != '-force_load' and before == '-Xlinker' and option.endswith('.a')]
        self.assertEqual(forced, ['/sdk/lib/libgstlibav.a', '/sdk/lib/libavif.a'])
        self.assertEqual([option for option in options if option.endswith('.a')],
                         ['/sdk/lib/' + name for name in names])
        self.assertEqual(options.count('-force_load'), 2)

    def test_sqlite_links_from_the_target_sdk_unless_packaged(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            (prefix / 'lib').mkdir()
            archives, options = framework.link_inputs(['-lsqlite3'], prefix)
            self.assertEqual(archives, [])
            self.assertEqual(options, ['-lsqlite3'])
            # A packaged copy still wins over the platform fallback.
            sqlite = prefix / 'lib/libsqlite3.a'
            sqlite.touch()
            archives, options = framework.link_inputs(['-lsqlite3'], prefix)
            self.assertEqual(archives, [sqlite.resolve()])
            self.assertEqual(options, [])

    def test_platform_iconv_and_libcxx_are_linked_alongside_packaged_iconv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prefix = root / 'cerbero-sdk'
            sdk = root / 'iPhoneOS.sdk'
            (prefix / 'lib').mkdir(parents=True)
            (sdk / 'usr/lib').mkdir(parents=True)
            packaged_iconv = prefix / 'lib/libiconv.a'
            packaged_iconv.touch()
            sdk_iconv = sdk / 'usr/lib/libiconv.tbd'
            sdk_libcxx = sdk / 'usr/lib/libc++.tbd'
            sdk_iconv.touch()
            sdk_libcxx.touch()

            archives, options = framework.link_inputs(['-liconv', '-lc++', '-lm'], prefix, sdk)
            self.assertEqual(archives, [packaged_iconv.resolve()])
            self.assertEqual(framework.runtime_linker_options(options, sdk),
                             ['-lm', str(sdk_libcxx), str(sdk_iconv)])
            sdk_iconv.unlink()
            with self.assertRaisesRegex(ValueError, 'Missing iOS system library libiconv.tbd'):
                framework.runtime_linker_options(options, sdk)

    def test_apple_system_frameworks_and_private_rpath(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prefix = root / 'cerbero-sdk'
            sdk = root / 'iPhoneSimulator.sdk'
            apple_frameworks = sdk / 'System/Library/Frameworks'
            archives, options = framework.link_inputs([
                '-lSystem', '-lc', '-F' + str(apple_frameworks),
                '-framework', 'AVFoundation', '-Wl,-rpath,' + str(prefix / 'lib'),
            ], prefix, sdk)
            self.assertEqual(archives, [])
            self.assertEqual(options, ['-lSystem', '-lc', '-framework', 'AVFoundation'])
            with self.assertRaisesRegex(ValueError, 'Framework search path outside'):
                framework.link_inputs(['-F' + str(root / 'host-frameworks')], prefix, sdk)
            with self.assertRaisesRegex(ValueError, 'Runtime search path outside'):
                framework.link_inputs(['-Wl,-rpath,' + str(root / 'host-libs')], prefix, sdk)

    def test_private_externs_are_not_proposed_as_public_api(self):
        output = """
visibility.o:
0000000000000008 (__TEXT,__text) private external _gst_private_fixture
0000000000000000 (__TEXT,__text) external _gst_public_fixture
                 (undefined) external _gst_missing_fixture
0000000000000000 (__TEXT,__text) non-external _gst_local_fixture
"""
        self.assertEqual(framework.public_symbols(output), ['_gst_public_fixture'])

    def test_archive_export_scan_reads_mach_o_definitions_without_parsing_llvm_ir(self):
        archives = [Path('libgstreamer-1.0.a'), Path('libgstrsclosedcaption.a')]
        registration = Path('register.o')
        symbols = """
0000000000000000 (__TEXT,__text) external _gst_init
0000000000000004 (__TEXT,__text) external _gst_plugin_rsclosedcaption_register
0000000000000008 (__TEXT,__text) external _buzztv_gst_register_static_plugins
000000000000000c (__TEXT,__text) private external _gst_hidden
"""
        with mock.patch.object(framework, 'output', return_value=symbols) as nm:
            exports = framework.archive_api_exports(archives, registration)
        nm.assert_called_once_with([
            'xcrun', 'nm', '--no-llvm-bc', '-m', *map(str, archives), str(registration),
        ])
        self.assertEqual(exports, ['_buzztv_gst_register_static_plugins', '_gst_init'])

    def test_export_filter_hides_codec_and_plugin_implementation_symbols(self):
        symbols = ['_gst_init', '_gst_buffer_new', '_g_object_unref', '_glib_major_version',
                   '_buzztv_gst_register_static_plugins', '_avcodec_open2', '_ff_h264_decoder',
                   '_gst_plugin_app_get_desc', '_gst_plugin_app_register',
                   '__gst_plugin_private', '__g_internal_helper', '__ZN3foo3barEv']
        self.assertEqual(framework.api_exports(symbols), sorted(symbols[:5]))

    def test_underscore_api_is_exported_only_when_a_header_declares_it(self):
        with tempfile.TemporaryDirectory() as directory:
            header = Path(directory) / 'gst' / 'gstinfo.h'
            header.parent.mkdir()
            header.write_text('GST_API\nGstDebugCategory *_gst_debug_category_new (const gchar * name);\n'
                              'GST_API GType _gst_caps_type;\n')
            declared = framework.declared_underscore_api(directory)
        symbols = ['_gst_init', '__gst_debug_category_new', '__gst_caps_type', '__gst_plugin_private']
        self.assertEqual(framework.api_exports(symbols, declared),
                         ['__gst_caps_type', '__gst_debug_category_new', '_gst_init'])

    def test_a_function_only_the_simulator_offers_is_rejected(self):
        # Xcode 26.6's simulator SDK links pipe2, which iOS has from 27.0.
        device = bundle.required_imports("""
                 (undefined) external _pipe (from libSystem)
                 (undefined) external ___chkstk_darwin (from libSystem)
                 (undefined) weak external _MTLCommonCounterTimestamp (from Metal)
""")
        self.assertEqual(device, {'_pipe', '___chkstk_darwin'})
        bundle.check_same_imports({'device': device, 'simulator': {'_pipe'}})
        with self.assertRaisesRegex(ValueError, '_pipe2'):
            bundle.check_same_imports({'device': device, 'simulator': {'_pipe', '_pipe2'}})

    def test_a_function_newer_than_the_minimum_is_rejected(self):
        def clang(*newer):
            errors = ''.join(f"probe.m:9:3: error: '{name}' is only available on iOS {ios} or newer\n"
                             for name, ios in newer)
            return mock.patch.object(bundle.subprocess, 'run', return_value=mock.Mock(stderr=errors))
        with clang(('strchrnul', '18.4')):
            bundle.check_availability({'_pipe'}, '15.0')
            with self.assertRaisesRegex(ValueError, 'strchrnul'):
                bundle.check_availability({'_strchrnul'}, '15.0')
        with clang(('strchrnul', '18.4'), ('dup3', '27.0')), self.assertRaisesRegex(ValueError, 'dup3'):
            bundle.check_availability({'_dup3'}, '15.0')
        # Reporting nothing at all means the check itself broke.
        with clang(), self.assertRaisesRegex(ValueError, 'does not work'):
            bundle.check_availability({'_pipe'}, '15.0')


if __name__ == '__main__':
    unittest.main()
