#!/usr/bin/env bash
# Push of one commit to main of the Factory repository in the Forgejo of a further Cell, for the waits of its rollout
# (tools/ausrollen/ausserhalb-iac.md: cell-verzeichnis-gepusht, forgejo-main, spire-server, cell-verzeichnis-2; spec 11, "Push in die
# Cell"), run by the coordinator on the laptop from the repository (tunnel of the Cell running).
# usage: infra/forgejo-bau/zell_push.sh <installation> <commit>
# Everything comes from <installation>: its Forgejo input eingabe/<installation>.json of the pushed commit, its kube context, its admin token and
# CA, and its own port-forward on a free local port, never a fixed one. The Cell of eingabe.json has no such file, so its main
# moves only with root_push.sh and the proof of the round. The first push makes main, every later one is a fast-forward;
# bootstrap.py <installation> of the pushed commit restores the protection of main.
set -euo pipefail
export GIT_NO_REPLACE_OBJECTS=1 # the pushed identity must not depend on replace refs
die() { echo "zell-push refused: $*" >&2; exit 1; }
(($# == 2)) || die 'usage: zell_push.sh <installation> <commit>'
cell=$1
[[ $cell =~ ^[a-z][a-z0-9-]{1,38}$ ]] || die "no Cell name: $cell"
new=$(git rev-parse --verify --quiet "$2^{commit}") || die "unknown commit $2"
tmp=$(mktemp -d)
forward=
opened=
restore() { python3 "$boot/bootstrap.py" "$cell" >/dev/null && echo "protection restored $(date -u +%FT%TZ)"; }
finish() {
  local rc=$?
  if [[ -n $opened ]] && ! restore; then
    echo "PROTECTION OF main NOT RESTORED: run python3 infra/forgejo-bau/bootstrap.py $cell of the pushed commit by hand" >&2
    rc=1
  fi
  [[ -z $forward ]] || kill "$forward" 2>/dev/null || true
  rm -rf "$tmp"
  exit "$rc"
}
trap finish EXIT

mkdir "$tmp/gepusht"
# bootstrap.py loads the Cell check beside it (infra/installationen), as in root_push.sh.
git archive "$new" infra/forgejo-bau infra/installationen | tar -xf - -C "$tmp/gepusht"
boot=$tmp/gepusht/infra/forgejo-bau
eingabe=$boot/eingabe/$cell.json
# By name, not only by a missing file: a commit that carried eingabe/<that Cell>.json must not move its main (review of E23.350, C1).
[[ ! -f $boot/eingabe.json ]] || [[ $(jq -er .installation "$boot/eingabe.json") != "$cell" ]] || die "$cell is the Cell of infra/forgejo-bau/eingabe.json; its main moves only with root_push.sh"
[[ -f $eingabe ]] || die "$new has no infra/forgejo-bau/eingabe/$cell.json; the Cell of eingabe.json moves only with root_push.sh"
[[ $(jq -er .installation "$eingabe") == "$cell" ]] || die "infra/forgejo-bau/eingabe/$cell.json of $new names another Cell"
org=$(jq -er .organisation "$eingabe")
name=$(jq -er .repository "$eingabe")

kubectl --context "$cell" -n zentrale port-forward service/forgejo :8444 >"$tmp/forward.log" 2>&1 &
forward=$!
port=
for _ in $(seq 1 30); do
  port=$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9][0-9]*\) -> 8444$/\1/p' "$tmp/forward.log" | head -n 1)
  if [[ -n $port ]] || ! kill -0 "$forward" 2>/dev/null; then break; fi
  sleep 1
done
[[ -n $port ]] || die "kubectl port-forward to the Forgejo of $cell did not start: $(cat "$tmp/forward.log")"

host=forgejo.zentrale.svc.cluster.local
api=https://$host:8444/api/v1
secret() { kubectl --context "$cell" -n zentrale get secret "$1" -o "jsonpath={.data.$2}" | base64 -d; }
secret forgejo-tls 'ca\.crt' >"$tmp/ca.crt"
# The admin token stays in this process: curl reads it from a pipe, git from its environment, never from argv or a file.
TOK=$(secret forgejo-bau-admin token)
curl_() {
  printf 'Authorization: token %s\n' "$TOK" |
    curl -sS --connect-to "$host:8444:127.0.0.1:$port" --cacert "$tmp/ca.crt" -H @- "$@"
}
status=$(curl_ -o "$tmp/main.json" -w '%{http_code}' "$api/repos/$org/$name/branches/main")
case $status in
  200) old=$(jq -er .commit.id "$tmp/main.json") ;;
  404) old= ;;
  *) die "Forgejo of $cell answered $status for main of $org/$name" ;;
esac
echo "forgejo main of $cell before: ${old:-none}  $(date -u +%FT%TZ)"
if [[ $old == "$new" ]]; then
  echo 'already there'
  exit 0
fi
[[ -z $old ]] || git merge-base --is-ancestor "$old" "$new" || die "not a fast-forward of main $old"
opened=1
curl_ --fail-with-body -X PATCH -H 'Content-Type: application/json' "$api/repos/$org/$name/branch_protections/main" \
  -d '{"enable_push":true,"enable_push_whitelist":true,"push_whitelist_usernames":["bau-admin"],"protected_file_patterns":""}' >/dev/null
echo "protection opened for bau-admin $(date -u +%FT%TZ)"
# git cannot change the port by resolve, so its URL names the forward's port; the TLS name stays the Service name.
GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: token $TOK" \
  GIT_CONFIG_KEY_1=http.sslCAInfo GIT_CONFIG_VALUE_1="$tmp/ca.crt" \
  GIT_CONFIG_KEY_2=http.curloptResolve GIT_CONFIG_VALUE_2="$host:$port:127.0.0.1" \
  git push --quiet "https://$host:$port/$org/$name.git" "$new:refs/heads/main"
echo "pushed ${old:-none}..$new to $cell $(date -u +%FT%TZ)"
unset TOK
restore
opened=
