#!/usr/bin/env python3
"""Run the framework's registration/capability probe in a newly owned simulator."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile


def run(command, **kwargs):
    return subprocess.check_output(command, text=True, **kwargs).strip()


def verify(framework, receipt):
    framework = framework.resolve()
    with (framework / 'Info.plist').open('rb') as info:
        minimum_ios = plistlib.load(info)['MinimumOSVersion']
    devices = json.loads(run(['xcrun', 'simctl', 'list', 'devices', 'available', '--json']))['devices']
    candidates = [(runtime, device) for runtime, entries in devices.items() if '.iOS-' in runtime
                  for device in entries if device['name'].startswith('iPhone') and device.get('isAvailable')]
    if not candidates:
        raise RuntimeError('No available iPhone simulator runtime; cannot claim SDK runtime acceptance')
    runtime, device = candidates[-1]
    owned = run(['xcrun', 'simctl', 'create', 'BuzzTV-GStreamer-SDK-CI', device['deviceTypeIdentifier'], runtime])
    try:
        subprocess.run(['xcrun', 'simctl', 'boot', owned], check=True)
        subprocess.run(['xcrun', 'simctl', 'bootstatus', owned, '-b'], check=True, timeout=180)
        with tempfile.TemporaryDirectory(prefix='buzztv-gst-ios-probe-') as directory:
            work = Path(directory)
            (work / 'Frameworks').mkdir()
            staged = work / 'Frameworks' / framework.name
            shutil.copytree(framework, staged)
            (staged / "BuzztvGStreamer").chmod(0o755)
            source = work / 'probe.c'
            source.write_text(r'''
#include <BuzztvGStreamer/BuzztvGStreamer.h>
#include <gio/gio.h>
#include <stdio.h>
int main(void) {
  g_setenv("GST_PLUGIN_SYSTEM_PATH_1_0", "", TRUE);
  g_setenv("GST_PLUGIN_PATH_1_0", "", TRUE);
  gst_registry_fork_set_enabled(FALSE);
  gst_init(NULL, NULL);
  buzztv_gst_register_static_plugins();
  buzztv_gst_register_static_plugins();
  const char *names[] = {"vtdec", "hlsdemux2", "osxaudiosink", "tsdemux", "appsink", NULL};
  for (int i = 0; names[i]; ++i) {
    GstElementFactory *factory = gst_element_factory_find(names[i]);
    if (!factory) { fprintf(stderr, "missing factory: %s\n", names[i]); return 1; }
    gst_object_unref(factory);
  }
  GstElement *adaptive = gst_element_factory_make("hlsdemux2", NULL);
  GstElement *ring = gst_element_factory_make("queue2", NULL);
  if (!adaptive || !ring || !g_object_class_find_property(G_OBJECT_GET_CLASS(adaptive), "extra-headers")
      || !g_object_class_find_property(G_OBJECT_GET_CLASS(ring), "ring-buffer-resizable")) {
    fprintf(stderr, "missing private request-header/rewind SDK capability\n"); return 2;
  }
  gst_object_unref(adaptive);
  gst_object_unref(ring);
  if (!g_tls_backend_supports_tls(g_tls_backend_get_default())) {
    fprintf(stderr, "static TLS backend unavailable\n"); return 3;
  }
  puts("BUZZTV_IOS_SDK_PROBE_PASS");
  gst_deinit();
  return 0;
}
''')
            target = work / 'probe'
            sdk = run(['xcrun', '--sdk', 'iphonesimulator', '--show-sdk-path'])
            subprocess.run(['xcrun', '--sdk', 'iphonesimulator', 'clang', '-target', f'arm64-apple-ios{minimum_ios}-simulator',
                            '-isysroot', sdk,
                            '-I' + str(staged / 'Headers'), '-F' + str(work / 'Frameworks'),
                            str(source), '-framework', 'BuzztvGStreamer',
                            '-Wl,-rpath,@loader_path/Frameworks', '-o', str(target)], check=True)
            subprocess.run(['codesign', '--force', '--sign', '-', str(staged)], check=True)
            subprocess.run(['codesign', '--force', '--sign', '-', str(target)], check=True)
            result = run(['xcrun', 'simctl', 'spawn', owned, str(target)],
                         env=dict(os.environ, SIMCTL_CHILD_GST_REGISTRY_1_0=str(work / 'registry.bin')), timeout=90)
            if 'BUZZTV_IOS_SDK_PROBE_PASS' not in result:
                raise RuntimeError(result)
            receipt.write_text(json.dumps({'passed': True, 'runtime': runtime, 'owned_simulator': owned,
                                           'framework': str(framework), 'result': result,
                                           'physical_device_acceptance': False}, indent=2) + '\n')
            print(result)
    finally:
        subprocess.run(['xcrun', 'simctl', 'shutdown', owned], check=False)
        subprocess.run(['xcrun', 'simctl', 'delete', owned], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('framework', type=Path)
    parser.add_argument('receipt', type=Path)
    args = parser.parse_args()
    verify(args.framework, args.receipt)
