#!/usr/bin/env python3
"""Link the selected static SDK closure into one iOS dynamic framework slice."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess

NAME = 'BuzztvGStreamer'
# Resolve platform libraries through -isysroot. Prefer a packaged archive
# when the target SDK closure ships its own implementation.
SYSTEM_LIBS = {'c', 'm', 'dl', 'z', 'bz2', 'iconv', 'resolv', 'c++', 'objc',
               'System', 'compression', 'sqlite3'}
FFMPEG_ARCHIVE = re.compile(r'lib(av(codec|device|filter|format|util)|sw(resample|scale)|postproc)\.a')


def link_inputs(tokens, prefix, sdk=None):
    """Reject host-package contamination; force-load each SDK archive once."""
    prefix = prefix.resolve()
    search = [prefix / 'lib', prefix / 'lib/gstreamer-1.0', prefix / 'lib/gio/modules']
    archives, options = [], []
    iterator = iter(tokens)
    for token in iterator:
        if token.startswith('-L'):
            path = Path(token[2:]).resolve()
            if not path.is_relative_to(prefix):
                raise ValueError(f'Library search path outside the SDK: {path}')
            search.insert(0, path)
        elif token.startswith('-F'):
            path = Path(token[2:]).resolve()
            if sdk is None or path != (sdk / 'System/Library/Frameworks').resolve():
                raise ValueError(f'Framework search path outside the target SDK: {path}')
            # The compiler already searches the target frameworks via -isysroot.
        elif token.startswith('-Wl,-rpath,'):
            path = Path(token.split(',', 2)[2]).resolve()
            if not path.is_relative_to(prefix):
                raise ValueError(f'Runtime search path outside the packaged SDK: {path}')
            # All packaged libraries are static inputs. Do not retain their build rpath.
        elif token.startswith('-l'):
            name = token[2:]
            archive = next((p / f'lib{name}.a' for p in search if (p / f'lib{name}.a').is_file()), None)
            if archive is None:
                if name not in SYSTEM_LIBS:
                    raise ValueError(f'Missing SDK archive: {name}')
                options.append(token)
            elif archive not in archives:
                if not archive.resolve().is_relative_to(prefix):
                    raise ValueError(f'Archive outside the SDK: {archive}')
                archives.append(archive)
        elif token in ('-framework', '-weak_framework'):
            options.extend([token, next(iterator)])
        elif token in ('-Wl,-export_dynamic', '-Wl,--export-dynamic'):
            # GModule's executable-wide export flag must not override our API allowlist.
            continue
        elif token == '-pthread':
            options.append(token)
        else:
            raise ValueError(f'Unrecognized dependency linker option: {token}')
    return archives, options


def archive_linker_options(archives):
    """Force-load every archive but FFmpeg's, which the linker reads on demand.

    FFmpeg's libraries carry private copies of each other's tables (golomb,
    log2, half2float, ...), so loading every object of them all defines those
    twice. None of our exported API is in them, and gst-libav, which is
    force-loaded, refers to what it needs.
    """
    options = []
    for archive in archives:
        if FFMPEG_ARCHIVE.fullmatch(archive.name):
            options.append(str(archive))
        else:
            options.extend(['-Xlinker', '-force_load', '-Xlinker', str(archive)])
    return options


NOTICES = Path(__file__).resolve().parent / 'ios-notices'

# Cerbero's license folder for each archive that isn't GStreamer's own.
LICENSE_FOLDERS = {
    'libMoltenVK.a': 'moltenvk', 'libbz2.a': 'bzip2', 'libcairo-gobject.a': 'cairo', 'libcairo.a': 'cairo',
    'libcrypto.a': 'openssl', 'libssl.a': 'openssl', 'libexpat.a': 'expat', 'libffi.a': 'libffi',
    'libfontconfig.a': 'fontconfig', 'libfreetype.a': 'freetype', 'libfribidi.a': 'fribidi',
    'libgio-2.0.a': 'glib', 'libglib-2.0.a': 'glib', 'libgmodule-2.0.a': 'glib', 'libgobject-2.0.a': 'glib',
    'libgioopenssl.a': 'glib-networking', 'libharfbuzz.a': 'harfbuzz', 'libiconv.a': 'libiconv',
    'libintl.a': 'proxy-libintl', 'libnghttp2.a': 'nghttp2', 'libogg.a': 'libogg', 'liborc-0.4.a': 'orc',
    'libpango-1.0.a': 'pango', 'libpangocairo-1.0.a': 'pango', 'libpangoft2-1.0.a': 'pango',
    'libpcre2-8.a': 'pcre2', 'libpixman-1.a': 'pixman', 'libpng16.a': 'libpng', 'libpsl.a': 'libpsl',
    'libsoup-3.0.a': 'libsoup', 'libxml2.a': 'libxml2', 'libz.a': 'zlib',
}
GSTREAMER_LICENSE_FOLDERS = {'gstreamer-1.0', 'gst-plugins-base-1.0', 'gst-plugins-good-1.0',
                             'gst-plugins-bad-1.0', 'gst-libav-1.0', 'gst-plugins-rs'}


def license_folders(archives):
    """The license folders of what is linked. Cerbero also builds GPL libraries, which are not."""
    folders = GSTREAMER_LICENSE_FOLDERS | {'ca-certificates'}
    for archive in archives:
        if FFMPEG_ARCHIVE.fullmatch(archive.name):
            folders.add('ffmpeg')
        elif archive.name in LICENSE_FOLDERS:
            folders.add(LICENSE_FOLDERS[archive.name])
        elif not archive.name.startswith('libgst'):
            raise ValueError(f'No license folder known for {archive.name}: add it to LICENSE_FOLDERS')
    return sorted(folders)


def copy_licenses(archives, prefix, framework):
    destination = framework / 'licenses'
    for folder in license_folders(archives):
        shutil.copytree(prefix / 'share/licenses' / folder, destination / folder)
    # Notices of code inside the linked libraries that Cerbero's folders leave out
    shutil.copytree(NOTICES, destination / 'notices')


def runtime_linker_options(options, sdk):
    # pkg-config does not report the C++ runtime for MoltenVK. The static
    # GNU iconv archive and Apple's iconv library provide different symbols.
    flags = ('-lc++', '-liconv')
    stubs = [sdk / 'usr/lib' / f'lib{flag[2:]}.tbd' for flag in flags]
    for stub in stubs:
        if not stub.is_file():
            raise ValueError(f'Missing iOS system library {stub.name}: {stub}')
    return [option for option in options if option not in flags] + list(map(str, stubs))


def public_symbols(nm_output):
    # nm -gU includes private externs in archives; those cannot be exported by ld.
    return sorted({line.split()[-1] for line in nm_output.splitlines()
                   if ' external ' in line
                   and not any(marker in line for marker in ('private external', 'non-external', '(undefined)'))})


def declared_underscore_api(include):
    """Mach-O names of the API GStreamer's headers declare with a leading underscore.

    Its macros and bindings use it: _gst_debug_category_new, _gst_caps_type and the like."""
    declaration = re.compile(r'\b(_gst_[a-z0-9_]+)\s*[(;]')
    return {'_' + name for header in Path(include).rglob('*.h')
            for name in declaration.findall(header.read_text(errors='replace'))}


def api_exports(symbols, declared=()):
    return sorted({symbol for symbol in symbols
                   if (symbol.startswith(('_gst_', '_g_', '_glib_'))
                       or symbol in declared
                       or symbol == '_buzztv_gst_register_static_plugins')
                   and not re.fullmatch(r'_gst_plugin_.+_(get_desc|register)', symbol)
                   and not re.fullmatch(r'_g_io_[A-Za-z0-9]+_(load|query|unload)', symbol)})


def output(args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def archive_api_exports(archives, registration, declared=()):
    # Rust archives can carry LLVM IR alongside their Mach-O code. Xcode's
    # LLVM reader can be older than rustc; export only native definitions.
    symbols = output(['xcrun', 'nm', '--no-llvm-bc', '-m', *map(str, archives), str(registration)])
    return api_exports(public_symbols(symbols), declared)


def build(args):
    prefix = args.prefix.resolve()
    framework = args.output.resolve() / f'{NAME}.framework'
    if framework.exists():
        raise ValueError(f'Refusing to overwrite an existing framework: {framework}')
    framework.mkdir(parents=True)
    work = framework.parent / 'link-work'
    work.mkdir(exist_ok=True)
    plugins = [line.strip() for line in args.plugins.read_text().splitlines()
               if line.strip() and not line.startswith('#')]
    if not plugins or any(not re.fullmatch('[a-z0-9_]+', p) for p in plugins):
        raise ValueError('Invalid or empty static plugin manifest')
    env = dict(os.environ, PKG_CONFIG_PATH='', PKG_CONFIG_LIBDIR=os.pathsep.join(str(prefix / p) for p in
               ('lib/pkgconfig', 'lib/gstreamer-1.0/pkgconfig', 'lib/gio/modules/pkgconfig')))
    modules = [f'gst{p}' for p in plugins] + ['gioopenssl']
    cflags = shlex.split(output(['pkg-config', '--cflags', *modules], env=env))
    libraries = shlex.split(output(['pkg-config', '--static', '--libs', *modules], env=env))
    (work / 'pkg-config-libs.txt').write_text(shlex.join(libraries) + '\n')
    sdk = Path(output(['xcrun', '--sdk', args.sdk, '--show-sdk-path']))
    archives, options = link_inputs(libraries, prefix, sdk)
    target = f'arm64-apple-ios{args.minimum_ios}' + ('-simulator' if args.sdk == 'iphonesimulator' else '')
    compiler = ['xcrun', '--sdk', args.sdk, 'clang', '-target', target, '-isysroot', str(sdk)]
    registration = work / 'register.c'
    registration.write_text('#include <gst/gst.h>\n#include <gio/gio.h>\n'
        'extern void g_io_openssl_load(gpointer);\n'
        + ''.join(f'GST_PLUGIN_STATIC_DECLARE({plugin});\n' for plugin in plugins)
        + 'void buzztv_gst_register_static_plugins(void) {\n'
          '  static gsize initialized = 0;\n'
          '  g_return_if_fail(gst_is_initialized());\n'
          '  if (g_once_init_enter(&initialized)) {\n'
          '    g_io_openssl_load(NULL);\n'
        + ''.join(f'    GST_PLUGIN_STATIC_REGISTER({plugin});\n' for plugin in plugins)
        + '    g_once_init_leave(&initialized, 1);\n  }\n}\n')
    obj = work / 'register.o'
    subprocess.run([*compiler, *cflags, '-fPIC', '-c', str(registration), '-o', str(obj)], check=True)
    exports = archive_api_exports(archives, obj, declared_underscore_api(prefix / 'include/gstreamer-1.0/gst'))
    required = {'_gst_init', '_gst_element_factory_find', '_g_object_unref', '_buzztv_gst_register_static_plugins',
                '__gst_debug_category_new', '__gst_caps_type'}
    if not required.issubset(exports):
        raise ValueError(f'Missing required public symbols: {required.difference(exports)}')
    export_file = work / 'exports.txt'
    export_file.write_text('\n'.join(exports) + '\n')
    command = [*compiler, '-dynamiclib', '-o', str(framework / NAME), str(obj),
               '-Xlinker', '-install_name', '-Xlinker', f'@rpath/{NAME}.framework/{NAME}',
               '-Xlinker', '-exported_symbols_list', '-Xlinker', str(export_file)]
    command.extend(archive_linker_options(archives))
    subprocess.run([*command, *runtime_linker_options(options, sdk)], check=True)
    description = output(['file', str(framework / NAME)])
    if 'dynamically linked shared library' not in description:
        raise ValueError(description)
    actual = {line.split()[-1] for line in output(['xcrun', 'nm', '-gU', str(framework / NAME)]).splitlines() if line.split()}
    if actual != set(exports):
        raise ValueError(f'Exported API differs from allowlist: added={actual-set(exports)}, missing={set(exports)-actual}')
    install_names = output(['xcrun', 'otool', '-L', str(framework / NAME)])
    if any(str(prefix) in line or '/opt/homebrew/' in line for line in install_names.splitlines()):
        raise ValueError(f'Unexpected SDK/host dynamic dependency:\n{install_names}')
    headers = framework / 'Headers'
    for source in (prefix / 'include/gstreamer-1.0', prefix / 'include/glib-2.0', prefix / 'lib/glib-2.0/include'):
        shutil.copytree(source, headers, dirs_exist_ok=True)
    (headers / f'{NAME}.h').write_text('#pragma once\n#include <gst/gst.h>\n'
        '#ifdef __cplusplus\nextern "C" {\n#endif\n'
        'void buzztv_gst_register_static_plugins(void);\n'
        '#ifdef __cplusplus\n}\n#endif\n')
    # At the top level: iOS takes a framework with a Resources folder for a macOS one, looks for its
    # Info.plist in there, and refuses to install the app.
    shutil.copyfile(prefix / 'etc/ssl/certs/ca-certificates.crt', framework / 'cacert.pem')
    copy_licenses(archives, prefix, framework)
    with (framework / 'Info.plist').open('wb') as stream:
        plistlib.dump({'CFBundleIdentifier': 'tv.buzztv.GStreamer', 'CFBundleName': NAME,
                      'CFBundleExecutable': NAME, 'CFBundlePackageType': 'FMWK',
                      'CFBundleShortVersionString': '.'.join(args.version.split('.')[:3]),
                      'CFBundleVersion': args.build_number, 'MinimumOSVersion': args.minimum_ios,
                      'CFBundleSupportedPlatforms': ['iPhoneSimulator' if args.sdk == 'iphonesimulator' else 'iPhoneOS']}, stream)
    receipt = {'sdk': args.sdk, 'target': target, 'version': args.version,
               'plugins': plugins, 'api_symbols': len(actual), 'file': description,
               'install_names': install_names, 'archives': [{
                   'path': str(path.relative_to(prefix)), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()
               } for path in archives]}
    (framework.parent / 'framework-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(description)
    print(f'Validated {len(actual)} public symbols; no exported FFmpeg symbols')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--sdk', choices=['iphoneos', 'iphonesimulator'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--plugins', type=Path, default=Path(__file__).with_name('ios-plugins.txt'))
    parser.add_argument('--version', required=True)
    parser.add_argument('--build-number', default='1')
    parser.add_argument('--minimum-ios', default='15.0')
    build(parser.parse_args())
