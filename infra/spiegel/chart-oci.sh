#!/usr/bin/env bash
# Packs a chart without OCI upstream (vcluster, spire) as an OCI chart and copies it into the mirror.
# With host or observability it packs this checkout's chart of that name and copies it to paket/<chart name>.
# usage: infra/spiegel/chart-oci.sh <registry> vcluster|spire|host|observability   (Root, from the repository root; needs helm 4, crane, aws, curl, python3)
# <registry> is the output registry of infra/cell: the ECR host with the installation's path.
# With --archive=<dir> in place of <registry> it only writes the checked archive into <dir> and touches no registry
# (tools/ausrollen/children.py renders the chart from it).
# The catalog pins the manifest digest. helm derives the manifest from the archive and its mtime, so the archive is
# checked by SHA-256, its mtime and TZ are fixed, the result is built in a throwaway local registry and must match
# the catalog digest before anything reaches ECR (tags there are immutable).
set -euo pipefail
# The pinned crane and helm of make toolchain, also when the script runs without make.
PATH="$(python3 "$(dirname "$0")/../../tools/toolchain/fetch.py" --dir)/bin:$PATH"
usage='usage: chart-oci.sh <registry>|--archive=<dir> vcluster|spire|host|observability'
archive=
region=
if [[ $# == 2 && $1 == --archive=?* ]]; then
  archive=${1#--archive=}
elif [[ $# != 2 || ! $1 =~ ^[0-9]{12}\.dkr\.ecr\.([a-z]{2}(-[a-z]+)+-[0-9]+)\.amazonaws\.com(/[a-z0-9]+([._-][a-z0-9]+)*)*$ ]]; then
  echo "$usage" >&2
  exit 2
else
  region=${BASH_REMATCH[1]}
fi
registry=$1
here=$(cd "$(dirname "$0")" && pwd)
# mtime (UTC, touch -t) is the chart's publication instant from the upstream index, without the fraction.
case $2 in
  vcluster)
    source=charts.loft.sh/vcluster
    version=0.38.0
    url=https://charts.loft.sh/charts/vcluster-0.38.0.tgz
    sha256=01bb304b1aa201971a53c117d78ba709811e7388d2dca2b87a2d24f131045bc7
    mtime=2611171455.13 # two-digit year: 2026
    ;;
  spire)
    source=spiffe.github.io/helm-charts-hardened/spire
    version=0.31.0
    url=https://github.com/spiffe/helm-charts-hardened/releases/download/spire-0.31.0/spire-0.31.0.tgz
    sha256=2149508759dddc5e6a9248ee27b8b8d22371e42d7039a24f573c7ed262c3a889
    mtime=2611161359.49 # two-digit year: 2026
    ;;
  host | observability)
    # No catalog line: the pin of this chart is spec.host.<chart or observability> of the installation manifest, which
    # infra/cell-addons checks against the registry.
    dir="$here/../host/$([[ $2 == host ]] && echo chart || echo observability)"
    source=$(awk '$1 == "name:" { print $2 }' "$dir/Chart.yaml")
    version=$(awk '$1 == "version:" { print $2 }' "$dir/Chart.yaml")
    url=
    mtime=8001010000.00 # two-digit year: 1980
    ;;
  *)
    echo "$usage" >&2
    exit 2
    ;;
esac
name=${source##*/}

# The age and pin gate reads the whole catalog first, as make spiegel does.
catalog=$(python3 "$here/age.py" "$here/images.txt")
digest=
dst="$registry/paket/$source:$version"
if [[ -n $url ]]; then
  pin=$(printf '%s\n' "$catalog" | awk -v ref="$source:$version@" 'index($0, ref) == 1')
  [[ $pin =~ ^[^@[:space:]]+:[^:/@[:space:]]+@sha256:[0-9a-f]{64}$ ]] || { echo "chart-oci: the catalog needs exactly one $source:$version line" >&2; exit 2; }
  digest=${pin##*@}
  dst="$registry/spiegel/$source:$version"
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/chart-oci.XXXXXX")
server=
cleanup() {
  [[ -z $server ]] || kill "$server" 2>/dev/null || true
  if [[ -n $work && $work == */chart-oci.* ]]; then rm -rf -- "$work"; fi
}
trap cleanup EXIT
export DOCKER_CONFIG="$work/docker" # the registry login lives only in this directory
mkdir -p "$work/docker" "$work/pack"

if [[ -n $url ]]; then
  curl --fail --silent --show-error --location --output "$work/pack/$name-$version.tgz" "$url"
  actual=$(shasum -a 256 "$work/pack/$name-$version.tgz")
  [[ ${actual%% *} == "$sha256" ]] || { echo 'chart-oci: archive SHA-256 differs; stopping' >&2; exit 1; }
else
  # The same files give the same archive: helm 4 writes each file's mtime into it, so every mtime is fixed first. The
  # chart's .helmignore keeps its test inputs out.
  cp -R "$dir" "$work/$name"
  find "$work/$name" -exec env TZ=UTC touch -t "$mtime" {} +
  (cd "$work" && TZ=UTC helm package "$name" --destination pack >/dev/null)
fi
TZ=UTC touch -t "$mtime" "$work/pack/$name-$version.tgz"
if [[ -n $archive ]]; then
  mkdir -p "$archive"
  command cp -f "$work/pack/$name-$version.tgz" "$archive/"
  echo "$archive/$name-$version.tgz"
  exit 0
fi

port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
crane registry serve --address "127.0.0.1:$port" >"$work/registry.log" 2>&1 &
server=$!
up=
for _ in $(seq 1 50); do
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then up=1; break; fi
  sleep 0.2
done
[[ -n $up ]] || { echo "chart-oci: the local registry did not open port $port:" >&2; cat "$work/registry.log" >&2; exit 1; }
TZ=UTC helm push "$work/pack/$name-$version.tgz" "oci://127.0.0.1:$port/pack" --plain-http >/dev/null
local_ref="127.0.0.1:$port/pack/$name:$version"
built=$(crane digest "$local_ref")
[[ -n $digest ]] || digest=$built
[[ $built == "$digest" ]] || { echo "chart-oci: built digest differs from the catalog pin $digest; stopping" >&2; exit 1; }

aws ecr get-login-password --region "$region" | crane auth login "${registry%%/*}" -u AWS --password-stdin >/dev/null
err="$work/crane-digest.err"
if current=$(crane digest "$dst" 2>"$err"); then
  if [[ $current != "$digest" ]]; then
    echo "chart-oci: immutable target $dst already exists with digest $current (expected $digest)" >&2
    exit 1
  fi
else
  rc=$?
  errmsg=$(cat "$err")
  case "$errmsg" in
    *MANIFEST_UNKNOWN*) ;;
    *)
      echo "chart-oci: crane digest $dst failed (exit $rc): $errmsg" >&2
      exit 1
      ;;
  esac
  crane copy "$local_ref" "$dst"
fi
verified=$(crane digest "$dst")
[[ $verified == "$digest" ]] || { echo "chart-oci: digest mismatch for $dst (got $verified, expected $digest)" >&2; exit 1; }
echo "mirrored $dst@$digest"
