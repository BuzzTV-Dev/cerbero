#!/usr/bin/env python3
"""Reject wrong-platform/static slices, exposed codecs, or incomplete frameworks."""
import argparse
import importlib.util
import json
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile

spec = importlib.util.spec_from_file_location('ios_framework', Path(__file__).with_name('build-ios-framework.py'))
framework_tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(framework_tools)


# Large stack frames call it on devices, never in the simulator. It is as old as iOS 13.
DEVICE_ONLY = {'___chkstk_darwin'}
# From iOS 18.4: the availability check has to report it, or it checks nothing.
KNOWN_NEW = 'strchrnul'
SYSTEM_HEADERS = '''
unistd.h stdlib.h stdio.h string.h strings.h fcntl.h math.h time.h errno.h signal.h pthread.h wchar.h wctype.h
locale.h xlocale.h dlfcn.h netdb.h dirent.h poll.h spawn.h iconv.h resolv.h ifaddrs.h langinfo.h pwd.h grp.h
fnmatch.h glob.h ftw.h utime.h syslog.h termios.h execinfo.h copyfile.h sched.h semaphore.h sqlite3.h
sys/types.h sys/socket.h sys/stat.h sys/mman.h sys/time.h sys/uio.h sys/wait.h sys/event.h sys/sysctl.h sys/random.h
sys/resource.h sys/select.h sys/ioctl.h sys/statvfs.h sys/mount.h sys/un.h sys/utsname.h sys/xattr.h sys/clonefile.h
arpa/inet.h net/if.h netinet/in.h netinet/tcp.h mach/mach.h mach/mach_time.h mach-o/dyld.h malloc/malloc.h
os/log.h os/lock.h os/proc.h dispatch/dispatch.h libkern/OSCacheControl.h CommonCrypto/CommonCrypto.h
CommonCrypto/CommonRandom.h objc/runtime.h objc/message.h
Foundation/Foundation.h CoreFoundation/CoreFoundation.h CoreMedia/CoreMedia.h CoreVideo/CoreVideo.h
VideoToolbox/VideoToolbox.h AudioToolbox/AudioToolbox.h AVFoundation/AVFoundation.h CoreGraphics/CoreGraphics.h
Security/Security.h IOSurface/IOSurfaceRef.h Metal/Metal.h QuartzCore/QuartzCore.h UIKit/UIKit.h
'''.split()


def required_imports(nm_output):
    """The system symbols dyld must find for the framework to load: weak ones may be missing."""
    return {match.group(1) for line in nm_output.splitlines()
            if (match := re.search(r'\(undefined\) external (_\S+) \(from ', line))}


def check_same_imports(imports):
    """A function only the simulator's SDK offers is one no device, or an older simulator, may have."""
    difference = (imports['device'] ^ imports['simulator']) - DEVICE_ONLY
    if difference:
        raise ValueError(f'Only one slice needs these system functions: {sorted(difference)}')


def check_availability(imports, minimum_ios):
    """Reject functions the SDK declares newer than the oldest iOS the framework loads on.

    Returns the names no header declares, which stay unchecked.
    """
    names = sorted({name[1:] for name in imports if re.fullmatch(r'_[A-Za-z_]\w*', name)
                    and not name.startswith(('__Z', '_OBJC_'))} | {KNOWN_NEW})
    headers = ''.join(f'#if __has_include(<{header}>)\n#import <{header}>\n#endif\n' for header in SYSTEM_HEADERS)

    def errors_for(names):
        source = headers + 'void use(const void *);\nvoid probe(void) {\n'
        source += ''.join(f'  use((const void *)&{name});\n' for name in names) + '}\n'
        with tempfile.TemporaryDirectory(prefix='buzztv-availability-') as directory:
            probe = Path(directory) / 'probe.m'
            probe.write_text(source)
            return subprocess.run(
                ['xcrun', '--sdk', 'iphoneos', 'clang', '-fsyntax-only', '-ferror-limit=0', '-Wno-everything',
                 '-Werror=unguarded-availability', '-target', f'arm64-apple-ios{minimum_ios}', str(probe)],
                text=True, capture_output=True).stderr

    # Clang looks at availability only in a function without other errors, so the names no header declares go first.
    undeclared = set(re.findall(r"undeclared (?:identifier|library function) '(\w+)'", errors_for(names)))
    errors = errors_for([name for name in names if name not in undeclared])
    newer = dict(re.findall(r"error: '(\w+)' is only available on iOS ([\d.]+)", errors))
    if KNOWN_NEW not in newer:
        raise ValueError(f'The availability check does not work with this SDK: {errors[-2000:]}')
    if '_' + KNOWN_NEW not in imports:
        del newer[KNOWN_NEW]
    if newer:
        raise ValueError(f'Newer than iOS {minimum_ios}: {newer}')
    return sorted(undeclared)


