#!/usr/bin/env python3
"""Reject wrong-platform/static slices, exposed codecs, or incomplete frameworks."""
import argparse
import importlib.util
import json
from pathlib import Path
import plistlib
import re
import subprocess

spec = importlib.util.spec_from_file_location('ios_framework', Path(__file__).with_name('build-ios-framework.py'))
framework_tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(framework_tools)


def verify(bundle):
    with (bundle / 'Info.plist').open('rb') as stream:
        libraries = plistlib.load(stream)['AvailableLibraries']
    variants = {entry.get('SupportedPlatformVariant', 'device') for entry in libraries}
    if len(libraries) != 2 or variants != {'device', 'simulator'}:
        raise ValueError(f'Expected two distinct device/simulator slices: {libraries}')
    receipts = []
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
        receipts.append({'variant': entry.get('SupportedPlatformVariant', 'device'),
                         'file': description.strip(), 'public_symbols': len(exports)})
    print(json.dumps({'passed': True, 'slices': receipts}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    verify(parser.parse_args().bundle)
