#!/bin/sh
# Saat (Spec 51, AK-51-10): after every push a full bundle of all refs lands in the spool on the Forgejo volume;
# saat-upload (tools/stand/saat.py) moves it to the Saat bucket. Seeded by bootstrap.py; edit this file, not Forgejo.
# A full bundle per push keeps deletions and force pushes visible, so the newest bundle <= T alone restores T.
cat >/dev/null
spool=${SAAT_SPOOL:-/var/lib/gitea/saat}
mkdir -p "$spool" || exit 0
tmp="$spool/.$$.tmp"
if git bundle create --quiet "$tmp" --all 2>/dev/null; then
  mv "$tmp" "$spool/$(date -u +%Y%m%dT%H%M%SZ)-$$.bundle"
else
  rm -f "$tmp"
  echo "saat: no bundle written" >&2
fi
# A stopped uploader must not fill the Forgejo volume: only the newest 20 bundles stay.
set -- "$spool"/*.bundle
while [ $# -gt 20 ]; do
  rm -f "$1"
  shift
done
