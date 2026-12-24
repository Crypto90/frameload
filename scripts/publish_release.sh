#!/usr/bin/env bash
# Publishes the files of dist/ (scripts/build_release.py) as the GitHub release of a tag, with gh.
#   publish_release.sh vX.Y.Z      (needs GH_TOKEN and, outside a checkout, GH_REPO)
# Run by .github/workflows/release.yml for every tag v*. The release may be there already, because publishing one on
# GitHub's web page is what made the tag: it then gets the files and the notes. Files that a release has are never
# replaced, whoever downloaded them would have others: the same ones are left alone, different ones are an error.
set -euo pipefail

tag="$1"
cd "$(dirname "$0")/../dist"
files=("frameload-$tag-standalone.tar.gz" frameload-installer.sh SHA256SUMS)  # SHA256SUMS last: installers read it first
fail() { echo "::error::$*" >&2; exit 1; }
for file in "${files[@]}" RELEASE_NOTES.md; do
    [[ -s "$file" ]] || fail "dist/$file is missing. Run scripts/build_release.py for this version first."
done

if ! published="$(gh release view "$tag" --json assets,isDraft --jq '.isDraft, .assets[].name' 2>/dev/null)"; then
    gh release create "$tag" "${files[@]}" --verify-tag --title "FrameLoad $tag" --notes-file RELEASE_NOTES.md
    echo "FrameLoad $tag is published."
    exit 0
fi

missing=()
before="$(mktemp -d)"
trap 'rm -rf "$before"' EXIT
for file in "${files[@]}"; do
    if ! grep -qxF "$file" <<< "$published"; then
        missing+=("$file")
        continue
    fi
    gh release download "$tag" --pattern "$file" --dir "$before"
    cmp -s "$file" "$before/$file" || \
        fail "$tag is published already, with another $file. Nothing was changed. Publish changes as a new version."
done
if (( ${#missing[@]} == 0 )) && [[ "${published%%$'\n'*}" != "true" ]]; then
    echo "FrameLoad $tag is published already, with these files. Nothing to do."
    exit 0
fi

gh release edit "$tag" --title "FrameLoad $tag" --notes-file RELEASE_NOTES.md
for file in "${missing[@]}"; do
    gh release upload "$tag" "$file"
done
gh release edit "$tag" --draft=false
echo "FrameLoad $tag has its files: ${missing[*]}"
