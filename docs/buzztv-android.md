# Building GStreamer for Android

Produces a drop-in replacement for the official
`gstreamer-1.0-android-universal-<version>.tar.xz`, so the Android app links a
GStreamer we control and can patch instead of the prebuilt one from
gstreamer.freedesktop.org.

Based on cerbero `1.28` (`CERBERO_VERSION` in `cerbero/enums.py`), which builds
the `1.28` branch of the gstreamer monorepo.

## Prerequisites

`bootstrap` below installs the host packages itself, from the list in
`cerbero/bootstrap/linux.py`. Pass `--system=no` instead if your distribution is
already set up and you would rather cerbero did not touch it.

One requirement is not in that list: **autoconf 2.71 or newer** on the host, plus
the automake and autopoint that come with it. `recipes/zvbi.recipe` generates its
`configure` with the host autotools because zvbi requires 2.71 while cerbero's
build tools pin 2.69 -- see the zvbi section below. The recipe fails with a clear
message if what it finds is older.

Everything else -- NDK r29, the Rust toolchains, the build tools -- cerbero
downloads itself.

## Configuration

Two config files, used together with the upstream universal Android config:

```sh
CB="./cerbero-uninstalled -c config/cross-android-universal.cbc \
                          -c config/buzztv-gstreamer-branch.cbc \
                          -c config/buzztv-android.cbc"
```

The order matters, and so does the fact that only one of those file names
contains `universal`: cerbero resolves the per-arch `.cbc` paths in
`buzztv-android.cbc` relative to the directory of whichever `-c` file has
`universal` in its name.

`config/buzztv-android.cbc` limits the build to arm64 and armv7, the ABIs the app
ships; x86 and x86_64 are in the upstream universal tarball but nothing links
them. `config/buzztv-gstreamer-branch.cbc` pins the monorepo to a pre-patched
branch, explained under the baseparse backport below.

This build wants tens of gigabytes. To put the build tree somewhere other than
cerbero's default of `~/cerbero`, add one more `-c` file that sets `home_dir`
rather than editing a committed one, so no local path ends up in the repository.

## Build

```sh
$CB bootstrap --assume-yes
$CB fetch gstreamer-1.0                        # creates the monorepo clone
./tools/buzztv-prepare-gstreamer-branch.sh     # builds the buzztv-1.28 branch
$CB package -f -o <output-dir> gstreamer-1.0-buzztv-android
```

`package` writes two tarballs; the app needs the one without the `-runtime`
suffix, which carries the static archives, the `.la` files, the pkgconfig files
and `share/gst-android/ndk-build`. Re-run
`buzztv-prepare-gstreamer-branch.sh` whenever a patch is added under
`recipes/gstreamer-1.0/` or upstream `1.28` moves; `-f` lets `package` overwrite
an existing tarball.

## Local changes against upstream cerbero

### 1. `recipes/openssl.recipe`: hardware AES on 32-bit Android

`aes_v8_set_encrypt_key` is mis-assembled for 32-bit Android. The `adr
$ptr,.Lrcon` that sets up the round-constant pointer is emitted only when the
perlasm flavour name matches `/32/`, and `android-arm` in OpenSSL's
`Configurations/15-android.conf` uses flavour `void`. The register still holds
the -2 bad-key-size sentinel when the first `vld1.32` reads through it, so every
AES operation reaching the ARMv8 crypto-extension path faults on armv7.

The patch tests `!~ /64/` instead, which is what every other 32-bit-only block in
that file already does. Verify on the built archive:

```sh
llvm-objdump -d --disassemble-symbols=aes_v8_set_encrypt_key <prefix>/armv7/lib/libcrypto.a
```

There must be an `adr` between the `tst`/`bne` argument checks and the first
`veor q0, q0, q0`. The official prebuilt has none; this build does. An app
working around the defect by setting `OPENSSL_armcap=0` -- which disables
hardware crypto on every 32-bit device -- can stop doing so, after a check on
hardware.

This is an upstream OpenSSL bug affecting any 32-bit Android build, and worth
reporting there.

### 2. `recipes/gst-plugins-rs.recipe`: the workspace library, and trimming it

Two changes.

**`libgstrsworkspace.la`.** The melded workspace archive is installed as
`lib/libgstrsworkspace.a`, but `gstrsworkspace.pc` advertised
`-L${libdir}/gstreamer-1.0` -- the wrong directory -- and no `.la` was generated
at all, while every Rust plugin's `.la` lists `libgstrsworkspace.la` in
`dependency_libs`. `libtool-find-lib` in `share/gst-android/ndk-build/tools.mk`
searches the `-L` paths for `lib<name>.la`, finds nothing, falls back to a bare
`-lgstrsworkspace`, and the link fails. That is why `rsclosedcaption`, and with
it `cea608tojson`, cannot be linked from the official prebuilt. Both halves are
fixed; this is an upstream cerbero bug, reproducible in the shipped tarball.

**`ANDROID_CARGO_PACKAGES`.** On Android the workspace is trimmed to the plugins
the app links -- `closedcaption` today. `cargo_packages` is the single source of
truth for what is compiled *and* for what is packaged, since the recipe only
enables a plugin whose cargo package is listed, so trimming it trims the whole
build. Two things had to be handled for that to work:

* The `gst<component>/v1_22` features exist to raise the minimum GStreamer API
  version, and a `dep/feature` is only valid when `dep` is a dependency of a
  package being built. A trimmed workspace does not have most of them and cargo
  fails rather than ignoring them, so `prune_unavailable_features()` derives the
  set from the enabled packages' manifests. It stays correct when
  `ANDROID_CARGO_PACKAGES` changes.
* dragonfire moves object files that appear in *more than one* plugin archive
  into the workspace library. With a single plugin nothing is shared, so it
  writes no archive at all -- while the `.pc`, the `.la` and the file lists all
  still name one. The recipe now creates an empty archive in that case, which
  links as a no-op, rather than making all of that conditional.

### 3. `recipes/gstreamer-1.0/0001-baseparse-*.patch`, via the `buzztv-1.28` branch

Backport of gstreamer!12032, which landed after the 1.28 branch and first ships
in 1.30. Without it the video parsers let `GstBaseParse` interpolate duplicated
PTS and HEVC frames come out reordered.

This patch is **not** in a recipe `patches` list, and must not be: all GStreamer
recipes share one checkout of the monorepo (`recipes/custom.py`), and cerbero
applies patches with `git am`, which commits. HEAD then no longer equals the
recipe commit, so the next patch-less sibling recipe -- `gst-plugins-base-1.0`,
`gst-plugins-bad-1.0`, ... -- takes the `shutil.rmtree(src_dir)` branch of
`Git.extract_impl()` and re-checks-out a clean tree. The patch survives for
`gstreamer-1.0` alone and is silently gone for everything built after it.

Instead `tools/buzztv-prepare-gstreamer-branch.sh` commits the patches onto a
`buzztv-1.28` branch in the source clone and `config/buzztv-gstreamer-branch.cbc`
pins `recipes_commits`. `custom.GStreamer` propagates that commit to every
gstreamer recipe, so all subprojects build from one consistent, pre-patched tree
and no recipe has a reason to re-extract.

Verify (the API is `duplicat**ed**`, not `duplicate`):

```sh
llvm-nm --defined-only <prefix>/arm64/lib/libgstbase-1.0.a | grep gst_base_parse_set_allow_duplicated_pts
llvm-nm --undefined-only <prefix>/arm64/lib/gstreamer-1.0/libgstvideoparsersbad.a | grep -c gst_base_parse_set_allow_duplicated_pts
```

One definition, and a non-zero count -- 12 here, one per parser that opts in.

### 4. `recipes/zvbi.recipe` (new) and `teletext` enabled in `gst-plugins-bad`

`teletextdec` is the only teletext decoder in GStreamer and needs libzvbi, which
upstream cerbero has no recipe for. The blocker was never technical: zvbi's
`COPYING.md` opens with `License: GPL-2+`, which would make
`libgstreamer_android.so` -- and anything linking it -- a GPL work.

