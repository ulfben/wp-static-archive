#!/usr/bin/env bash
set -euo pipefail

# The temporary WordPress route and restored archive must both pass nginx -t.
# Reject only the final static configuration while the new archive is in place.
nginx -t -q
if grep -q '^    root /srv/archive;' "$SNIPPET" &&
   grep -qF 'Rebuilt page content.' "$OUT/about/index.html"; then
  echo 'Injected nginx test failure after the swap.' >&2
  exit 1
fi
