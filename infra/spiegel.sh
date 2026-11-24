#!/usr/bin/env bash
# Copies every image from infra/spiegel/images.txt into the cell's ECR mirror, digest-preserving and idempotent.
# Usage: infra/spiegel.sh <registry> <region>   (make spiegel passes both from the cell manifest via tofu output)
set -euo pipefail

registry=$1
region=$2
list="$(dirname "$0")/spiegel/images.txt"

# The pending Kata exception is not a permission: fail before AWS login or any copy.
catalog=$(python3 "$(dirname "$0")/spiegel/age.py" "$list")

# ECR credentials must not survive this run or change the user's Docker login.
mirror_auth=$(mktemp -d)
trap 'rm -rf "$mirror_auth"' EXIT
export DOCKER_CONFIG="$mirror_auth"

aws ecr get-login-password --region "$region" | go tool crane auth login "$registry" -u AWS --password-stdin

printf '%s\n' "$catalog" | grep -v -e '^#' -e '^[[:space:]]*$' | while read -r src; do
	digest=${src##*@}
	dst="$registry/spiegel/${src%@*}"
	if [[ $(go tool crane digest "$dst" 2>/dev/null) == "$digest" ]]; then
		echo "present $dst"
		continue
	fi
	go tool crane copy "$src" "$dst"
	[[ $(go tool crane digest "$dst") == "$digest" ]] || { echo "digest mismatch for $dst" >&2; exit 1; }
	echo "copied  $dst"
done
