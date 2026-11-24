#!/bin/sh
# Check contract of pilot/unternehmen. First state from the Forgejo bootstrap (Spec 48 section 2, E23.173); after that the
# Stream's own, changed only by a pull request (class 2). Always read from the base commit, run on a copy of the head tree.
# Stops at the first failing step. Nothing here may reach the network.
set -u
echo 0 >"$PRUEF_ZAHL"
bericht=$(mktemp) || exit
python3 -I -B -m pytest -q -p no:cacheprovider --junitxml="$bericht" .fabrik/tests
status=$?
# A skipped test did not run: an empty parameter set counts nothing.
python3 -I -B -c 'import sys, xml.etree.ElementTree as E
print(sum(int(s.get("tests", 0)) - int(s.get("skipped", 0)) for s in E.parse(sys.argv[1]).getroot().iter("testsuite")))' "$bericht" >"$PRUEF_ZAHL" || exit
exit "$status"
