"""Stand-in for FramePort's command line in tests: same commands and output lines, no real porting.

Split APKs are handled as FramePort 1.4.0 does (src/frameport/sources/bundles.py and pipeline.py): scan merges a folder
of them into bundles/<package>/<key>/<package>.apk and keeps to that copy while it is there; build signs a 2D app's
merged APK into output/<name>/ and not into --outdir."""
import hashlib
import json
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]

HOME = os.environ.get("FRAMEPORT_HOME", "")
STATE = os.path.join(HOME, "fake-state.json")


def state():
    try:
        with open(STATE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"tools": False, "games": {}}


def save(data):
    os.makedirs(HOME, exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def merge(folder, names):
    from axml_builder import build_axml, manifest
    from frameload.installer.axml import read_manifest

    parts = []
    for name in names:
        with zipfile.ZipFile(os.path.join(folder, name)) as apk:
            parts.append((read_manifest(apk.read("AndroidManifest.xml")), {n: apk.read(n) for n in apk.namelist()}))
    base = next(info for info, _ in parts if not info.split)
    key = hashlib.sha256(repr([(n, os.stat(os.path.join(folder, n)).st_mtime_ns) for n in names]).encode()).hexdigest()[:16]
    result = os.path.join(HOME, "bundles", base.package, key, f"{base.package}.apk")
    os.makedirs(os.path.dirname(result), exist_ok=True)
    entries = {}
    for info, files in sorted(parts, key=lambda part: part[0].split):
        entries.update({n: data for n, data in files.items() if not info.split or n.startswith(("lib/", "assets/"))})
    entries["AndroidManifest.xml"] = build_axml(manifest(
        base.package, version_code=int(base.version_code), categories=sorted(base.categories)))
    with zipfile.ZipFile(result, "w") as apk:
        for name, data in entries.items():
            apk.writestr(name, data)
    return base.package, result


def main(argv):
    data = state()
    if argv == ["--version"]:
        print("FramePort 9.9.9")
        return 0
    if argv == ["tools", "status"]:
        word = "installed" if data["tools"] else "missing"
        for name in ("java", "overport", "apksigner"):
            print(f"{name:10} {word:9} 1.0  /tools/{name}")
        print(f"{'revive':10} {'missing':9} -  ")
        return 0
    if argv == ["tools", "install"]:
        data["tools"] = True
        save(data)
        print("java       21  /tools/java")
        return 0
    if argv[:1] == ["scan"]:
        folder = argv[1]
        names = sorted(name for name in os.listdir(folder) if name.endswith(".apk"))
        if len(names) > 1:
            package, merged = merge(folder, names)
            old = data["games"].get(package)
            if old and old != merged and os.path.isfile(old):
                print(f"{package:40} {'Test Game':34} another copy here: the library keeps its own: {merged}")
            else:
                data["games"][package] = merged
                print(f"{package:40} {'Test Game':34} {'suggested':11} heuristics")
            save(data)
            return 0
        for name in names:
            if name.endswith(".apk"):
                package = name[:-4]
                data["games"][package] = os.path.join(folder, name)
                print(f"{package:40} {'Test Game':34} {'suggested':11} heuristics")
        save(data)
        return 0
    if argv[:1] == ["build"]:
        package, outdir = argv[1], argv[argv.index("--outdir") + 1]
        source = data["games"].get(package)
        if not source or os.environ.get("FAKE_FRAMEPORT_FAIL"):
            print(f"{package}: FAILED overport: could not patch", file=sys.stderr)
            return 1
        result = os.path.join(outdir, f"{package}-frame.apk")
        with zipfile.ZipFile(source) as src:
            as_is = os.path.join(HOME, "bundles") in source and "lib/arm64-v8a/libOVRPlugin.so" not in src.namelist()
        if as_is:
            result = os.path.join(HOME, "output", package, f"{package}.apk")
            os.makedirs(os.path.dirname(result), exist_ok=True)
            with open(source, "rb") as src, open(result, "wb") as dst:
                dst.write(src.read())
            print(f"{package}: OK -> {result}")
            return 0
        with zipfile.ZipFile(source) as src, zipfile.ZipFile(result, "w") as dst:
            for item in src.infolist():
                if item.filename != "lib/arm64-v8a/libOVRPlugin.so":
                    dst.writestr(item, src.read(item.filename))
            if not os.environ.get("FAKE_FRAMEPORT_NO_ADAPTER"):
                dst.writestr("lib/arm64-v8a/libframe_settings.so", b"settings")
                dst.writestr("lib/arm64-v8a/libopenxr_loader_original.so", b"loader")
            dst.writestr("lib/arm64-v8a/libopenxr_loader.so", b"adapter")
        print("  step: overport")
        print(f"{package}: OK -> {result}")
        return 0
    print("unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
