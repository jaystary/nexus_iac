#!/usr/bin/env bash
# The template of a reset out of a further Factory's copy of job.sh (spec 59 sections 6.1 and 12.5, E23.316): the template and
# its reset (E23.322) are declared for pilot only, so a further Factory's owner has no CREATEDB and its logins reach no database
# but their own. Cut are the function vorlage_bauen, the probe's cases of a reset, the template on ZIEL and the CREATEDB of the
# probe's stand-in owner, which then holds the rights of the role on the server; ruecksetzen.sh leaves the copy.
# Fails closed, before the Job's first statement: each of the four steps exactly once, the cut lines exactly the reviewed ones
# (GESCHNITTEN; a change of those steps in job.sh needs a new review of the cut), and no step of a template left; otherwise
# job.sh stays as it was. Only bash, grep, sha256sum and cut, which job.sh itself runs in the same image.
# It lives outside sql/systeme, so pilot's Job keeps its files, name and hash.
# usage: ohne-vorlage.sh DIR   (DIR: the copy of sql/systeme, before zuordnung.sh)
set -euo pipefail
if [[ $# != 1 || ! -f $1/job.sh || ! -f $1/ruecksetzen.sh ]]; then
  echo 'usage: ohne-vorlage.sh DIR   (the copy of sql/systeme with job.sh and ruecksetzen.sh)' >&2
  exit 2
fi
# SHA-256 of every line the four steps cut, in their order, from pilot's job.sh: the Job cuts before zuordnung.sh maps.
# E23.342: the only change since the review is the reset's fourth argument "$db" in the probe's zuruecksetzen line.
GESCHNITTEN=7def1743362803a540ed609e02363eb85209ff3ec8a20388cdac1a35ba0e593d
datei=$1/job.sh
weg() { rm -f -- "$datei.neu"; echo "ohne-vorlage: $1" >&2; exit 1; }
neu='' geschnitten='' schritt='' a=0 b=0 c=0 d=0
while IFS= read -r zeile || [[ -n $zeile ]]; do
  case $schritt in
    a) geschnitten+=$zeile$'\n'; if [[ $zeile == '}' ]]; then schritt=a2; fi; continue ;;
    # The empty line after the function goes with it.
    a2) schritt=''; if [[ -z $zeile ]]; then continue; fi ;;
    b) geschnitten+=$zeile$'\n'; if [[ $zeile == "  weigert 'on a foreign grant' 'differs'" ]]; then schritt=''; fi; continue ;;
    c) schritt=''; if [[ $zeile == 'echo "systeme vorlage ok: ${db}_vorlage"' ]]; then geschnitten+=$zeile$'\n'; continue; fi
       weg 'the template on ZIEL is not followed by its readback line' ;;
  esac
  case $zeile in
    '# vorlage_bauen VERBINDUNG '*) a=$((a + 1)) schritt=a geschnitten+=$zeile$'\n'; continue ;;
    '  # E23.322: '*) b=$((b + 1)) schritt=b geschnitten+=$zeile$'\n'; continue ;;
    'vorlage_bauen "$ziel"') c=$((c + 1)) schritt=c geschnitten+=$zeile$'\n'; continue ;;
    '  createuser --no-login --createdb '*) d=$((d + 1)) geschnitten+=$zeile$'\n'; zeile="  createuser --no-login ${zeile#  createuser --no-login --createdb }" ;;
  esac
  neu+=$zeile$'\n'
done <"$datei"
if [[ -n $schritt && $schritt != a2 ]]; then weg "job.sh ends inside the step $schritt"; fi
if [[ "$a $b $c $d" != '1 1 1 1' ]]; then weg "job.sh holds the four steps of a template $a, $b, $c and $d times, not each once"; fi
summe=$(printf '%s' "$geschnitten" | sha256sum | cut -c1-64)
if [[ $summe != "$GESCHNITTEN" ]]; then weg "the cut lines differ from the reviewed ones ($summe): review the cut against job.sh"; fi
printf '%s' "$neu" >"$datei.neu"
if grep -n -e 'CREATE DATABASE' -e _vorlage -e dbname=postgres -e '-d postgres' -e --createdb -e 'ruecksetzen.sh"' \
  -e vorlage_bauen -e zuruecksetzen -e weigert "$datei.neu" >&2; then
  weg 'job.sh still names a template, a reset, the database postgres or CREATEDB'
fi
bash -n "$datei.neu" || weg 'the cut job.sh is no script'
mv -- "$datei.neu" "$datei"
rm -- "$1/ruecksetzen.sh"
echo 'ohne-vorlage ok: job.sh without a template of a reset, no ruecksetzen.sh'