def verify(bundle):
    with (bundle / 'Info.plist').open('rb') as stream:
        libraries = plistlib.load(stream)['AvailableLibraries']
    variants = {entry.get('SupportedPlatformVariant', 'device') for entry in libraries}
    if len(libraries) != 2 or variants != {'device', 'simulator'}:
        raise ValueError(f'Expected two distinct device/simulator slices: {libraries}')
    receipts = []
    imports = {}
    for entry in libraries:
        if entry['SupportedPlatform'] != 'ios' or entry['SupportedArchitectures'] != ['arm64']:
            raise ValueError(f'Unexpected platform/architecture: {entry}')
        folder = bundle / entry['LibraryIdentifier'] / entry['LibraryPath']
        if not folder.resolve().is_relative_to(bundle.resolve()):
            raise ValueError(f'Invalid framework location: {folder}')
        binary = folder / 'BuzztvGStreamer'
        description = subprocess.check_output(['file', str(binary)], text=True)
        if 'dynamically linked shared library' not in description:
            raise ValueError(description)
        exports = {line.split()[-1] for line in subprocess.check_output(
            ['xcrun', 'nm', '-gU', str(binary)], text=True).splitlines() if line.split()}
        allowed = set(framework_tools.api_exports(
            exports, framework_tools.declared_underscore_api(folder / 'Headers/gst')))
        if exports != allowed or '_buzztv_gst_register_static_plugins' not in exports:
            raise ValueError(f'Unexpected public symbols: {exports - allowed}')
        commands = subprocess.check_output(['xcrun', 'otool', '-l', str(binary)], text=True)
        # Mach-O LC_BUILD_VERSION uses PLATFORM_IOS=2 and PLATFORM_IOSSIMULATOR=7.
        expected = 7 if entry.get('SupportedPlatformVariant') == 'simulator' else 2
        if not re.search(r'\bplatform\s+' + str(expected) + r'\b', commands):
            raise ValueError(f'Mach-O build platform does not match XCFramework slice: {entry}')
        for required in ('Headers/BuzztvGStreamer.h', 'Headers/gst/gst.h', 'Headers/glib.h',
                         'Headers/glibconfig.h', 'cacert.pem', 'licenses'):
            if not (folder / required).exists():
                raise ValueError(f'Missing framework content: {folder / required}')
        if (folder / 'Resources').exists():
            raise ValueError(f'iOS refuses to install a framework with a Resources folder: {folder}')
        variant = entry.get('SupportedPlatformVariant', 'device')
        imports[variant] = required_imports(subprocess.check_output(
            ['xcrun', 'nm', '-m', '-u', str(binary)], text=True))
        with (folder / 'Info.plist').open('rb') as stream:
            minimum_ios = plistlib.load(stream)['MinimumOSVersion']
        undeclared = check_availability(imports[variant], minimum_ios)
        receipts.append({'variant': variant,
                         'file': description.strip(), 'public_symbols': len(exports), 'imports': len(imports[variant]),
                         'imports_without_availability': undeclared})
    check_same_imports(imports)
    print(json.dumps({'passed': True, 'slices': receipts}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    verify(parser.parse_args().bundle)
