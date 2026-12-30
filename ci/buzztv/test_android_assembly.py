"""Exercise the actual universal assembler against both ABI capability sets."""
import hashlib
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


def manifest(name):
    return [line.split() for line in (HERE / name).read_text().splitlines()
            if line.strip() and not line.startswith('#')]


class AndroidAssemblyTests(unittest.TestCase):
    def assemble(self, directory, missing=None):
        arguments = []
        for abi in ('arm64', 'armv7'):
            prefix = directory / abi
            plugins = prefix / 'lib/gstreamer-1.0'
            plugins.mkdir(parents=True)
            (prefix / 'lib/pkgconfig').mkdir()
            makefile = prefix / 'share/gst-android/ndk-build/gstreamer-1.0.mk'
            makefile.parent.mkdir(parents=True)
            makefile.write_text('# fixture SDK makefile\n')
            for row in manifest('required-plugins.txt'):
                (plugins / f'libgst{row[0]}.a').write_text('archive\n')
                (plugins / f'libgst{row[0]}.la').write_text('# libtool fixture\n')
            for plugin, capability in manifest('required-elements.txt'):
                if missing == (plugin, capability) and abi == 'armv7':
                    continue
                with (plugins / f'libgst{plugin}.a').open('a') as archive:
                    archive.write(capability + '\n')
            base = prefix / 'lib/libgstbase-1.0.a'
            base.write_text('archive\n' if missing == ('gstbase', 'buzztv-max-blocksize')
                            and abi == 'armv7' else 'buzztv-max-blocksize\n')
            tarball = directory / f'{abi}.tar'
            with tarfile.open(tarball, 'w') as archive:
                archive.add(prefix / 'lib', arcname='lib')
                archive.add(prefix / 'share', arcname='share')
            arguments.append(f'{abi}:{tarball}')
        return subprocess.run(['bash', str(HERE / 'assemble-universal.sh'),
                               'fixture', str(directory / 'output'), *arguments],
                              capture_output=True, text=True, timeout=30)

    def test_complete_both_abis_and_checksum(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            result = self.assemble(directory)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            archive = directory / 'output/gstreamer-1.0-android-universal-fixture.tar.xz'
            expected = Path(str(archive) + '.sha256').read_text().split()[0]
            self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), expected)
            with tarfile.open(archive) as packaged:
                self.assertIn('arm64/lib/libgstbase-1.0.a', packaged.getnames())
                self.assertIn('armv7/lib/libgstbase-1.0.a', packaged.getnames())

    def test_incomplete_second_abi_is_rejected(self):
        for plugin, capability in [('gstbase', 'buzztv-max-blocksize'),
                                   ('coreelements', 'buzztv-buffer-max-bytes'),
                                   ('coreelements', 'buzztv-preroll-state'),
                                   ('playback', 'buzztv-preroll-state')]:
            with self.subTest(plugin=plugin, capability=capability):
                with tempfile.TemporaryDirectory() as temporary:
                    directory = Path(temporary)
                    result = self.assemble(directory, (plugin, capability))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f'armv7 {plugin} has no {capability}', result.stderr)
                    self.assertFalse((directory / 'output').exists())


if __name__ == '__main__':
    unittest.main()
