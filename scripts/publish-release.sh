#!/usr/bin/env bash
# Runs on the release runner with the tag checked out.
set -euo pipefail
tag=${GITHUB_REF_NAME:?}
repo=${GITHUB_REPOSITORY:?}
version=${tag#v}
previous=()
parent=()
if git ls-remote --exit-code --heads origin refs/heads/updates >/dev/null; then
  git fetch --no-tags origin refs/heads/updates
  prior=$(git rev-parse FETCH_HEAD)
  parent=(-p "$prior")
  git show "$prior:source.json" > "$RUNNER_TEMP/prior-source.json"
  previous=(--previous "$RUNNER_TEMP/prior-source.json")
else
  status=$?
  [[ $status == 2 ]] || exit "$status"
fi

mkdir -p dist
if [[ $(gh release view "$tag" --json isDraft --jq .isDraft 2>/dev/null || true) == false ]]; then
  # Recover a feed update after a published release. Keep the exact bytes already shipped.
  [[ $(gh release view --json tagName --jq .tagName) == "$tag" ]]
  gh release download "$tag" --dir dist --pattern 'FoodNote-unsigned.ipa' --pattern 'source.json' --pattern 'SHA256SUMS'
else
  python3 scripts/release_assets.py "build/FoodNote-$version-unsigned.ipa" "$repo" "$tag" \
    "$(git show -s --format=%cI HEAD)" dist "${previous[@]}"
  if ! gh release view "$tag" >/dev/null 2>&1; then
    gh release create "$tag" --verify-tag --draft --title "FoodNote Coach $version" --notes-file "docs/releases/$tag.md"
  fi
  gh release upload "$tag" dist/FoodNote-unsigned.ipa dist/source.json dist/SHA256SUMS --clobber
  (cd dist && sha256sum -c SHA256SUMS)
  gh release edit "$tag" --draft=false --latest
fi
(cd dist && sha256sum -c SHA256SUMS)
if [[ -f "$RUNNER_TEMP/prior-source.json" ]] && cmp -s "$RUNNER_TEMP/prior-source.json" dist/source.json; then
  exit 0
fi

# The updates branch contains a single JSON file. A concurrent update fails the fast-forward push.
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
blob=$(git hash-object -w dist/source.json)
tree=$(printf '100644 blob %s\tsource.json\n' "$blob" | git mktree)
commit=$(git commit-tree "$tree" "${parent[@]}" -m "Publish $tag update catalog")
git push origin "$commit:refs/heads/updates"
