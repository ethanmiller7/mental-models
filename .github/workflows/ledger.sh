#!/usr/bin/env bash
set -euo pipefail

mode="$1"
bundle="$2"
branch=refs/heads/data-ledger
repo="$(git rev-parse --show-toplevel)"
archive_tip="$bundle/.archive-tip"
publish_hash="$bundle/.published-sha256"

case "$mode" in
  restore)
    mkdir -p "$bundle/state"
    if git ls-remote --exit-code --heads origin "$branch" >/dev/null; then
      git fetch --no-tags --depth=1 origin "$branch"
      git archive FETCH_HEAD | tar -x -C "$bundle"
      git rev-parse FETCH_HEAD > "$archive_tip"
    else
      status=$?
      if [[ "$status" -ne 2 ]]; then
        exit "$status"
      fi
      : > "$archive_tip"
    fi
    ;;
  commit)
    previous="$(< "$archive_tip")"
    index_dir="$(mktemp -d)"
    trap 'rm -rf -- "$index_dir"' EXIT
    export GIT_INDEX_FILE="$index_dir/index"
    git read-tree --empty
    cd "$bundle"
    selected=()
    for path in state/ledger state/working .published-sha256; do
      if [[ -e "$path" ]]; then
        if [[ -L "$path" ]] || [[ -n "$(find "$path" -type l -print -quit)" ]]; then
          echo "::error::Ledger branches cannot contain symbolic links"
          exit 1
        fi
        selected+=("$path")
      fi
    done
    if (( ${#selected[@]} > 0 )); then
      git --git-dir="$repo/.git" --work-tree="$bundle" add --all --force -- "${selected[@]}"
    fi
    tree="$(git --git-dir="$repo/.git" write-tree)"
    cd "$repo"
    parent=()
    if [[ -n "$previous" ]]; then
      if [[ "$tree" == "$(git rev-parse "$previous^{tree}")" ]]; then
        exit 0
      fi
      changes="$(git diff-tree --no-commit-id --name-status --diff-filter=DMRTUXB -r "$previous" "$tree" -- state/ledger)"
      if [[ -n "$changes" ]]; then
        echo "::error::An existing ledger record was changed or removed"
        exit 1
      fi
      parent=(-p "$previous")
    fi
    commit="$(git -c user.name='github-actions[bot]' \
      -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
      commit-tree "$tree" "${parent[@]}" -m "$3")"
    git push origin "$commit:$branch"
    printf '%s\n' "$commit" > "$archive_tip"
    ;;
  mark-published)
    if [[ "$3" =~ ^[0-9a-f]{64}$ ]]; then
      printf '%s\n' "$3" > "$publish_hash"
    else
      echo "::error::Invalid release checksum"
      exit 1
    fi
    "$repo/.github/workflows/ledger.sh" commit "$bundle" 'Record successful Pages deployment'
    ;;
  *)
    printf 'Unknown ledger command %s\n' "$mode" >&2
    exit 2
    ;;
esac
