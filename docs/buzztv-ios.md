# BuzzTV iOS dynamic SDK (work in progress)

The `buzztv-ios.yml` workflow builds the private `buzztv-1.28` patch series for iOS arm64 and arm64 Simulator.
It builds the Android SDK dependency categories plus the Apple media/audio plugins, then selects the mobile
plugin manifest in `ci/buzztv/ios-plugins.txt`. Recorder muxers, teletext and Android/GL outputs are not registered.
The static archive closure is force-loaded into one dynamic framework per slice, except FFmpeg's libraries, which
carry private copies of each other's tables and so can only be linked on demand. The install name is
`@rpath/BuzztvGStreamer.framework/BuzztvGStreamer`. Static plugins and the OpenSSL GIO module register through
`buzztv_gst_register_static_plugins()` after `gst_init`; repeated calls are safe.

The linker uses visibility-aware `nm -m` records before allowing GStreamer/GLib API names. Private extern,
undefined, local, plugin implementation and codec symbols are excluded. Export equality and dynamic linkage
are checked after linking. Frameworks include public C headers, the same SDK CA bundle and license files.
The bundle verifier requires distinct device/simulator Mach-O platforms and arm64 slices. The simulator gate
creates/deletes its own iPhone simulator, loads the dynamic framework, registers twice and requires vtdec,
hlsdemux2, osxaudiosink, appsink, tsdemux, private headers/ring properties and a static TLS backend.

CI assembles a real XCFramework with xcodebuild, uploads a zip plus SHA256 and receipts, and publishes a release
only when explicitly requested or on an ios-* tag. A development branch push does not publish a release.
SDK cross-builds and bundle assembly use macos-15-intel. The separate runtime probe uses macos-15 (arm64); publication requires both assembly and that probe. Candidate zip artifacts can be inspected before scarce arm64 capacity becomes available.
See https://docs.github.com/en/actions/reference/runners/github-hosted-runners .

Before the first SDK run, three host packaging guards pass. A real Mac iOS Simulator miniature archive/link
reproduces the hidden-symbol problem with nm -gU and proves the corrected visibility filter exports only its
public fixture. Independent source review has no remaining actionable finding. This is packaging support,
not SDK, simulator playback, device, PiP, legal or production-adapter acceptance. Full builds and artifact
verification remain pending. Mobile pins, engine defaults and native feature-report gates are unchanged.


Two attempts at run47893186854 never acquired hosted arm64 runners: runner_id0, no build steps, with GitHub
annotations citing macOS arm64 capacity constraints. This is infrastructure failure, not a source/build result.
Builds now cross-compile both arm64 slices on Intel Xcode runners. The runtime probe remains an arm64 job, and
release publication still depends on it. The candidate artifact does not imply simulator runtime acceptance.


## Compiler-cache availability

The Intel SDK device job in run48081701752 completed bootstrap and source fetch,
then failed expat's CMake compiler check because its launcher was `ccache` and
the runner did not provide that executable. The iOS local configuration now
enables the launcher only when Python shutil.which finds it, and the host guard
reports availability. This preserves caching on configured hosts while allowing
a direct compiler invocation on the observed runner. No new host dependency is
installed. The superseded run is not SDK/runtime acceptance.


## The simulator slice only loaded on iOS 27 (1.28.9.15, run 52374419242)

Both slices built and the bundle was assembled. The probe first got no arm64 runner; run again, it failed on the
runner's iOS 26.2 simulator: `Symbol not found: _pipe2`. iOS has `pipe2` from 27.0, but the simulator SDK of Xcode
26.6 already lets a program link to it, so GLib and gst-plugins-bad called it. The device SDK doesn't, and the device
slice never used it. On a Mac whose only simulator is iOS 27.2 the same probe passes.

`config/ios.config` now answers Meson's check for `pipe2` with no. `verify-ios-bundle.py` also refuses a bundle whose
slices need different system functions, or one the SDK declares newer than the framework's minimum iOS. Run over this
bundle, it names `pipe2` in the simulator slice and passes the device slice for iOS 15. About 75 imports are declared
in no header (Objective-C, C++ and unwinder runtime entry points, mostly); the receipt lists them as unchecked.
