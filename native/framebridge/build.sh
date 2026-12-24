#!/usr/bin/env bash
# Builds FramePort's FrameBridge adapter (libopenxr_loader_generic.so) with FrameLoad's patches.
#   build.sh <out dir> [FramePort version]     (default: FRAMEPORT_VERSION)
#   build.sh --patches <FramePort version>     only names the patches for that version (see PATCHES)
# Run by .github/workflows/framebridge.yml on Linux x86_64 (python3, curl, patch). Writes to <out dir>:
#   libopenxr_loader_generic-<abi>.so   the patched adapters
#   SHA256SUMS                          their checksums
#   ORIGINAL_SHA256SUMS                 the adapters the FramePort release ships (what FrameLoad may replace)
#   LICENSE, THIRD_PARTY_NOTICES.md     FramePort's: the adapters are its work, under the GPL-3.0
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"

patches_for() {
    local patch last
    while read -r patch last; do
        [[ -n "$patch" && "$patch" != \#* ]] || continue
        if [[ "$last" == "-" || "$(printf '%s\n' "$1" "$last" | sort -V | tail -n1)" == "$last" ]]; then
            echo "$patch"
        fi
    done < "$here/PATCHES"
}

if [[ "${1:-}" == "--patches" ]]; then
    patches_for "$2"
    exit 0
fi

out="${1:-$here/out}"
version="${2:-$(cat "$here/FRAMEPORT_VERSION")}"
mapfile -t patches < <(patches_for "$version")
(( ${#patches[@]} )) || { echo "No patches apply to this version (FramePort $version): nothing to build." >&2; exit 1; }
work="$(mktemp -d)"
mkdir -p "$out"

curl -fsSL "https://codeload.github.com/spoopyghosty0/frameport/tar.gz/refs/tags/v${version}" -o "$work/fp.tgz"
tar xzf "$work/fp.tgz" -C "$work"
src="$work/frameport-${version}"
# The NDK, OpenXR headers and shader tools FramePort's build downloads (about 1 GB): kept between CI runs.
if [[ -n "${FRAMEBRIDGE_CACHE:-}" ]]; then
    mkdir -p "$FRAMEBRIDGE_CACHE"
    ln -s "$FRAMEBRIDGE_CACHE" "$src/native/.cache"
fi

# The release's own adapters, as its SHA256SUMS lists them: what FrameLoad may swap on the headset.
: > "$out/ORIGINAL_SHA256SUMS"
for abi in arm64-v8a armeabi-v7a; do
    have="$(sha256sum "$src/artifacts/$abi/libopenxr_loader_generic.so" | cut -d' ' -f1)"
    listed="$(awk -v f="./$abi/libopenxr_loader_generic.so" '$2 == f {print $1}' "$src/artifacts/SHA256SUMS")"
    [[ "$have" == "$listed" ]] || { echo "FramePort v${version}: $abi adapter $have is not the listed $listed" >&2; exit 1; }
    echo "$have  libopenxr_loader_generic-$abi.so" >> "$out/ORIGINAL_SHA256SUMS"
done

for p in "${patches[@]}"; do
    echo "== applying $p"
    patch -d "$src" -p1 --forward --no-backup-if-mismatch < "$here/$p"
done

build() { (cd "$src" && python3 native/build.py --only adapter); }
# build.py unpacks the NDK with Python's zipfile, which drops the executable bits of its shader tools (glslc):
# a first run fails there, the second runs with them executable.
build || { chmod -R +x "$src"/native/.cache/ndk-*/shader-tools "$src"/native/.cache/ndk-*/toolchains/llvm/prebuilt/*/bin
           build; }

cp "$src/artifacts/arm64-v8a/libopenxr_loader_generic.so" "$out/libopenxr_loader_generic-arm64-v8a.so"
cp "$src/artifacts/armeabi-v7a/libopenxr_loader_generic.so" "$out/libopenxr_loader_generic-armeabi-v7a.so"
cp "$src/LICENSE" "$src/THIRD_PARTY_NOTICES.md" "$out/"
(cd "$out" && sha256sum libopenxr_loader_generic-*.so > SHA256SUMS && cat SHA256SUMS ORIGINAL_SHA256SUMS)
