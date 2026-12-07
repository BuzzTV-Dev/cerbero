# BuzzTV iOS dynamic SDK (work in progress)

The `buzztv-ios.yml` workflow builds the private `buzztv-1.28` patch series for iOS arm64 and arm64 Simulator.
It builds the Android SDK dependency categories plus the Apple media/audio plugins, then selects the mobile
plugin manifest in `ci/buzztv/ios-plugins.txt`. Recorder muxers, teletext and Android/GL outputs are not registered.
The static archive closure is force-loaded into one dynamic framework per slice. The install name is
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
The workflow uses macos-15, currently an arm64 standard hosted runner, and asserts host architecture.
See https://docs.github.com/en/actions/reference/runners/github-hosted-runners .

Before the first SDK run, three host packaging guards pass. A real Mac iOS Simulator miniature archive/link
reproduces the hidden-symbol problem with nm -gU and proves the corrected visibility filter exports only its
public fixture. Independent source review has no remaining actionable finding. This is packaging support,
not SDK, simulator playback, device, PiP, legal or production-adapter acceptance. Full builds and artifact
verification remain pending. Mobile pins, engine defaults and native feature-report gates are unchanged.
