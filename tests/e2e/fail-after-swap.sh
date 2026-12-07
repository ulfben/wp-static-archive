#!/usr/bin/env bash
set -euo pipefail

# The temporary WordPress route and the live archive must both pass nginx -t.
# Reject only the configuration that would serve the new build: the block for
# /2015/ naming a folder with the rebuilt page in it.
nginx -t -q
root=$(awk '$0 == "# BEGIN static-archive /2015/" {on=1} on && $1 == "root" {sub(/;.*/, "", $2); print $2; exit}' "$SNIPPET")
if [[ -n $root ]] && grep -qF 'Rebuilt page content.' "$root/2015/about/index.html" 2> /dev/null; then
  echo 'Injected nginx test failure with the new build in the block.' >&2
  exit 1
fi
