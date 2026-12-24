# FrameBridge patches

FrameLoad ports Quest games with [FramePort](https://github.com/spoopyghosty0/frameport) (GPL-3.0), whose FrameBridge
adapter (`libopenxr_loader_generic.so`) sits between a game and the Frame's OpenXR runtime. These patches fix games
that FramePort's own build does not run yet. FrameLoad ships no native code of its own; this folder is the complete
source of what it changes.

| Patch | For | What it fixes |
|---|---|---|
| `wait_balance.patch` | FramePort up to 1.4.0 | A game waits for a frame (`xrWaitFrame`) and never begins it, then waits again. Meta's runtime returns; SteamVR's blocks until the first frame is begun, which never happens when the waiting thread holds a lock the rest of the game needs. SWORDS of GARGANTUA (Unreal 4, OVRPlugin 1.89, GLES) stays on its loading screen forever: the render thread waits inside OVRPlugin's lock and the game thread waits for that lock in `ovrp_GetControllerState4`. The second wait now first gives the game 500 ms to begin the waited frame, then begins and ends it with no layers itself. `wait_balance=0` in the game's FrameBridge settings turns it off. FramePort 1.4.1 and later do this themselves (`native/adapter/wait_balance.c`), under the same setting, so the patch is not built for them. |

## Which FramePort gets a build

`PATCHES` names the last FramePort version each patch is for. A patch ends there once FramePort has a fix of its own:
it is never rebased onto that version, because the game would get both. `build.sh --patches <version>` lists the
patches for a version.

`.github/workflows/framebridge.yml` runs every day. When FramePort has published a release that patches are for and
that has no build here yet, it downloads that release, checks its adapters against FramePort's own `SHA256SUMS`,
applies the patches, runs FramePort's `native/build.py --only adapter` and publishes a prerelease
`framebridge-<FramePort version>-p<revision>` (`PATCH_REVISION`) with the patched adapters, their `SHA256SUMS`, the
release's `ORIGINAL_SHA256SUMS` and FramePort's `LICENSE` and `THIRD_PARTY_NOTICES.md`. The build runs FramePort's
code, so it has no right to write to this repository; a second job, which runs nothing from the build, publishes the
files. **When no patch is for that version, the run is green and says "No patches apply to this version".** That is so
since FramePort 1.4.1.

No FrameLoad release is needed for a new build: on the headset `frameload/installer/framebridge_patch.py` looks up the
newest one for the FramePort it runs and verifies every download against that build's sums. It replaces the adapter
inside FrameLoad's own FramePort only while that adapter is byte for byte the release's (`ORIGINAL_SHA256SUMS`). A
FramePort without a build ports with its own adapter.

A new patch, or a changed one: write it against the current FramePort, name it in `PATCHES` (`-` while FramePort has no
fix of its own), raise `PATCH_REVISION`, and run the workflow by hand or push a tag
`framebridge-<version>-p<revision>`. A run fails when a patch does not apply to a version it is named for; GitHub then
mails the repository owner. GitHub also switches the daily run off when the repository has had no activity for 60 days;
the Actions page has the button that turns it on again. `FRAMEPORT_VERSION` is the version the patches were written for.
