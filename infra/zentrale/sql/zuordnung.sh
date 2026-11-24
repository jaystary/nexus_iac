#!/usr/bin/env bash
# Names of a further Factory in a copy of the SQL (spec 51 "Weitere Factory", E23.316): the files under sql/systeme and the
# Event Log's stay as the workshop and pilot have them; a further Factory's Jobs copy them and map each NAME to NEW here,
# only as a whole word (a letter, digit or _ before or after ends the match: systeme_api_x, factory_pilot_context stay).
# Fails closed, before the first statement: a pair that is no plain lower-case name, a file that already holds NEW, a NAME
# left over afterwards, or any byte beyond the replacements (the size of every file is checked against the count).
# It lives outside sql/systeme, so pilot's Jobs keep their files, names and hashes.
# usage: zuordnung.sh DIR NAME=NEW...
set -euo pipefail
if [[ $# -lt 2 || ! -d $1 ]]; then
  echo 'usage: zuordnung.sh DIR NAME=NEW...' >&2
  exit 2
fi
dir=$1
shift
for paar in "$@"; do
  if ! [[ $paar =~ ^[a-z][a-z0-9_]*=[a-z][a-z0-9_]*$ ]] || [[ ${paar%%=*} == "${paar#*=}" ]]; then
    echo "zuordnung: $paar is no pair of two different plain names" >&2
    exit 2
  fi
done
# perl-base is part of every Debian image, the postgres image included; its \b would also stop at a hyphen, these do not.
zaehle() { NAME=$1 perl -ne 'BEGIN { $n = 0 } $n += () = /(?<![A-Za-z0-9_])\Q$ENV{NAME}\E(?![A-Za-z0-9_])/g; END { print $n }' "$2"; }
gesamt=0
while IFS= read -r -d '' datei; do
  soll=$(wc -c <"$datei")
  for paar in "$@"; do
    if [[ $(zaehle "${paar#*=}" "$datei") != 0 ]]; then
      echo "zuordnung: $datei already names ${paar#*=}" >&2
      exit 1
    fi
  done
  for paar in "$@"; do
    name=${paar%%=*} neu=${paar#*=}
    n=$(zaehle "$name" "$datei")
    soll=$((soll + n * (${#neu} - ${#name})))
    gesamt=$((gesamt + n))
    NAME=$name NEU=$neu perl -pi -e 's/(?<![A-Za-z0-9_])\Q$ENV{NAME}\E(?![A-Za-z0-9_])/$ENV{NEU}/g' "$datei"
    if [[ $(zaehle "$name" "$datei") != 0 ]]; then
      echo "zuordnung: $datei still names $name" >&2
      exit 1
    fi
  done
  if [[ $(wc -c <"$datei") -ne $soll ]]; then
    echo "zuordnung: $datei changed beyond its replacements" >&2
    exit 1
  fi
done < <(find "$dir" -type f -print0)
echo "zuordnung ok: $gesamt names in $dir"