The same file then says **all files in `src/*`, the library, are LGPL-2+**, and
names the exceptions: `src/pdc.*` and `src/packet-830.*` are GPL-2 (also
`src/ure.*` MIT, the DVB headers and `strptime.*` LGPL-2.1+, `videodev2k.h`
GPL-2+ or BSD-3-Clause). Exactly two references reach the GPL-2 units from LGPL
code, both in `packet.c`; `vbi_decode_vps_pdc`, called from the same file, is
defined in the LGPL-2+ `vps.c`. So `0001` drops those two translation units and
both calls:

```sh
llvm-nm --defined-only <prefix>/armv7/lib/libzvbi.a \
  | grep -cE ' (T|t) (vbi_pil_|vbi_pty_validity|vbi_decode_teletext_830|_vbi_pil_)'
llvm-nm --undefined-only <prefix>/armv7/lib/libzvbi.a | grep -c 'vbi_pil_'
```

Both must print 0, and `vbi_fetch_vt_page` -- the teletext page decoder -- must be
present. What is lost is PDC and packet 8/30 local time:
`VBI_EVENT_LOCAL_TIME` and `VBI_EVENT_PROG_ID` never fire. Network
identification (`parse_bsd`) is unaffected. `pdc.h` stays in `LIBZVBI_HDRS`
because `event.h` and `vps.h` use `vbi_program_id` and `vbi_pil` in their own
public declarations; headers emit no object code, so the archive is clean either
way.

**This rests on a legal reading -- that the `src/*` clause governs those files --
which is a decision for a human, not a build setting.**

The other zvbi patches are Android cross-build fixes with no licensing content:
bionic has pthread in libc and ships no libpthread (and the existing fallback
probe calls `pthread_create()` with no arguments, which clang under C23
rejects); `nl_langinfo` is declared only from API 26 while `<langinfo.h>` exists
at every level; `AC_FUNC_MALLOC`/`AC_FUNC_REALLOC` assume non-GNU behaviour when
cross compiling, which `config/windows.config` already works around the same way;
and gettext's `lib-link.m4` links iconv by absolute path, which `post_install()`
rewrites to the `-liconv` / `libiconv.la` form the rest of cerbero uses. `0004`
ships a `LICENSING-NOTE.md` next to `COPYING.md`, because the license folder
would otherwise show only the GPL-2+ headline.

The plugin name for a `GSTREAMER_PLUGINS` list is `teletext`; the element is
`teletextdec` and the entry point `gst_plugin_teletext_register`. Its only
external symbols are `g*`, `gst*` and `vbi_*` -- no pango -- so an app that sets
`GSTREAMER_INCLUDE_FONTS := no` is unaffected. It outputs RGBA video or
`text/x-raw` (utf-8 or pango-markup).

### 5. No SVG overlay on Android

`gst-plugins-bad`'s `rsvg` plugin, and the librsvg it needs, are skipped for
Android: 297 MB of static archive on arm64 and one of the longest Rust builds in
the tree, for a plugin an Android app has no use for. This touches
`recipes/gst-plugins-bad-1.0.recipe` and `packages/base-system-1.0.package`,
which is what shipped the library.

### 6. `packages/gstreamer-1.0-buzztv-android`

The subset of the SDK the app's plugin list resolves to, rather than every
sub-package. The package file lists the categories and what each contributes.

### 7. `recipes/gstreamer-1.0/0002-androidmedia-*.patch`: multichannel audio sinks

`openslessink` takes S16LE/U8 stereo at most, so GStreamer on Android can't
output 5.1/7.1 PCM or compressed passthrough. The patch adds two elements to
the `androidmedia` plugin (which the app already links, so there's no new
`GSTREAMER_PLUGINS` entry). Upstream has no equivalent: as of 2026-09 there's no
AAudio or AudioTrack sink in gst-plugins-bad `main`, and no merge request or
issue for one. The patch goes in through the `buzztv-1.28` branch, like the
baseparse one in section 3.

Both sinks are registered at `GST_RANK_NONE`, so `autoaudiosink` and playbin's
default still pick `openslessink`. Create them by name.

Like `openslessink`, both implement `GstStreamVolume`: `volume` (0.0-1.0) and
`mute`. The app looks its volume control up by that interface, and muting the
unfocused Multi Screen tiles depends on it. `audiotracksink` applies it with
`AudioTrack.setVolume()`. AAudio has no volume control, so `aaudiosink` scales
the PCM itself, and a change reaches the output after what the device has
already buffered. A bitstream can't be scaled, so on passthrough both sinks
send silence on `mute` or at `volume` 0, and any other volume has no effect.

