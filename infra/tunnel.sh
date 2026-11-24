#!/usr/bin/env bash
# kubectl access to the cell's private EKS endpoint: SSM port forward through the cell's node, no open port.
# Usage: infra/tunnel.sh INSTALLATION   (or INSTALLATION in the environment; keeps running; kubectl works in another terminal while it is open)
set -euo pipefail

installation=${1:-${INSTALLATION:-}}
if [[ -z $installation ]]; then
	echo 'usage: infra/tunnel.sh INSTALLATION (or INSTALLATION=<installation> in the environment); there is no default Cell' >&2
	exit 2
fi
manifest="$(dirname "$0")/installationen/$installation.yaml"
region=$(sed -n 's/^  region: *//p' "$manifest")
# Each Cell has its own local port (spec.zugang.tunnelPort), so tunnels to several Cells run side by side.
port=$(sed -n 's/^    tunnelPort: *\([0-9]*\)$/\1/p' "$manifest")
if [[ ! $port =~ ^[1-9][0-9]{3,4}$ ]] || ((port < 1024 || port > 65535)); then
	echo "manifest $manifest must name spec.zugang.tunnelPort between 1024 and 65535" >&2
	exit 2
fi

read -r arn endpoint < <(aws eks describe-cluster --name "$installation" --region "$region" \
	--query 'cluster.[arn,endpoint]' --output text)
host=${endpoint#https://}
running_nodes() {
	aws ec2 describe-instances --region "$region" \
		--filters "Name=tag:eks:cluster-name,Values=$installation" \
		Name=tag:eks:nodegroup-name,Values=system-ondemand Name=instance-state-name,Values=running \
		--query 'reverse(sort_by(Reservations[].Instances[], &LaunchTime))[].InstanceId' --output text
}

nodes=$(running_nodes)
if [[ $nodes != i-* ]]; then
	echo "no running system node in cell $installation" >&2
	exit 1
fi
# The certificate names the EKS host, so kubectl talks to localhost but verifies that name.
aws eks update-kubeconfig --name "$installation" --region "$region" --alias "$installation" >/dev/null
kubectl config set-cluster "$arn" --server "https://127.0.0.1:$port" --tls-server-name "$host" >/dev/null

session_error=$(mktemp)
trap 'rm -f "$session_error"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
tried=()
while true; do
	read -r -a candidates <<<"${nodes//$'\n'/ }"
	node=
	for candidate in "${candidates[@]+"${candidates[@]}"}"; do
		if [[ $candidate == i-* && " ${tried[*]-} " != *" $candidate "* ]]; then
			node=$candidate
			break
		fi
	done
	if [[ -z $node ]]; then
		echo "no replacement system node available in cell $installation" >&2
		exit 1
	fi
	tried+=("$node")
	echo "kubectl context $installation -> $host via $node (localhost:$port)" >&2
	status=0
	aws ssm start-session --region "$region" --target "$node" \
		--document-name AWS-StartPortForwardingSessionToRemoteHost \
		--parameters "host=$host,portNumber=443,localPortNumber=$port" 2>"$session_error" || status=$?
	cat "$session_error" >&2
	if ((status == 130 || status == 143)); then exit "$status"; fi
	nodes=$(running_nodes)
	read -r -a candidates <<<"${nodes//$'\n'/ }"
	if [[ " ${candidates[*]-} " == *" $node "* ]] && ! grep -Fq '(TargetNotConnected)' "$session_error"; then
		exit "$status"
	fi
	if ((status == 0)); then tried=("$node"); fi
done
