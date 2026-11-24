#!/bin/sh
# Spec 48 section 2 (E14.99): bau-status writes commit statuses and comments in fabrik/sfa and pushes no ref. The status
# API needs code write and only main is protected, so this hook refuses every ref update of that account, also through
# the branch and contents API. Seeded by bootstrap.py; edit this file, not Forgejo.
cat >/dev/null
if [ "${GITEA_PUSHER_NAME:-}" = bau-status ]; then
  echo "bau-status pushes no ref of this repository (Spec 48 section 2)" >&2
  exit 1
fi