| | `aaudiosink` | `audiotracksink` |
| --- | --- | --- |
| API | NDK AAudio, `libaaudio.so` loaded at runtime | `android.media.AudioTrack` over JNI |
| registered from | API 26 (the element doesn't exist when libaaudio is missing) | API 23 (`AudioTrack.Builder`) |
| PCM formats | F32LE, S16LE; plus S32LE, S24LE (packed) from API 31 | same |
| PCM channels | 1-2; 1-8 from API 32 (`AAudioStreamBuilder_setChannelMask`) | 1-8 |
| PCM rates | 8000-192000, resampled by the framework | same |
| IEC 61937 | API 34+ (`AAUDIO_FORMAT_IEC61937`), only with `passthrough=true` | API 24+ (`ENCODING_IEC61937`), only with `passthrough=true` |
| device buffer | `buffer-time` (200 ms by default); the platform may raise it | 100 ms, or `getMinBufferSize()` if larger; `buffer-time` isn't used |

**AudioFlinger's heap.** Up to Android 13, AudioFlinger allocates all of a
process's tracks from a single 1 MiB heap, and it rounds each track's frame
count up to a power of two. On the p6 (API 33):

| track | frames asked | frames allocated | bytes |
| --- | --- | --- | --- |
| `audiotracksink`, 7.1 float, 48 kHz | 4800 | 8192 | 262,376 |
| `audiotracksink`, 5.1 float, 48 kHz | 4800 | 8192 | 196,840 |
| `aaudiosink`, 7.1 float, 48 kHz | 9600 | 16384 | 524,520 |

So the app can hold only three 7.1 `audiotracksink` tracks at once, about five
at 5.1, and a single 7.1 `aaudiosink` one. The next fails with `not enough
memory for AudioTrack` and its pipeline errors out, which is what a Multi
Screen tile with a track of its own ran into. Stereo tracks are small enough
for nine. A passthrough track counts too: E-AC-3 is 32768 frames of 4 bytes
through `audiotracksink`. The sinks can't make room for more, so the app has
to keep few real tracks, for instance by giving only the audible player an
audio sink. Android 14 allocates from larger pools: the G Series (API 34) held
five 7.1 `aaudiosink` tracks and a stereo one, about 3.2 MB, without a
failure.

**Channel layouts**, as GStreamer `channel-mask` → Android mask. These are the
layouts ExoPlayer's and mpv's AudioTrack outputs open:

| channels | `channel-mask` | Android |
| --- | --- | --- |
| 1 | none | `CHANNEL_OUT_MONO` |
| 2 | `0x3` | `STEREO` |
| 3 | `0x7` | `STEREO \| FRONT_CENTER` |
| 4 | `0x33` (rear), `0xc03` (side) | `QUAD` |
| 5 | `0x37` (rear), `0xc07` (side) | `QUAD \| FRONT_CENTER` |
| 6 | `0x3f` (5.1 rear), `0xc0f` (5.1 side) | `5POINT1` |
| 7 | `0x13f` | `5POINT1 \| BACK_CENTER` |
| 8 | `0xc3f` | `7POINT1_SURROUND` |

The side-surround variants map onto the back-surround Android layout with the
same channel count. AC-3 and AAC decoders emit either one, the two channels sit
in the same slots, and Android's "5.1" means back surround anyway. No layout in
the table needs reordering. Anything else is converted by an `audioconvert`
upstream of the sink.

**Passthrough** (`passthrough` property, default `false`). The sink payloads
the input as IEC 61937 with `gst_audio_iec61937_payload()` and plays it as
2-channel 16-bit:

| caps | IEC 61937 rate |
| --- | --- |
| `audio/x-ac3, framed=true`, 32/44.1/48 kHz | codec rate |
| `audio/x-eac3, framed=true, alignment=frame`, 32/44.1/48 kHz | 4 × codec rate (192 kHz for 48 kHz E-AC-3) |
| `audio/x-dts, framed=true, block-size={512,1024,2048}`, 32/44.1/48 kHz | codec rate |

The caps need a parser (`ac3parse`, `dcaparse`) in front of the sink. That's
also what makes decodebin/playbin skip the decoder once the sink advertises
them. TrueHD and DTS-HD aren't offered because GStreamer's payloader can't pack
them. E-AC-3 has to be frame-aligned: upstream's payloader refuses
`alignment=iec61937` (a check that has been inverted since it was written). So
E-AC-3 frames with fewer than six audio blocks aren't packed the way the
standard wants; broadcast E-AC-3 uses six. The IEC 61937 rate is never clamped
to the mixer's native rate. That clamp is what kept mpv from passing E-AC-3
through on the p6 (libmpv-android-video-build PR #5).

Which passthrough codecs each sink offers:

* `audiotracksink`, API 29+: the ones `AudioTrack.isDirectPlaybackSupported()`
  reports for the current output. That reflects what the HDMI sink (the TV's or
  AV receiver's EDID) accepts. It asks about `ENCODING_AC3` / `E_AC3` / `DTS`
  and then sends IEC 61937 regardless, as mpv does on these boxes. The probe
  runs at NULL→READY, or when `passthrough` is turned on after that. Before
  the probe the sink offers all three, so `ac3parse ! audiotracksink
  passthrough=true` links in NULL like any other pipeline. After it, a codec
  the output doesn't take fails negotiation. To learn the supported set before
  building the pipeline, take a spare sink with `passthrough=true` to READY and
  query its pad caps. Changing `passthrough` sends a reconfigure event
  upstream, so an already negotiated upstream can renegotiate.
* `audiotracksink`, API 24-28: all three. A track the output can't take fails
  to open, and the pipeline errors out.
* `aaudiosink`, API 34+: all three. AAudio has no capability query, so set
  `passthrough` only when the output is known to take them.

On API 32-33 (the p6 is 33) passthrough is `audiotracksink` only.

**Threads.** `audiotracksink` makes every JNI call on one thread it owns
(`audiotrack-jni`); the state-change, streaming and ring buffer threads only
queue work to it. This matters because attaching a thread the app created, such
as a tokio worker, to the VM has wedged MediaCodec in this app before. The
JavaVM comes from androidmedia's existing `gst_amc_jni_*` plumbing, i.e. the
app's `gst_android_get_java_vm` hook; there's no new JNI setup. Both sinks
write without blocking (AAudio with a 10 ms timeout, AudioTrack with
`WRITE_NON_BLOCKING`) and check the ring buffer state on every pass, so a pause
or flush never waits on a full device buffer. Both reopen the stream or track
when the output goes away (`AAUDIO_ERROR_DISCONNECTED`, `ERROR_DEAD_OBJECT`),
e.g. on HDMI replug.

**Position.** `audiotracksink` counts the position in device frames, at the IEC
61937 rate for passthrough (192 kHz for E-AC-3). It takes it from
`AudioTrack.getTimestamp()`, extrapolated from the last answer while that is
under 2 s old, and otherwise from `getPlaybackHeadPosition()`.
`getTimestamp()` is never polled on every write, because each poll is a HAL
call. It's polled every 500 ms once it has answered since the last `play()`,
and every 50 ms before that, for at most 2 s. After ten polls in a row with
no usable answer, the sink asks only every 10 s, across seeks and pauses,
until one of those polls answers or the track is released. The count is kept
per track, and the sink creates a new track on every format change and every
READY→PAUSED. A timestamp from before the last `play()` is ignored, so a
resume can't run ahead by the length of the pause. The position never passes
what has been written, and backward steps under 20 ms are held off: AudioTrack
corrects its timestamps back by a few milliseconds now and then. A larger step
back is taken as a real correction. A playback-head step back counts as a
32-bit wrap only when it actually crosses 2^32 and stays within what has been
written, and a stray 0 read is ignored.

On the p6 the `hdmi_bitstream` port can't report a position for the first few
seconds of a passthrough start. The audio HAL process
(`android.hardware.audio.service`) then logs `get_presentation_position:
Operation not permitted` about 100 times a second for about 3.3 s, some 330
lines per start. The sink polls at most every 50 ms and backs off once polls
go unanswered, so nearly all of those come from Android's audio server itself
and can't be avoided from here. Once the stream is running the port answers,
and steady playback logs none.

`ci/buzztv/required-elements.txt` makes CI refuse to publish a tarball whose
`libgstandroidmedia.a` lacks either element, so a patch that stops applying
fails the build rather than the app.

**Switching the app** (iptv-flutter, a follow-up there): `create_audio_sink()`
in `coreapi/features/gstreamer_player/src/pipelines.rs` makes
`audiotracksink`, or `aaudiosink` for PCM only, instead of `openslessink`. Keep
`qos=true`, and keep an `audioconvert` in front of it. `channel_mix_filter`'s
stereo downmix (BuzzTV-Dev/BuzzTV#203) can then pass 5.1/7.1 through when the
Audio Output setting asks for them. `Android.mk` needs no change. Before
blaming a sink for stereo output, check whether the HDMI profile advertises
multichannel at all:

```sh
adb shell dumpsys media.audio_policy | grep -A30 -i hdmi   # the output's channel masks and encodings
adb shell dumpsys media.audio_flinger | grep -iE 'channel (count|mask)|format'   # what the track actually got
```

If the profile is stereo only, Android downmixes whatever the sink sends. The
p6 (rk3588, API 33) is such a box. Its only PCM mix port, `primary output`,
is PCM 16-bit, 44.1/48 kHz, mask `0x3`. Its HDMI `hdmi_bitstream` direct port
takes AC-3, E-AC-3 (JOC too), DTS, DTS-HD and IEC 61937 up to 192 kHz. So on
the p6 a 5.1 track opens with mask `0xfc` and is mixed down to stereo, and
passthrough through `audiotracksink` is the only way to get more than two
channels to a receiver.

## What the trimming is worth

Measured on this branch, both ABIs in one tarball:

| | tarball | plugins (arm64) |
| --- | --- | --- |
| `gstreamer-1.0`, the full SDK | 494 MiB | 248 |
| the subset package alone | 456 MiB | 242 |
| plus the Rust workspace trim | 320 MiB | 195 |
| plus dropping librsvg | **256 MiB** | 195 |

Note where the money was. The subset package on its own is worth ~8% and
**nothing** in build time: `gst-plugins-bad` and friends depend on x264, x265 and
the rest as build dependencies whether or not a package ships them, so the same
91 recipes get built either way. The two recipe-level changes are what pay,
because they stop work from happening at all -- the full Rust workspace and
librsvg are the two longest builds in an Android run.

Remaining candidates, in size order, none of them linked by the app:
`libwebrtc-audio-processing` (47 MiB, behind `webrtcdsp` in effects), `dav1d`
(named unconditionally by the codecs package), `libharfbuzz` and `libavcodec`
(the latter is needed -- the app uses `avdec_ac3`/`eac3`/`mp2`).

## CI: `.github/workflows/buzztv-android.yml`

Mirrors the GitLab job (`.gitlab-ci.yml`'s "cerbero cross-android universal":
bootstrap, fetch, package) with three differences:

* it builds `gstreamer-1.0-buzztv-android`, not the full SDK;
* it builds **one ABI per job** (`cross-android-arm64.cbc`,
  `cross-android-armv7.cbc`) rather than the universal config in one job, so each
  job fits inside a runner's 6 hour limit -- a hosted runner has far fewer cores
  than a workstation. `ci/buzztv/assemble-universal.sh` then puts the halves back
  into the `arm64/` + `armv7/` layout the app extracts, and refuses to publish a
  tree missing anything in `ci/buzztv/required-plugins.txt`;
* it publishes a **release asset**, because a workflow artifact needs a token and
  an API call to download while a build script wants a plain URL.

The committed configs are not used verbatim by CI: `config/buzztv-android.cbc`
lists `universal_archs`, which a per-ABI build does not want. The workflow writes
its own localconf and shares only `config/buzztv-gstreamer-branch.cbc`, which is
why that pin lives in its own file.

### Debug info on armv7

`config/cross-android-armv7.cbc` carries upstream's
`variants.override('nodebug')`, and whether it takes effect depends on how the
build is invoked: a universal build never applies it -- which is why the
official prebuilts, and any local universal build here, ship armv7 *with* debug
info -- while a per-ABI build does. Since CI builds one ABI per job, the first
release came out with armv7 stripped: `libavcodec.a` was 13 MiB against 72 MiB
on the other side of the same tarball.

The workflow therefore passes `-v debug` explicitly, for parity with the
prebuilt it replaces. The cost is roughly 70 MiB of download; the alternative is
no symbolication of GStreamer frames in armv7 crash reports, on the 32-bit
devices where they are most needed. The variant only adds `-g` --
`-Doptimization=s` and assertions are the same either way -- so this changes what
can be debugged, not what is executed.

Note that cerbero's Debian bootstrapper runs `apt-get install` without an
`apt-get update` first -- fine against the prepared images the GitLab CI uses,
but a runner's package index can be older than the mirrors it points at, and then
install fails with exit 100. The workflow refreshes the index first.

Trigger it with `workflow_dispatch` (tick `publish` to cut a release) or by
pushing an `android-*` tag. The published assets are the tarball and its
`.sha256`, at:

```
https://github.com/<owner>/<repo>/releases/download/<tag>/gstreamer-1.0-android-universal-<version>.tar.xz
```

## Using the result

The app consumes `<prebuilt-dir>/<version>/{arm64,armv7}/...`, with the version
pinned in its fetch script and in its gradle build; both must agree. Extract the
devel tarball into that layout under the built version number and point both pins
at it, with `GST_SHA256` set from the published `.sha256`.

Changing the plugin set is a decision on the app side: its `GSTREAMER_PLUGINS`
list and the runtime list that registers the static plugins must move together,
and `ci/buzztv/required-plugins.txt` here should follow.

## Not done

**`amcvideodec` rendering into an application-supplied `Surface`.**
`amcvideodec` always configures MediaCodec against its own `SurfaceTexture` and
outputs `GLMemory`, so the dataspace and the 10-bit depth an HDR display needs
are gone before any sink sees the frame -- no sink can recover them. Teaching it
to accept an application `Surface` and `releaseOutputBuffer(render=true)` is what
would make HDR work through GStreamer, and it is upstream-scale feature work
rather than a recipe change.

### 8. `0003-mpegtsdemux-*.patch` and `0004-queue2-*.patch`: live MPEG-TS rewind

TV and mobile builds use the same `buzztv-1.28` source branch generated by
`buzztv-prepare-gstreamer-branch.sh`: upstream `1.28`, then patches 0001–0004.
These are BuzzTV-only patches, not upstream GStreamer contributions. The next
archive version is `1.28.9.1`; the existing `1.28.7.1` package is not replaced.

A live HTTP source can answer a byte-duration query successfully with `-1`
(unknown). tsdemux previously converted that value as an unsigned byte offset,
producing a TIME SEEKING endpoint around 683 million seconds. Patch 0003 rejects
unknown durations and converts BUFFERING byte ranges with the existing PCR
index, preserving disjoint ranges and the current downloading range.

Patch 0004 makes that window usable for rewind:

- queue2 excludes overwritten bytes from lookup and reads, propagates rejected
  refetches without wedging its writer, and bounds partial reads. A synchronous
  refill is rechecked before waiting. When a wrapped range changes ownership,
  both mapping origins move together so eviction and range order stay correct.
- tsdemux advertises ring seeking only for pull mode or an upstream source that
  supports byte seeks. Decoder pre-roll stays above the retained byte floor.
  Accurate retries revalidate the original target, distinguish expiration from
  pending refill, and stop if ingest has evicted that target.
- PCR time conversion keeps its closed index across a soft seek flush; hard
  flushes still invalidate it. A single PCR at byte zero cannot divide by zero.

Local validation uses upstream 1.28 revision `e81057b9bc` plus all four patches.
The series applies cleanly and reproduces the tested source tree. All 18
mpegtsdemux checks and 15 queue2 checks pass. Modified demuxer and queue2 sources
compile for ARM64 and ARMv7, and ARM64 links into the Android shared library.
The regressions include wrap/refetch content, overlapping eviction, rejected
and synchronous seeks, pre-roll boundaries, soft/hard flushes, moving retention
and incremental refill ahead of a requested target.

The final source passes on a Pixel 4a (Android 13, Impeller OpenGLES): actual
backward MPEG-TS playback after wrap (138.558 s to 129.076 s, then forwards),
Go Live, short-pause continuation and expired-pause recovery. The ring holds
8,388,608 logical data bytes; the filesystem reports 8,396,800 allocated bytes
on this phone. A second session starts from zero; disposal closes every ring
descriptor and removes the files. Storage-pressure headroom must account for
allocation overhead.

[Run 46726920784](https://github.com/BuzzTV-Dev/cerbero/actions/runs/46726920784)
passes clean ARM64, ARMv7 and universal packaging from code revision e442d2b0,
with release publishing disabled. A subsequent Pixel 4a APK links the ARM64
SDK from that run and passes MPEG-TS rewind after wrap (request 75.555118 s →
native 74.142, 74.642, 75.142 s), shared-session fullscreen entry/return and
MPEG-TS → HLS stream reset. The old ring is closed before HLS opens from zero;
HLS rewind, Go Live and expired-pause recovery also pass.

Neither patch adds the mobile engine or its full storage-pressure and screen
integration matrix. App prebuilt pins and defaults remain unchanged.


### 9. `0005-queue2-*.patch`: safe active retention budgets

Positive active changes to `ring-buffer-max-size` now relocate retained bytes into
new memory/file backing before swapping the store. Growth does not resurrect
previously overwritten bytes; shrinking keeps the newest physical bytes and
preserves valid logical offsets and disjoint source intervals. A failed allocation
or file-copy/rename leaves the old capacity and store intact. Setting zero while
active is rejected; changing backing kind requires teardown. File replacement is
atomic on the same filesystem and keeps `temp-location` stable. Temporary peak
storage/memory during relocation includes both old and staged backing stores.
Callers must read the resulting size to distinguish success from a rejected resize.

The private readable `ring-buffer-resizable` capability distinguishes this from
older queue2 builds whose size property changes the modulus without relocating
bytes. Mobile/TV callers must check it before resizing an active ring. Reader and
writer geometry is refreshed after lock-releasing waits/callbacks. Buffering queries
snapshot range values and statistics under the queue lock, then query upstream
without holding that lock or retaining live range pointers.

Host queue2 checks: 21 pass, including grow/shrink for memory and files, exact
shrunk file size, failed staging, active-disable safety, disjoint refetch ranges,
reentrant query/resize, and blocked reader/writer continuation. The two original
resize checks failed before the fix (overwritten range start0 rather than1024);
the query regression failed with a mixed old/new range snapshot. Removing the
reader refresh makes its regression return incorrect bytes. All21 checks also
pass with AddressSanitizer and UndefinedBehaviorSanitizer. The changed queue2 C
object compiles for Android ARM64 and ARMv7 against the existing SDK. Full SDK
package CI and mobile runtime budget integration are separate pending checks.

That five-patch series uses archive version `1.28.9.2`; app SDK pins remain
unchanged until package/runtime acceptance. This remains a BuzzTV-only patch on
the generated `buzztv-1.28` source branch, without an upstream contribution.

The complete five-patch series also applies cleanly to the freshly fetched upstream
1.28 tip `a91551efa784e319ba75d587a54d4955f65dad22`; both changed source/test
files match the host-tested versions byte for byte.


### 10. `0006-mpegtsdemux-*.patch`: retained KEY_UNIT preroll

A retained byte floor can cut away the normal decoder preroll. Feeding the
remaining delta frames into MediaCodec can exhaust its input buffers before the
next IDR. Scanning one stream while outputting another can also fill a bounded
branch queue before every selected video stream has a sync point.

The pull-mode TIMESHIFT KEY_UNIT path now discovers an IDR for each H.264 stream
without output, bounded by the captured retained byte window. It then revalidates
transport-byte coverage and replays from the earliest required PES. Already
expired, discarded pre-RAP bytes are not needed. A missing sync point or an
expired required prefix fails without waiting past the captured window. Ordinary
non-ring seeks and the existing ACCURATE path keep their behavior.

Replay preserves the complete PES, including any leading delta AUs. Removing
those AUs would assign their timestamp to the later IDR and alter parser-derived
DTS. MediaCodec instead waits for a framed sync point before accepting decoder
input. No synthetic GAP is used: a seek while paused must preroll a real new
picture. Hard flush clears discovery/replay state and the replay phase retires
its per-stream gates after all RAP PESs have been reached.

Validation on 2026-12-04:

- The host mpegtsdemux suite passes 30 checks. New regressions cover retained
  KEY_UNIT preroll, absent repeated SPS/PPS, staggered video GOPs with decoded
  100 ms queues, missing/expired sync data, hard flush during discovery and after
  replay, and multi-AU timestamp/paused-preview parity against uninterrupted
  playback. Restoring the previous flush state makes both flush tests stall;
  restoring PES trimming makes the timing and paused-preview tests fail.
- Changed demux and Android MediaCodec plugin archives compile for ARM64 and
  ARMv7 using NDK 28.2.13676358. The multi-AU differential uses a one-second
  queue allowance, matching the player's real audio branch, with a 1 MiB
  per-queue byte limit; it does not claim a strict 100 ms interleave guarantee.
- A clean candidate was linked into the actual mobile verification APK and run
  under ARM64 translation on an Android 35 Pixel 6 emulator. Baseline rewind and
  post-grow/shrink/read-ahead-limit near-floor rewind both resumed with advancing
  positions. Go Live sustained playback within about 2.6 seconds of the retained
  edge. A paused rewind changed the video-area pixels, then stayed pixel-identical
  and position-stable until Play. Public disposal left no ring file descriptors
  or scratch cache files. The trial APK SHA256 was
  `5bb27499d460650f3381da362bda38d0e54831b9beffc594f2f2c96a80ba12b2`.
- A read-only native review found no remaining actionable issues. Diagnostic
  ERROR markers and forced DEBUG thresholds were removed before the final trial.

The six patches apply on upstream 1.28 tip
`ee6c720b4ff4142248ba86423db47e8462d975d0`, producing the local private
`buzztv-1.28` head `1d33d6e` (the changed demux/MediaCodec files are byte-identical
to the tested candidate before that upstream refresh). The next archive version
is `1.28.9.3`; full SDK CI and playback with that complete archive are separate
checks. The trial linked patched archives into an isolated 1.28.9.2 SDK.

This is native mobile-host evidence, not production GStreamer adapter parity,
real-phone acceptance, audible-audio acceptance (the emulator ran without audio),
iOS acceptance or completion of the full retained-buffer matrix. Existing app
SDK pins and media_kit defaults remain unchanged. No upstream post or push is
part of this BuzzTV-only patch.


## 11. Bounded backward discovery for retained live-edge seeks

Patch0007 handles a retained window whose latest video RAPs precede the initial
2.5-second seek lookback. Discovery retries progressively earlier retained
bytes, with geometrically increasing spans and a freshly checked floor. Its
captured end remains fixed. Soft stream/packetizer resets retain PCR and codec
configuration; full-PES replay and its prefix validation remain unchanged.
Already-fatal discovery/replay failures now post specific bus errors instead
of leaving only the base demuxer's generic flow error.

A decoded staggered-video regression keeps the first80% of the existing10-second
fixture and seeks1ms before its retained end. It fails before this patch and
passes afterward. All31 host demux checks pass, including the existing bounded
missing-RAP, prefix-expiry, hard-flush and multi-AU timing/paused-preroll cases.
The candidate compiles and links for Android ARM64 and ARMv7. Independent source
review reports no actionable finding.

The complete1.28.9.3 SDK passed initial phone checks, but intermittent repeated
Go Live failed before any rate change. Patch0007 alone still reproduced it.
The following patch addresses the distinct offset conversion failure.

## 12. Retained time-to-byte seek mapping

Patch0008 converts a target inside an advertised retained interval through the
same forward PCR model used for BUFFERING. It searches only that interval, keeps
preroll above its floor and below its exclusive end, and preserves ordinary file
and ahead-of-cache refetch estimates. Fatal read, discovery-boundary and expired
accurate-seek failures include specific bus diagnostics.

On Pixel4a/Android13, diagnostics captured a failed Go Live requesting byte
274,719,296 when the live fixture had produced about19MB. The independent inverse
PCR estimate can extrapolate beyond the actual retained ring. A deterministic
sparse-PCR-index regression reproduces an out-of-file estimate without this
mapping and passes with it. Its oracle checks an in-range transport read; real
fixture tests separately verify decoded RAPs and timestamps. All32 host demux
checks pass after rebuilding both the test and the dynamic demux plugin. Merely
building the test executable does not rebuild that separately loaded plugin.

Both modified Android ABI archives compile. An isolated mobile-host APK using
the full1.28.9.3 SDK plus these demux changes passes ring wrap, active resizing,
read-ahead controls, near-floor rewind,20 rewind/Go Live cycles, sustained Go Live
and paused preview on the Pixel4a. The paused picture changes (mean13.291) and
then remains pixel-identical and position-stable until Play. Independent source
review reports no actionable finding. This is prototype evidence; it does not
complete the production adapter, full rewind matrix, iOS or audible acceptance.

All eight patches target generated buzztv-1.28 on upstream1.28 revision
790ba4b68ce7db4f3e9385c3001f6198328eb9d9. Trial1.28.9.4 full-package [CI47855839197](https://github.com/BuzzTV-Dev/cerbero/actions/runs/47855839197)
passes both ABIs and universal assembly with release publishing skipped. The downloaded ZIP matches
SHA2562d2a98f6e48ec3b1fd5805b3708b8041d1c29628448f1505a39fdbc4fd316fb5, and its archive matches
SHA2562452db4cdfdbcfea5bd777239e82335a30885571df66f35cc1debe731e8f6f37. Both trimmed ABI libraries link.
The actual merged mobile-host APK, using the unmodified complete archive, passes ring wrap,
resize/read-ahead, near-floor rewind,20 rewind/Go Live cycles, sustained Go Live and paused preview on
a task-owned API35 Android phone emulator with ARM64 translation. An inspected crop inside the video
changes after paused rewind (mean8.201), then stays pixel-identical and position-stable until Play.
The APK matches the standalone ARM64 link and SDK CA; all four staged Java files match the SDK.
APK SHA25622af5b1bef2806303eacfa6df0dd9a8a79f74781faa228e7ce050fab1447ae69.
This no-audio emulator does not establish audible or full production/iOS acceptance. The busy physical
phone is not used for these tests. App SDK pins and engine defaults remain unchanged; no release publishing
or upstream contribution is included.


## 13. Explicit adaptive request headers (trial1.28.9.5)

Patch0009 adds an explicit `extra-headers` GstStructure property to adaptivedemux2.
The download helper copies it under its transfer lock and applies it to its HTTP
requests. Replacing/clearing the map removes previous explicit values; inherited
User-Agent is replaced rather than duplicated. Non-string and CR/LF values are
ignored at this native property boundary. The application must validate its inputs
and report malformed requests before playback. Automatic resource-specific Host
and Range headers are not copied from an unrelated upstream request.

The property test fails on the previous plugin. The real local-server helper test
checks master/variant/refresh/segment/key-style requests, replacement, clearing and
single-agent behavior; removing only header application makes it fail. Restoring
it passes2header checks and27HLS parser checks. Both Android ABI archives compile,
and read-only review finds no actionable issue. These are helper/API checks, not
full HLS playback or production-adapter acceptance. App controller/FFI and rewind
proxy wiring are still separate prerequisites. No app SDK pin or engine default
changes, release tag, release publication or upstream post is included.


## 14. Explicit cookies versus the automatic jar (trial1.28.9.6)

Actual encrypted HLS playback found an additional distinction: libsoup can
replace a manually appended Cookie with its automatic jar. A key on a different
host name then lost the caller's explicit Cookie. Patch0010 disables the jar on
that message only when a validated explicit Cookie is applied, following
souphttpsrc's dedicated cookies-property behavior. Clearing the override leaves
subsequent requests free to use their normal jar again.

The expanded local-server helper regression seeds sid=inherited, then requires
sid=explicit, sid=next and the inherited value after clear. It fails without this
fix and passes with it. Native playback with the candidate controller/FFI source
passes four opens of the same encrypted HLS URL, including replaced/empty headers
and blank-agent fallback. Master, refreshed media playlists, TS segments and AES
keys on localhost versus127.0.0.1 all carry the current values, and playback
advances. Both Android archives compile and read-only review finds no actionable
Cookie delta. These host checks do not replace Android emulator/full-package or
iOS acceptance. Trial195 run47879790117 was cancelled after the confirmed gap;
trial196 supersedes it, with release publishing disabled. App pins/defaults stay
unchanged and task3.5 still includes other pending settings/control obligations.


## 15. HTTP source retry limits (trial 1.28.9.7)

Patch0011 corrects souphttpsrc counting the first request before comparing its
retry budget: retries=1 now permits recovery after one failed HTTP500/503 rather
than making only one request. The documented -1 unlimited policy also bypasses
the request-entry limit. Its backoff doubles only until the configured cap;
there is no signed shift after31 failures, and the internal attempt counter
accommodates the full public signed-int retry budget. Permanent client refusals
remain immediate. These are BuzzTV-only changes on generated buzztv-1.28.

The C regression fails before the boundary fix and passes afterward. It covers
0/1/3 and unlimited limits,500/503,403 refusal, recovery after one failure and
40 failures with positive capped backoff. Actual host HTTP video playback using
the private soup plugin verifies per-open0/1/5, default behavior and stored
Reconnect off. Independent review found no remaining issue after correcting the
backoff. Android/iOS builds and runtime acceptance are separate gates; trial197
does not change app pins or either production default.

The full eleven-patch series applies cleanly to refreshed upstream1.28
5d9b0f47d5c522ed0099a5044ba6aba1736ec689, producing tree
dcd5ff845d4eef8da5e4d2806ce45821c2394431. The source checkout merged
that upstream revision and the retry regression still passes. Trial197 Android
is dispatched explicitly without publishing; push CI is skipped to avoid
duplicating the ongoing trial196 iOS packaging/probe run.


## 16. Retained HLS timeline after origin exhaustion (trial 1.28.9.8)

Patch0012 preserves a paused live buffer after ENDLIST. A finite-safe retained
seek callback is supplied only by HLS; DASH retains its previous behavior and
does not substitute its clock-derived live bounds for finite media. HLS keeps
its established segment-time mapping when a final update is parsed, and carries
that provenance through later ended reloads or rendition synchronization. A
standalone VOD still starts at zero.

A focused parser regression fails before the mapping fix, including a second
ended reload, and passes afterward. Parser and protocol-boundary suites pass.
Real host playback with a30,000-byte cache evicts history, reports10..18 seconds
while live and10..20 after ingest ends, then seeks14 and resumes advancement.
The same test initially fails with no retained native range on stock GStreamer.
Independent source review is clean after fixing the finite-DASH and reload
cases. SDK196 emulator playback verified bounded origin requests but reproduced
the lost range; it does not establish corrected emulator acceptance.

Trial198 includes patches0011 and0012, superseding trial197 for Android runtime
verification. It is built with publish=false. The ongoing trial196 iOS packaging
run stays separate, and app pins/defaults remain unchanged.


## 17. Per-open adaptive request timeout (trial 1.28.9.9)

Patch0013 exposes a private adaptivedemux2 `request-timeout` property backed by
its actual libsoup session. The default remains10 seconds; zero disables the
request timeout. It is configured per open, before downloads begin. Runtime
mutation of an active session is outside this contract. Property handlers use
the downloader's transfer lock without holding the demux object lock.

Host regressions cover HLS/DASH property defaults and changes, an actual stalled
downloader request (1 second fails, zero succeeds), and real HLS child requests
with2.4-second latency (1 fails; zero,3 and the legacy default play). The
companion controller/FFI validates0..3600 seconds, applies the equivalent direct
source policy and uses read/connect inactivity timeouts in the HLS proxy,
allowing healthy long downloads. These host checks do not establish Android or
iOS timeout acceptance. Trial199 contains all13 patches; trial198's rewind proof
remains tied to its complete12-patch archive. App pins and production defaults
remain unchanged.


## 18. Complete SDK198/199 source provenance and runtime checks (2026-12-08)

The completed ARM64 and ARMv7 job logs for both SDK198 and SDK199 identify
upstream1.28 a95e81a26cdf44cd61b8ad18472743bdb67a6e86. Earlier5d9b0f4
series receipts describe the host proof before the additional upstream subparse
performance fix; they are not the completed archives' base. The private
buzztv-1.28 source has now merged that fix. Clean12/13-patch application on
a95e81a gives trees323999b8501ad880e6697d7a9ccf70ea62d40e2c and
41791acf6e99816685c62228859e13a3c1fcfe9d respectively; the latter matches
private source f0b4fcd4. HLS parser, adaptive property/downloader and soup
suites pass on the aligned source.

SDK198 Android run48092503389 passes both ABIs and universal assembly with
publication skipped. Complete archive SHA256:
e55356683858a9e19c5860b7abd46bd81de8dbe906c5ba596c56dc4936e681e5.
Owned mobile-emulator direct/proxy retries, retained HLS seek/resume after
exhaustion and bounded MPEG-TS wrap/near-floor/6controls/moving-video checks
pass. Direct/proxy timeout1 versus0 also passes with2.4-second response
latency; proxy timeout termination preserves cached native seek/playback.

SDK199 Android run48102061086 passes both ABIs and universal assembly,
publish=false. Complete archive SHA256:
f0204b9dc5d5489c093e703cf2dc87044cc6044bb451dd4b0031e159e21d305c.
The owned mobile emulator uses this entire unmodified SDK: an actual delayed
adaptive child request fails with timeout1; timeout0 plays advancing moving
video. Timeout3 and the inherited legacy default also play the same delayed children with advancing moving video. No
physical phone or TV was used; no production defaults/pins or release gates
change. The corrected iOS198 build remains separate and in progress.


## 18. Per-session Software video decoder (trial 1.28.9.10)

Patch0014 adds the private decodebin3 `buzztv-software-video-decode` policy.
Set it before playback to exclude hardware Video/Image decoder factories from
this instance's cache. Default remains ranked hardware/software selection.
Registry ranks never change, so simultaneous/default sessions keep their own
policy. The setter invalidates a reused instance's cached lists under the same
factory lock used by readers. Hardware audio policy is unchanged.

The host regression actually selects higher-ranked fake hardware Video/Image
decoders or the software decoder; Default -> Software -> Default fails without
the patch, and the Image case failed separately before covering JPEG/MJPEG's
classification. All six decodebin checks pass. Clean application of all14
patches on upstreama95e81a produces tree28794934497bcfba2f0487096fe01b34afad2034,
matching private buzztv-1.28 sourced2b9be32. Native/controller tests cover explicit
selection, resets and visible rejection on old SDKs, direct MediaCodec or
embedded Linux. Complete Android/iOS archive/runtime acceptance is pending;
application pins/defaults are unchanged. Assembly checks the private capability
string in each ABI's playback archive.

The iOS198 replacement run48101671457 passed the earlier ccache failure but
both slices then failed zvbi configure: Automake1.16 is required, while the
bundled build tool is1.15.1. The iOS workflow now installs the existing Automake
host prerequisite through Homebrew before bootstrap and logs automake/aclocal
versions. zvbi already prepends the host autoreconf directory for its complete
host autotools chain. The dependency list is unchanged. The three packaging
host guards and YAML parsing pass; full native SDK/runtime proof requires the
replacement CI run. Raw recipe logs are retained in the support checkpoint.


## 19. Timestamped VOD Buffer Time (trial 1.28.9.11)

Patch0015 adds private decodebin3/multiqueue media-time read-ahead and one
compressed byte-admission budget shared across streams. Time uses actual
segment timestamps, including rate conversion, and survives native interleave
updates. Decoder/interleave reserves remain a lower bound. Budget exhaustion
is a valid shorter refill; an oversized compressed packet fails visibly.
Credits return on pop, flush, rejected pushes, pad release and teardown.

The host acknowledges actual root-pipeline preroll with the generation-stamped
`buzztv-preroll-state` property. A completed paused cache can wait indefinitely;
incomplete budget-blocked preroll has a bounded deadline. Real flushes and
READY/PAUSED transitions retire old acknowledgements. Late unused pads do not.
No streaming callback queries pipeline state or inverts the admission locks.

Inherited BaseSrc `buzztv-max-blocksize` bounds opt-in HTTP/file CPU staging,
including when downstream proposes an oversized allocation pool. Zero preserves
native pool/allocator behavior. The host reserves two64KiB source chunks outside
the compressed budget. This is a cache admission bound, not a total-RSS promise;
decoder frames and in-flight upstream/demux working packets are separate.
Adaptive VOD downloaders own their requested fragment horizon; the host clears
the decodebin time request on handover. None/Off/live retain existing behavior.

Host verification passes multiqueue, BaseSrc, filesrc, decodebin and local Soup
suites (external Internet ICY test excluded). Real progressive fast/tail-index
MP4, MKV, MPEG-TS, chunked VBR TS and multi-audio/sparse-subtitle MKV tests pass
1/8seconds, byte-ceiling, paused position, seek/rate/resume and cleanup checks.
Tail MP4 exercises actual HTTP ranges. The public KEY_UNIT TS seek lands at
28.1seconds for a30-second request; the test records this and verifies resumed
playback, not frame-accurate seeking. HLS origin counts change by seven one-second
fragments for1vs8seconds, on top of required native reserve; Off/inherited differ
by at most one dispatched fragment. Source bitrate queries are disabled for the
explicit progressive policy, including the unknown-length chunked VBR fixture.

The full Rust suite passes372tests on private and stock SDKs; required workspace
Clippy,60Dart controller/harness tests and affected analysis pass. Optional
strict all-target Clippy still reports pre-existing test/example lint findings.
Two independent source reviews have no remaining actionable findings. Clean
application of15patches on upstream75048ece yields tree
`3f507dadaf3942968e7059d9256f2e699624398b`, matching private buzztv-1.28
`b2440d913b75dbfbf5bcbf8b9168ee4d11d551cc`.

Android assembly rejects missing facade, multiqueue or BaseSrc capabilities in
either ABI. Trial SDK/emulator acceptance is separate and pending. Production
app pins/defaults and the parent mobile gitlink remain unchanged; mobile native
settings/adapter and full platform acceptance tasks remain open. No phone or TV
was used for these checks.

## 20. iOS framework SQLite linker fallback

SDK200 device job147677917707/run48122865675 completed all87 static recipes,
then the framework helper rejected `sqlite3` as a missing bundled archive.
The existing libsoup recipe intentionally uses platform SQLite on Apple, so
`-lsqlite3` now follows the existing system-library allowlist and target SDK
`-isysroot`. A packaged archive still takes precedence; unknown libraries and
host search paths remain rejected. Resolved pkg-config inputs are recorded
before classification for future diagnostics.

The new regression reproduces the failure before the fix and verifies platform
fallback plus packaged-archive precedence afterward. All four iOS host guards
and both Android assembler guards pass; independent source review is clean.
This does not prove a successful actual framework link or runtime acceptance.
Native patches, package version and production app pins/defaults are unchanged.
The old device and simulator jobs both subsequently failed; a corrected
non-publishing workflow is required for actual iOS acceptance.

## 21. Push-mode seek segment in tsdemux (trial 1.28.9.12)

Patch 0016 fixes a race in upstream's `tsdemux`, seen on a Pixel 4a in catch-up
playback. A seek marks each stream for a new segment before the BYTES seek
reaches upstream, whose flush is what stops the streaming thread. Old data that
the thread pushes in between uses up the marks, and the flush drops the segment
it sent. Playback then goes on from the right picture with its position counted
from zero, and the log says "Internal data flow problem" or "Got data flow
before segment event". The patch keeps what the seek armed and arms it again as
the flush ends.

Host checks, against system GStreamer 1.28.10:

- The `mpegtsdemux` check suite passes, 33 of 33, with a new test that pushes old
  data between the TIME seek and its flush. Without the patch that test fails.
- 300 random seeks in a 300-second MPEG-TS file, each sent as soon as the last
  one prerolled: 112 to 161 positions lost without the patch, 1 with it. That one
  is the first seek of the run. It lands 14 seconds early with and without the
  patch.
- The 16 patches apply to upstream 75048ece and give tree
  `3cb8e29d91223b90b8d7d7ffc6de3b4ca2a1c442`.

Production app pins and defaults are unchanged.

## 22. MPEG-TS estimates after seeks (trial 1.28.9.13)

Patch 0017 fixes two more upstream faults in `mpegtsdemux`, found on the same
phone. Skipping back 10 seconds and then forward 30 in a catch-up programme ended
it, and the app went on to live.

- The first PAT after a seek became the reference offset, while the PCRs seen
  before the seek were kept. The 300-second fixture then claimed to last 20210
  seconds.
- `ts_to_offset` measured between neighbouring groups of PCRs. Seeks leave groups
  that overlap, whose negative gap wrapped: the seek asked for byte 881002637 of a
  28876988-byte file.

The reference offset now lives as long as the observations, and a seek uses the
closest observation on either side of its target, wherever it is in the list.
Past the last one it uses the bitrate of everything up to it.

Host checks: the `mpegtsdemux` suite passes, 34 of 34. The new test fails with
either half of the fix taken out. The 17 patches apply to upstream 75048ece and
give tree `28b5d5f4dbd4476e5bcba5dcd3eb0a73e6d3e1fd`.

On a Pixel 4a, with this demuxer linked into the 1.28.9.11 SDK (arm64 only): ten
PiP skips in a row and eight time bar seeks in catch-up land where they should,
and four seeks in the live buffer show pictures as old as the player says.
Without the two patches the same skips lost the position or ended the programme.

## 23. The first MPEG-TS seek after opening (trial 1.28.9.14)

An MPEG-TS file has no index, so `tsdemux` turns a time it has not reached into a
byte with the bitrate so far. Right after opening that is the bitrate of the first
moments, and the first seek can land far from its target. In the 300-second
fixture, whose opening is quieter than the rest, seeks to 295, 240, 150 and 35 s
landed at 252, 204, 127 and 28 s.

BuzzTV's player core corrects that: a seek that lands more than 5 seconds off is
sent again, now with the PCRs read where the first one landed. The core can't help
when the opening is busier than the rest. The first guess is then past the end of
the file, and playback ends there.

Patch 0018 keeps a guess out of the last eighth of what has not been seen yet.
Seeks inside what has been seen are not touched, nor are sources that report no
size, such as a live stream, or pull mode.

Host checks:

- The `mpegtsdemux` suite passes, 35 of 35. The new test fails without the change:
  the seek asks for byte 3713376 of a 1410000-byte stream.
- First seeks in the fixture, sent again as the core does, land at 293.2, 238.2,
  148.1 and 33.1 s on the second try.
- The core's own test, in a file with a quiet opening and in one with a busy
  opening, passes. With 0017 alone the busy one ends playback.
- The 18 patches apply to upstream 75048ece and give tree
  `0775b96caa077a56c57023e39821ca7d7a674fd1`.

On a Pixel 4a, with this demuxer linked into the 1.28.9.11 SDK (arm64 only), first
seeks in catch-up to 85.3, 152.8 and 293.0 s first landed at 77.2, 139.6 and
265.5 s, and the core's second try followed within the same second. The pictures
then show the time the player says.

Production app pins and defaults are unchanged.

## 24. Stopping an HLS or DASH stream (trial 1.28.9.15)

Stopping `hlsdemux2` while it downloads could hang for good, and once aborted the
app: `download_request_set_uri: assertion failed: (request->in_use == FALSE)`, seen
in the iOS simulator while changing channels quickly. The code is shared by every
platform, and upstream's 1.28 and main branches have it too.

- **0019.** PAUSED to READY stopped the streams without the scheduler lock, while
  the scheduler thread ran their callbacks. The two could wait for each other's
  lock. They also changed the same request and state, which is the likely cause of
  the abort. The streams are now stopped with the lock held. A thread waiting for a
  stream to be prepared has let go of it, so it is still woken up.
- **0020.** The download thread's quit was lost if it came before the thread had
  started its loop, and joining the thread then never returned.
- **0021.** The output task could start waiting for data after flushing had begun,
  and joining it then never returned.

Host check: many short plays of a live HLS channel at once, each stopped after 5 to
150 ms, for 45 seconds. Without the patches the plugin hangs within the first
hundred stops or so, in the ways 0019 and 0020 describe; 0021's was seen once those
two were in. With all three there were 7206 stops without a hang, and 2407 more in
a build with random pauses added to the stream's stop. The abort itself was not
reproduced on the host, so that 0019 cures it is an inference from the code.

The Android SDK is built, not published (run 52374678135), and both ABIs hold the
patches. On an API 35 emulator with arm64 translation it made 4825 quick stops, and
BuzzTV's mobile app changed live channels and sought in an HLS film with it. The
hangs did not show there with 1.28.9.14 either, in some 23000 stops, so that is a
regression check, not proof of the fix.

The 21 patches apply to upstream 75048ece and give tree
`5824e6b717f524228d18fc5a4225584eca67abd6`.

Production app pins and defaults are unchanged.

## 25. Changing HLS channels quickly on a phone (trial 1.28.9.16)

On a Pixel 4a (Android 13, 1.28.9.15), 40 seconds of quick changes between live HLS
channels hung one player and then crashed the app. The crash report holds both.
Upstream's 1.28 branch has the two faults, and main still has the first.

- **0022.** Crash in `g_thread_unref (NULL)`, called from
  `gst_gl_display_add_context`. It looks a thread up among the display's contexts,
  and unreferenced the thread of each one that didn't match. A context has no thread
  until it is activated, nor once it has shut down, so one player starting while
  another stopped could crash. The iOS framework holds this code too, but BuzzTV's
  player there makes no GL context.
- **0023.** When the first frame couldn't be released to the surface, as when the
  codec is stopped at that moment, the decoder's loop freed the frame's buffer while
  holding `gl_lock`. Freeing it waits for the GL thread, which was waiting for that
  lock. The decoder could then never be stopped, and the app abandoned the player
  after 5.5 seconds.

The Android SDK 1.28.9.16 with these two is built, not published (run 52778023531).

## 26. A slot added while decodebin3 stops (trial 1.28.9.17)

On the same phone, 1.28.9.16 hung on the third channel, in another place, and the
app opened nothing after that.

- **0024.** An input could add a multiqueue slot while `decodebin3` went to READY.
  That hung the stop for good, in two ways: freeing the late slot joined its thread
  while holding the selection lock the thread was waiting for (the phone's hang), or
  the slot waited for the multiqueue's state lock while stopping the multiqueue
  joined threads waiting for the selection lock. No slot is added any more once the
  stop has begun. Upstream's 1.28 and main have this fault. iOS uses the same code.

Host check, with delays added where a slot is made and where its thread takes the
lock, and stops at random moments: 9 hangs in about 1130 stops without the patch,
none in about 1060 with it. Both ways of hanging were seen without it.

The 24 patches apply to upstream a9657aa and give tree
`a955fdaa5b731a4fc3fe8a15bb3f2a674444ae71`.

The Android SDK 1.28.9.17 with it is built, not published (run 52788162384). On the
phone it had no hang in 305 channel changes, but crashed once, in hlsdemux2.

## 27. A rendition started twice at a discontinuity (trial 1.28.9.18)

- **0025.** `hlsdemux2` starts the selected renditions again whenever the video
  playlist reaches a new discontinuity. One still waiting for its own playlist was
  started a second time, and when the playlist arrived before that second start ran,
  an assertion in `gst_adaptive_demux2_stream_mark_prepared` aborted the app. One
  that had failed, after its connection broke, aborted it as well, in
  `gst_adaptive_demux2_stream_load_a_fragment`. Now neither is started. Upstream's
  1.28 and main have this fault. iOS uses the same code.

Any live channel with separate audio and a discontinuity (at an advert, or when the
encoder restarts) can meet it, most easily as it starts. The phone's test channel has one every 300
seconds. Host check, with one at every segment, the audio playlists answered after a
random delay, and 20 ms added after a rendition's start: a player opening the channel again
and again aborted in both runs without the patch. With it, 375 starts played, and one
channel played on for 22 seconds past several discontinuities. With the audio's
connections cut, it aborted at the next discontinuity without the last part of the
patch, and not with it.

The 25 patches apply to upstream a9657aa and give tree
`5cc329f438cd0fc13517b0fdd1ff49db840ab910`.

The Android SDK is published as `android-1.28.9.18` (run 52800679064). On the phone it
stopped all 1,038 opens of 12 rounds of quick channel changes, with no hang and no crash.

## 28. Lost sound or picture, restarted packet counters and quality changes (trial 1.28.9.19)

- **0026.** Once all tracks of a stream had reached `decodebin3`, the output of each one
  without an output yet was set up as soon as its pad was idle, which can be before its caps arrived.
  Its decoder was then looked up by what the demuxer had announced
  (`audio/mpeg, mpegversion=4, profile=lc`, no `stream-format`), none accepts that, and
  the track was dropped as missing a plugin. A channel opened without its sound, or
  without its picture, or never began. Such a pad is left alone now until its caps event,
  which sets the output up. Upstream's main has this fault. A slot that is reused for
  another stream still has the caps of the one before and isn't covered.
- **0027 and 0028.** Upstream's 0fcf108d and bb8af1f8 (for 1.30), without their change
  to the plugin documentation. Some servers restart the MPEG-TS continuity counters at
  each HLS segment. `tsdemux` took that for lost packets and threw the start of every
  segment away, with its keyframe, so the picture smeared all the time. The adaptive
  demuxers (HLS, DASH, MSS) now tell it to ignore the counters. MPEG-TS over plain HTTP
  still uses them.
- **0029.** With the counters ignored, upstream's version never finds the program of a
  stream whose program tables are packed back to back (every PMT packet with a pointer):
  it read the end of the table before as a new one. Now the first table is looked for as
  it is with the counters used.
- **0030.** The hardware decoder closes and opens its codec when an adaptive stream changes
  size. Downstream still held the last frames of the old codec, and releasing them failed:
  the error ended the stream at the first new frame. Such frames leave the codec alone now.
  Upstream's main has this fault.
- **0031.** Those last frames came out black, since closing the codec deleted their texture.
  It stays until the last of them is gone. Upstream's main has this fault too.

Host checks. 0026: a player opening an HLS stream with subtitles lost its sound in 1 of
72 starts, and with 50 ms added before a track's caps in 8 of 8; with the patch and the
same delay in none of 8. 0027 and 0028: five segments made by `ffmpeg` one by one smeared
from the second segment on, and play clean with the patches. 0029: a file rewritten so that
every PMT packet has a pointer gave nothing without the patch, and plays with it.

- **0032.** All of those last frames were lost with the codec, up to a second of them, and the
  picture was black meanwhile. The decoder waits until downstream has shown them before it
  closes the codec, for three seconds at most without progress. A stop during a change of
  size doesn't start the decoder's loop again: it could have waited for good, and the stop
  with it.

Phone checks (Pixel 4a, an HLS film whose server is silent for 20 seconds, so its quality
changes): without 0030 the change ended the stream in 2 of 4 runs. Without 0032 the picture
was black for 0.9 seconds at each change. With all three, the screen recordings of 3 runs
show no black picture and no gap over 0.12 seconds. (Those ran 0032 before its part about a
stop was added.)

The 32 patches apply to upstream a9657aa and give tree
`717bfb10a948b720a7af34290e76d99c229f93f3`.

Production app pins and defaults are unchanged.
