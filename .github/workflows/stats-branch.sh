#!/usr/bin/env bash
set -euo pipefail

mode="$1"
bundle="$2"
repo="$(git rev-parse --show-toplevel)"
branch=refs/heads/stats-data
working="$bundle/state/working"
version="$working/stats-version"

case "$mode" in
  restore)
    mkdir -p "$working"
    if advertised="$(git ls-remote --exit-code --heads origin "$branch")"; then
      tip="${advertised%%$'\t'*}"
      if [[ -s "$version" && -d "$working/stats" && "$tip" == "$(< "$version")" ]]; then
        exit 0
      fi
      git fetch --no-tags --depth=1 origin "$branch"
      import_dir="$(mktemp -d)"
      trap 'rm -rf -- "$import_dir"' EXIT
      git archive FETCH_HEAD stats | tar -x -C "$import_dir"
      mkdir -p "$working/stats"
      for sport in nfl nba cfb cbb wcbb; do
        source="$import_dir/stats/$sport.json"
        if [[ -f "$source" && ! -L "$source" ]]; then
          cp -- "$source" "$working/stats/$sport.json"
        fi
      done
      git rev-parse FETCH_HEAD > "$version"
    else
      status="$?"
      if [[ "$status" -ne 2 ]]; then
        exit "$status"
      fi
      : > "$version"
    fi
    ;;
  commit)
    parent="$(< "$version")"
    index_dir="$(mktemp -d)"
    trap 'rm -rf -- "$index_dir"' EXIT
    export GIT_INDEX_FILE="$index_dir/index"
    git read-tree --empty
    cd "$working"
    assets=()
    for sport in nfl nba cfb cbb wcbb; do
      path="stats/$sport.json"
      if [[ -f "$path" && ! -L "$path" ]]; then
        assets+=("$path")
      fi
    done
    if (( ${#assets[@]} == 0 )); then
      exit 1
    fi
    git --git-dir="$repo/.git" --work-tree="$working" add --force -- "${assets[@]}"
    tree="$(git --git-dir="$repo/.git" write-tree)"
    cd "$repo"
    parents=()
    if [[ -n "$parent" ]]; then
      if [[ "$tree" == "$(git rev-parse "$parent^{tree}")" ]]; then
        exit 0
      fi
      parents=(-p "$parent")
    fi
    commit="$(git -c user.name='github-actions[bot]' \
      -c user.email=41898282+github-actions[bot]@users.noreply.github.com \
      commit-tree "$tree" "${parents[@]}" -m 'Refresh season statistics')"
    git push origin "$commit:$branch"
    ;;
  *)
    exit 2
    ;;
esac
