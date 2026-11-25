# Checked facts behind `SPEC.md`

Read on 2026-11-24 from primary sources: the projects' documentation and source at the pinned version, their release pages, and AWS's documentation and price data. Nothing here was run against AWS or a cluster. **L** is the layer `nexus-workspaces` at `origin/main` (`fbe9f11`). Each section gives the answer, the evidence, the version it holds for, and what it means for the specification. The last table lists what only a cluster can settle, with the command and the expected output.

## 1. Cilium chained to the AWS VPC CNI

**Answer.** The `kube-apiserver` entity is a layer 3 rule and nothing in Cilium's documentation limits it in chaining mode. The DNS rule is a layer 7 rule, and Cilium does not support or test layer 7 rules in chaining mode. Users report that they work on the VPC CNI as long as no pod has its own security group. So the entity rule is expected to pass A2; the DNS rule may pass, but on a path the project excludes from its own tests.

**What the layer renders** (L `charts/boundary/templates/networkpolicies.yaml`, `charts/installation/templates/controller-networkpolicy.yaml`). Three `CiliumNetworkPolicy` objects, not two:

| Object | Rule | Kind | In chaining mode |
|---|---|---|---|
| `allow-control-plane-cni-egress`, per Stream (lines 420 to 454) | `toEndpoints` the pods of `host.dns`, port 53 UDP and TCP, `rules.dns: [matchName: <identity host>, matchName: <identity host>.<namespace>.svc.cluster.local, matchName: <identity host>.svc.cluster.local, matchName: <identity host>.cluster.local]` (at L `818a588`) | layer 7 (DNS proxy) | not supported by Cilium; open |
| same object | `toEntities: [kube-apiserver]` | layer 3 | expected to work |
| `allow-snapshot-to-host-apiserver`, `access: admin` Streams (lines 458 to 475) | `toEntities: [kube-apiserver]` | layer 3 | expected to work |
| `workspace-controller-cni-egress` (lines 263 ff.) | `toEndpoints` the pods of `host.dns` with `rules.dns: [matchPattern: "**.svc.cluster.local", matchName: <each host that is not a Service name, and the same with .cluster.local>]` (at L `818a588`; before, `*.svc` and `*.svc.*`, which match one label per `*` only) | layer 7 (DNS proxy) | not supported by Cilium; open |
| same object | `toServices` (`k8sService`) for the Git API, the token endpoint and the metrics query when their host is a `*.svc` name; `toFQDNs: [matchName]` only when it is not | layer 3; `toFQDNs` needs the DNS proxy | `toServices` expected to work |
| same object | `toEntities: [kube-apiserver]` | layer 3 | expected to work |

No `toFQDNs` rule is rendered for the Stream boundary. With this repository's Service names for Forgejo and Mimir, none is rendered for the controller either. The identity service is reached through a plain `NetworkPolicy` by pod selector (rule 10a, lines 376 to 417); the DNS rule only limits which name a control plane may ask for.

**Evidence.**
- The chaining page for 1.20.5: "Some advanced Cilium features may be limited when chaining with other CNI plugins, such as: Layer 7 Policy (see GitHub issue 12454), IPsec Transparent Encryption (see GitHub issue 15596)" (<https://docs.cilium.io/en/stable/installation/cni-chaining-aws-cni/>, source `Documentation/installation/cni-chaining-limitations.rst` at `v1.20.5`).
- Cilium's own test of this mode on EKS runs the connectivity suite with `tests: '!fqdn,!l7' # L7 policies are not supported in chaining mode.` (<https://github.com/cilium/cilium/blob/v1.20.5/.github/workflows/conformance-aws-cni.yaml>, line 457). The EKS test in ENI mode has no such exclusion (`conformance-eks.yaml` at the same tag).
- Issue 12454 is about Calico: Calico rewrites the packet mark that sends traffic to the proxy. It was closed as not planned on 2024-05-14 without a fix. In it, users on the VPC CNI write "We are chaining Cilium 1.14 to the AWS VPC CNI and L7 policies work fine" and "L7 policies work until a security group is attached" (<https://github.com/cilium/cilium/issues/12454>). These are user reports, not a statement of the project.
- The chart handles the DNS proxy in chaining mode on purpose: it turns transparent mode on only "in non-chaining modes" (`install/kubernetes/cilium/templates/cilium-configmap.yaml` at `v1.20.5`, lines 1426 to 1432). `l7Proxy` defaults to `true` (`values.yaml`).
- The entity: "The kube-apiserver entity represents the kube-apiserver in a Kubernetes cluster. This entity represents both deployments of the kube-apiserver: within the cluster and outside of the cluster." Restricting egress with it "is expected to work" on AKS and GKE; EKS is not named (<https://docs.cilium.io/en/stable/security/policy/layer3/>).
- Service addresses: "By default, Helm sets `kubeProxyReplacement=false`, which only enables per-packet in-cluster load-balancing of ClusterIP services" (<https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/>). Cilium translates a ClusterIP to the pod address before it applies policy, so rules by pod selector and by entity match traffic sent to a Service.
- Pods that ran before Cilium: "The new CNI chaining configuration *will not* apply to any pod that is already running in the cluster. [...] Policy enforcement will also not be applied. For these reasons, you must restart these pods" (chaining page).
- Refused names: a query the DNS rule does not allow gets "a *DNS REFUSED* response", and some resolvers then stop walking the search list; "This can be mitigated with the `--tofqdns-dns-reject-response-code` option [...] `nameError` can be selected" (<https://docs.cilium.io/en/stable/security/policy/layer7/>).
- Agent restarts: "DNS requests targeted by policies depend on the availability of the Cilium agent pod" (layer 3 page, DNS section).

**Version.** Cilium 1.20.5 (2026-11-17), which lists Kubernetes 1.33 to 1.36 (<https://docs.cilium.io/en/stable/network/kubernetes/compatibility/>).

**Consequence.**
- Decision 2 stands as written: chaining first, proven in A2. The specification now says that the DNS rule is unsupported in this mode, so a green A2 proves that it works, not that the project stands behind it.
- A2 tests what the layer renders: the DNS rule alone, with no `toFQDNs` (4.2, 6.9, A2 corrected).
- CoreDNS and the other add-on pods start before Cilium. They must be restarted after the Cilium release, or the DNS rule's `toEndpoints` selects nothing (4.2, A2).
- A lookup of the identity host first walks the search list. The layer allows the cluster's three expansions exactly (L `818a588`), but not the fourth search domain an EKS pod carries, so a denied name is answered `NXDOMAIN`: `dnsProxy.dnsRejectResponseCode: nameError` is set in `infra/cell-addons/cilium.tf`. Evidence:
  - Chart 1.20.5: `dnsProxy.dnsRejectResponseCode: refused`, "available options are '[nameError refused]'" (`values.yaml` line 4324 f.), rendered as `tofqdns-dns-reject-response-code` (`templates/cilium-configmap.yaml` lines 1436 to 1438).
  - Agent 1.20.5: the flag `tofqdns-dns-reject-response-code`; `nameError` "is useful when stub resolvers, like the one in Alpine Linux's libc (musl), treat a REFUSED as a resolution error. This happens when trying a DNS search list, as in kubernetes, and breaks even whitelisted DNS names" (`pkg/option/config.go` lines 642 to 653); the proxy answers `RcodeNameError` for it, `RcodeRefused` otherwise (`pkg/fqdn/dnsproxy/proxy.go` lines 603 to 610).
  - musl 1.2.6 (Alpine 3.24, `main/musl/APKBUILD`): `name_from_dns` returns 0 for rcode 3 (NXDOMAIN), so `name_from_dns_search` tries the next search domain, but `EAI_FAIL` for any other non-zero rcode such as 5 (REFUSED), and the search loop returns on any non-zero result (`src/network/lookup_name.c` lines 174 to 178 and 218 to 228, <https://git.musl-libc.org/cgit/musl/tree/src/network/lookup_name.c?h=v1.2.6>). The search ends with `EAI_FAIL`, not `EAI_AGAIN` (that is rcode 2, SERVFAIL), as the layer's report had it; the effect is the same.
  - The fourth search domain: for `ClusterFirst` the kubelet appends the node's search domains after `<namespace>.svc.<domain>`, `svc.<domain>` and `<domain>` (`pkg/kubelet/network/dns/dns.go` lines 165 to 174 at `v1.36.0`); an EC2 node in a VPC with the default DHCP options has `<region>.compute.internal` (`infra/cell` sets no DHCP options). The probe prints `/etc/resolv.conf` first, because this is not run.
- While a node's Cilium agent restarts, lookups under a DNS rule on that node fail (6.9).

**If chaining cannot carry the DNS rule: Cilium in ENI mode in place of the VPC CNI.**
- Cilium: ENI mode is Cilium's default on EKS and the mode its EKS tests cover with layer 7 and FQDN tests. Node groups "must be tainted with `node.cilium.io/agent-not-ready=true:NoExecute`"; the `aws-node` DaemonSet goes ("you can delete `aws-node` DaemonSet prior to installing Cilium"); the Cilium operator needs EC2 rights (`CreateNetworkInterface`, `AttachNetworkInterface`, `DeleteNetworkInterface`, `ModifyNetworkInterfaceAttribute`, `AssignPrivateIpAddresses`, `UnassignPrivateIpAddresses`, `CreateTags`, and `Describe*` on instance types, interfaces, subnets, VPCs, route tables, security groups); IPv4 only (<https://docs.cilium.io/en/stable/network/concepts/ipam/eni/>, `Documentation/installation/requirements-eks.rst` at `v1.20.5`).
- AWS: "The Amazon VPC CNI plugin for Kubernetes is the only CNI plugin supported by Amazon EKS with Amazon EC2 nodes. [...] If you plan to use an alternate CNI plugin on Amazon EC2 nodes, we recommend that you obtain commercial support for the plugin or have the in-house expertise" (<https://docs.aws.amazon.com/eks/latest/userguide/alternate-cni-plugins.html>). In chaining mode AWS still supports the address management; in ENI mode nobody but the Cilium project does.
- For this repository: the EKS add-on `vpc-cni` and its role leave `infra/cell`; both node groups and both `EC2NodeClass` objects get the taint as a startup taint; a role for the Cilium operator is added; the layer's alert on free pod addresses per subnet needs a new metric source.
- Security groups for pods are a feature of the VPC CNI (the chaining page turns it on with `ENABLE_POD_ENI` on `aws-node`). In ENI mode an interface takes the security groups of the node's first interface unless set per node. The specification uses no security group per pod: RDS admits the node security group, which still holds.
- Pod Identity: the agent is its own add-on and uses the node role, not the CNI. Whether a pod under Cilium in ENI mode reaches it was not found in either documentation; one test settles it (table below, only if ENI mode is taken).

## 2. vCluster host versions

**Answer.** vCluster 0.37.7 and 0.38.0 both list host Kubernetes 1.34, 1.35 and 1.36. No released vCluster lists 1.37.

**Evidence.**
- The compatibility data of the vendor's documentation: hosts 1.36, 1.35, 1.34; a host is "Tested and verified" with the same virtual minor and "Likely compatible" with the other two (<https://vcluster.com/docs/vcluster/manage/upgrade/supported_versions>, data `static/api/k8s-compatibility.json` in `loft-sh/vcluster-docs`, last updated 2026-08-21).
- `K8SVersionMap` holds `1.36` and `1.35` only, in `v0.37.7` and in `v0.38.0` (`config/default_extra_values.go`).
- Support dates from the same page: "each minor version receives active support for 3 months after its release".

| Release | Released | End of support | End of life |
|---|---|---|---|
| 0.38 | 2026-11-18 on the page; `v0.38.0` published 2026-11-17 14:54 UTC | 2027-02-18 | 2027-05-18 |
| 0.37 with vCluster Platform 4.12 (LTS) | 2026-09-08 | 2027-10-15 | 2028-04-15 |
| 0.37 without the platform | 2026-09-08; `v0.37.7` published 2026-11-10 | 2026-12-08 | 2027-03-08 |
| 0.36 | 2026-07-22 | 2026-10-22 | 2027-01-22 |

"The LTS dates for v0.37 apply only when vCluster v0.37 runs with vCluster Platform v4.12. Without the platform, vCluster v0.37 follows the standard lifecycle, with EOS on 2026 Dec 08 and EOL on 2027 Mar 08."

**Consequence.** Decision 1 (host 1.36) holds for the pin and for the planned ring on 0.38. The layer runs open-source vCluster without the platform, so its 0.37 pin leaves active support on 2026-12-08; 0.38.0 is 7 days old from 2026-11-24 14:54 UTC. A host on 1.37 has no vCluster release to run on (section 10).

## 3. EKS add-ons and CoreDNS

**Answer.** For Kubernetes 1.36 AWS's pages name the newest add-on version of three of the six add-ons. The CoreDNS add-on takes a complete Corefile in its configuration values and keeps it through every update.

| Add-on | Version for 1.36 | Source |
|---|---|---|
| `coredns` | `v1.14.7-eksbuild.35` | <https://docs.aws.amazon.com/eks/latest/userguide/managing-coredns.html> |
| `kube-proxy` | `v1.36.0-eksbuild.65` | <https://docs.aws.amazon.com/eks/latest/userguide/managing-kube-proxy.html> |
| `vpc-cni` | `v1.23.2-eksbuild.12` | <https://docs.aws.amazon.com/eks/latest/userguide/managing-vpc-cni.html> |
| `aws-ebs-csi-driver`, `snapshot-controller`, `eks-pod-identity-agent`, `cert-manager` | no page lists them | `aws eks describe-addon-versions` (table below) |

**Evidence for CoreDNS.** "To keep a custom `Corefile` through every add-on update, set the `corefile` key in the add-on's configuration values to your complete `Corefile` instead of editing the `ConfigMap`. Amazon EKS applies this value on every update, including updates that use `OVERWRITE`." And: "If you use a custom `Corefile`, you must add the `ready` plugin to the config" (managing-coredns page). An edit of the ConfigMap by hand is replaced on an update with `OVERWRITE`, kept with `PRESERVE`, and fails the update with `ConfigurationConflict` when neither is given.

**Other facts.** `snapshot-controller`, `coredns` and `kube-proxy` need no IAM rights; the Pod Identity agent uses the node role (<https://docs.aws.amazon.com/eks/latest/userguide/workloads-add-ons-available-eks.html>). Kubernetes 1.36 is in standard support on EKS until 2027-08-02; 1.34 leaves it on 2026-12-02 (<https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html>). A cluster in extended support costs 0.50 USD per hour instead of 0.10 (point 8).

**Version.** The pages as read on 2026-11-24. Release dates of the `eksbuild` versions are not published, so the 7-day rule is checked on the upstream release: CoreDNS 1.14.7 (2026-08-19), kube-proxy 1.36.0 (2026-04-22), VPC CNI 1.23.2 (2026-09-30).

**Consequence.** Both rewrites go into the add-on's `corefile` value in `infra/cell`, as one complete Corefile that keeps `ready` (4.2). Open: whether the EKS build of CoreDNS carries the `rewrite` plugin (the upstream default build does), and the versions of the other four add-ons.

## 4. The entry

**Answer.** Yes on all three counts for agentgateway 1.7: a Gateway with a ClusterIP Service, TLS passthrough by server name with `TLSRoute` `v1`, and reach through `kubectl port-forward` with the server name set on the client. The layer needs no resolution of `<stream>.<entry.domain>` inside the cluster.

**Evidence.**
- Service type: "By default, the service that is generated for a Gateway is of type LoadBalancer. [...] To keep a Gateway reachable only from inside the cluster, set the service type to ClusterIP." It is set by an `AgentgatewayParameters` object (`agentgateway.dev/v1alpha1`) with `spec.service.spec.type: ClusterIP`, named in the Gateway's `spec.infrastructure.parametersRef` (`group: agentgateway.dev`, `kind: AgentgatewayParameters`). "To reach a ClusterIP gateway, send requests from a pod in the cluster [...] or use kubectl port-forward" (<https://agentgateway.dev/docs/kubernetes/latest/documentation/setup/customize/configs/>, "Internal-only ClusterIP service"). The Service carries the Gateway's name.
- Passthrough: "TLS based passthrough Route / TLSRoute, GEP-2643, Supported, Standard since 1.5" (<https://agentgateway.dev/docs/kubernetes/latest/documentation/about/gateway-api/>). The listener example uses `protocol: TLS`, `tls.mode: Passthrough` and a `TLSRoute` of `gateway.networking.k8s.io/v1`; "The proxy uses each connection's Server Name Indication (SNI) hostname to select a listener" (<https://agentgateway.dev/docs/kubernetes/latest/documentation/setup/listeners/https/>).
- Port-forward: the same page tests the passthrough listener with `kubectl port-forward svc/https-passthrough -n agentgateway-system 9443:443` and `curl --connect-to passthrough.example.com:443:localhost:9443 https://passthrough.example.com/`: the client connects to the local port and sends the route's name as server name.
- kubectl does the same with `tls-server-name`: "Server name to use for server certificate validation. If it is not provided, the hostname used to contact the server is used" (<https://kubernetes.io/docs/reference/kubectl/generated/kubectl/>). The Go TLS client sends that name in the handshake: "ServerName is used to verify the hostname on the returned certificates [...]. It is also included in the client's handshake to support virtual hosting unless it is an IP address" (`crypto/tls`, `Config.ServerName`). A port-forward carries the TCP stream unchanged, so the proxy sees the name.
- vCluster renders the route itself: `apiVersion: gateway.networking.k8s.io/v1`, `kind: TLSRoute`, `hostnames: [<host>]`, backend the release's Service on port 443 (`chart/templates/tlsroute.yaml` and `chart/values.yaml` line 619 at `v0.37.7`). The layer sets `host` to `<stream>.<entry.domain>` and adds that name to the API server's certificate (L `charts/vcluster-values/templates/values.yaml` lines 90 to 104).
- Names inside the cluster: the layer's controller, Argo CD and the host-side CoreDNS reach a control plane at `https://vc-<name>.stream-<name>.svc:443` (L same file, lines 167 to 176). The service-account issuer `https://sa.<name>.<entry.domain>` is never fetched: the controller reads the key set and registers it (L `SPEC.md` §5.7). A control plane may resolve only the identity host (rule 10b). L `docs/host-prerequisites.md` §2.5 asks for the listener and nothing about DNS.

**Version.** agentgateway v1.7.0 (2026-10-27); the pages under `latest` carry "Version 1.7.x". Gateway API v1.7.0 (2026-10-29). vCluster 0.37.7.

**Consequence.** 4.4 names the parameter. The kubeconfig of a person needs three things: `server: https://127.0.0.1:<port>`, `tls-server-name: <stream>.<domain>`, and the virtual cluster's own CA, because the virtual API server ends TLS with its own certificate. The CoreDNS rewrite for `*.<domain>` has no consumer in the layer; it serves only clients inside the cluster that use the entry name and can be dropped. Live: the listener is `Programmed` and one handshake through the port-forward shows the backend's certificate (table below).

## 5. Identity through a port-forward

**Answer.** A login with kubelogin works through a port-forward when four things hold on the person's machine and one in the realm.

| What | Must be true | Why |
|---|---|---|
| Name | `<identity host>` resolves to `127.0.0.1` (hosts entry) | the issuer in the token is `https://<identity host>:8443/realms/<realm>`; kubelogin and the browser both call that URL |
| Port | the port-forward to the Keycloak Service listens on local port 8443 | `KC_HOSTNAME` fixes host and port in every URL Keycloak hands out |
| CA for the issuer | the installation's CA is given to kubelogin (`--certificate-authority`) and trusted by the browser | kubelogin checks the issuer's certificate; the browser shows the login page |
| CA for the API server | the virtual cluster's CA is in the kubeconfig | the virtual API server ends TLS itself (point 4) |
| Name not needed | `<stream>.<domain>` need not resolve | `tls-server-name` carries it |
| Redirect URI | the login client admits `http://localhost:8000` and `http://localhost:18000` | kubelogin "starts the local server at port 8000 or 18000 by default. You need to register the following redirect URIs to the provider" |

Inside the cluster, the virtual API server must resolve the same host (the CoreDNS rewrite of 4.2) and trust the installation's CA for discovery; the layer has no field for that CA yet (section 12).

**Evidence.** kubelogin's usage page at `v1.36.4`: the redirect URIs above; `--certificate-authority` "Path to a cert file for the certificate authority"; "Kubelogin automatically uses the PKCE if the provider supports it" (<https://github.com/int128/kubelogin/blob/v1.36.4/docs/usage.md>).

**Maintenance facts of kubelogin.** Last release v1.36.4 on 2026-09-08; five releases in 2026; repository `int128/kubelogin`, kept by its owner, not archived, last push 2026-11-23, Apache-2.0, about 2,400 stars. Other tools were not reviewed.

**A gap found on the way.** The layer's controller creates the client `stream-<name>` for workloads: confidential, `standardFlowEnabled: false`, `publicClient: false` (L `controller/crates/workspace-controller/src/identity/keycloak.rs`, `desired_client_fields`). A person cannot log in through it. The virtual API server accepts only tokens with `aud: stream-<name>` (L `charts/boundary/templates/oidc-auth.yaml`). L `SPEC.md` §7.1 requires such tokens for people from the identity service, and names no client. The layer's probes got their tokens with `client_credentials`, not with a login. So a public login client with the standard flow, PKCE, the two redirect URIs, and a way to put `stream-<name>` into `aud` must come from this repository's realm root or from the layer; neither specification says which.

**Consequence.** 4.4 and section 9 check 2 name the conditions. The login client and the audience are a new open point (section 12); check 2 of the live proof cannot pass before it is closed.

## 6. SPIRE `aws_kms` with Pod Identity

**Answer.** Yes, by the code: the plugin builds its client from the AWS SDK's default credential chain, and that chain reads EKS Pod Identity. The plugin's documentation names only access keys and an EC2 role; it is behind the code.

**Evidence.**
- `newAWSConfig` calls `config.LoadDefaultConfig(ctx, config.WithRegion(c.Region))` and sets static credentials only when both `access_key_id` and `secret_access_key` are given (`pkg/server/plugin/keymanager/awskms/client.go` at `v1.16.0`, lines 48 to 57).
- SPIRE 1.16.0 uses `aws-sdk-go-v2` v1.47.4 with `config` v1.33.9 (`go.mod`). AWS: "EKS Pod Identities have been added to the Container credential provider which is searched in a step in the default credential chain", from "Go v2 – release-2023-11-14" (<https://docs.aws.amazon.com/eks/latest/userguide/pod-id-minimum-sdk.html>).
- The role needs `kms:CreateAlias`, `CreateKey`, `DescribeKey`, `GetPublicKey`, `ListAliases`, `ScheduleKeyDeletion`, `Sign`, `UpdateAlias`, `DeleteAlias`, and `kms:ListKeys` with the default key discovery; `kms:TagResource` when `key_tags` is set (<https://github.com/spiffe/spire/blob/v1.16.0/doc/plugin_server_keymanager_aws_kms.md>). The default key policy "relies on the SPIRE Server's assumed role".
- The hardened chart `spire` 0.31.0 (server 1.16.0) has the values: `spire-server.keyManager.awsKMS.enabled`, `.region`, `.keyIdentifierValue.{enabled, identifier}` or `.keyIdentifierFile.enabled`, `.keyTags`, `.keyPolicy`; `accessKeyID` and `secretAccessKey` stay empty (`charts/spire/charts/spire-server/values.yaml` at tag `spire-0.31.0`, lines 433 to 462). `keyManager.disk.enabled` is `true` by default and is turned off with it.

**Two more facts from the chart.** The agent's default is `rebootstrapMode: always` (`charts/spire/charts/spire-agent/values.yaml`, line 107), while the layer requires `never`. The chart's defaults are controller manager 0.8.1 and CSI driver 0.3.0, as the specification pins them. Upgrade rule: "SPIRE Servers must be upgraded before SPIRE Agents, and is limited to a jump of at most one minor version" (`doc/upgrading.md` at `v1.16.0`).

**Version.** SPIRE 1.16.0 (2026-11-05), chart `spire` 0.31.0 (2026-11-16).

**Consequence.** 4.5 sets `spire-agent.rebootstrapMode: never` and names the chart values for KMS; 6.5 no longer lists the question as open. It matters only when decision 4 is replicated; one check in B2 confirms it then.

## 7. RDS and the databases of Keycloak and Forgejo

**Answer.** PostgreSQL 18 is on RDS, with IAM database authentication and a managed master password. Keycloak 26.8.2 and Forgejo 15 support it. Whether `db.t4g.micro` can be ordered with it in eu-central-1 is not settled by the documentation.

**Evidence.**
- PostgreSQL 18 on RDS since 2025-11-14; newest minor on RDS 18.6 (RDS release 2026-08-25) (<https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-release-calendar.html>).
- "IAM database authentication with RDS for PostgreSQL is available in all Regions for the following versions: RDS for PostgreSQL 18 – All available versions" (<https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.RDS_Fea_Regions_DB-eng.Feature.IamDatabaseAuthentication.html>).
- "Secrets Manager integration is available in all AWS Regions" (<https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.RDS_Fea_Regions_DB-eng.Feature.SecretsManager.html>); RDS "rotates the secret every seven days by default" (<https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-secrets-manager.html>).
- The class table gives for `db.t4g.micro`: "All PostgreSQL 17, 16, 15, 14, and 13 versions; and 12.7 and higher 12 versions". It names PostgreSQL 18 for no class at all, so it is behind and proves nothing either way (<https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Support.html>).
- Keycloak: PostgreSQL tested with 18, supported "18.x, 17.x, 16.x, 15.x, 14.x" (<https://www.keycloak.org/server/db>, the page of 26.8.2).
- Forgejo 15: "PostgreSQL (>=14)" (<https://forgejo.org/docs/v15.0/admin/installation/database-preparation/>).
- The starting material runs `engine_version = "16"` on `db.t4g.micro` with `manage_master_user_password = true` (`infra/zentrale/rds/main.tf`, lines 94 to 105). PostgreSQL 18 on that class has not run from this code.

**Consequence.** Decision 5 stands. Before the first apply, one read-only command that costs nothing shows whether the class can be ordered (table below). If it cannot, the choice between PostgreSQL 17 on `db.t4g.micro` and another class is the owner's.

## 8. The other unverified lines, and release dates

**Lines that carried a mark.**

| Line of `SPEC.md` | Settled | Evidence |
|---|---|---|
| 4.2, the port of a control plane behind Service port 443 | 8443 | `chart/templates/service.yaml` at `v0.37.7`, lines 29 to 30: `port: 443`, `targetPort: 8443`; L opens 8443 in `allow-control-plane-ingress` |
| 4.4, the parameter for the Service type | `AgentgatewayParameters` | point 4 |
| 4.7, the mounted token of the Keycloak pod | needed for the cluster's own discovery endpoint; open on EKS | "Keycloak uses the token from /var/run/secrets/kubernetes.io/serviceaccount/token to access the in-cluster discovery endpoint. When loading JWKS, it uses the token when its iss claim matches the configured issuer." "For managed Kubernetes clusters where service account tokens use an external issuer, leave the issuer URL empty and provide the Kubernetes API server or another OIDC discovery URL instead" (<https://www.keycloak.org/docs/latest/server_admin/index.html>, "Kubernetes identity providers"). Open bug: Keycloak sends the pod's token to public key endpoints and "Some public endpoints reject requests with that authentication" (<https://github.com/keycloak/keycloak/issues/54193>, reported against 26.8.1, open, no fixed release) |
| 4.10, Alloy `mimir.rules.kubernetes` | a component in general availability; "discovers PrometheusRule Kubernetes resources and loads them into a Mimir instance" | <https://grafana.com/docs/alloy/latest/reference/components/mimir/mimir.rules.kubernetes/>; Alloy v1.22.0 of 2026-11-13, Grafana Labs |
| 4.10, Mimir's query base | prefix `/prometheus` by default (`-http.prometheus-http-prefix`); the header `X-Scope-OrgID` is required unless multi-tenancy is off | <https://grafana.com/docs/mimir/latest/references/http-api/> |
| 6.1, Keycloak upgrades | a patch version rolls without downtime; any other version change is a recreate | "When upgrading to a newer patch version in the same major.minor release stream, Keycloak can perform zero-downtime rolling updates" (<https://www.keycloak.org/server/update-compatibility>) |
| 6.5, SPIRE upgrade order | server first, one minor at a time | point 6 |
| 6.9, a Cilium agent restart | forwarding goes on; lookups under a DNS rule fail meanwhile | point 1 |
| 2.1 and 10, "EKS cannot downgrade" | true for a cluster created at its version; an in-place upgrade can be rolled back one minor within 7 days | "Clusters created at their current version can't be rolled back" (<https://docs.aws.amazon.com/eks/latest/userguide/rollback-cluster.html>) |
| 9, the cost of the proof | 0.32 USD per hour for the objects billed by the hour | below |

**Prices, eu-central-1, on demand** (AWS's price page data, files under `https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/`, published 2026-11-08 to 2026-11-24):

| Object | USD | Count in the proof | USD per hour |
|---|---|---|---|
| EKS cluster in standard support | 0.10 per hour | 1 | 0.1000 |
| `t4g.large`, Linux | 0.0768 per hour | 2 | 0.1536 |
| `t4g.medium`, Linux | 0.0384 per hour | 1 | 0.0384 |
| `t4g.nano`, Linux (NAT) | 0.0048 per hour | 1 | 0.0048 |
| public IPv4 address (NAT) | 0.005 per hour | 1 | 0.0050 |
| RDS PostgreSQL `db.t4g.micro`, single-AZ | 0.019 per hour | 1 | 0.0190 |
| Sum | | | 0.3208 |

That is 7.70 USD for 24 hours. On top, by size and not checked here as a sum: gp3 storage at 0.0952 USD per GiB-month, Secrets Manager at 0.40 USD per secret and month, KMS at 1.00 USD per key and month, and RDS storage, snapshots, ECR storage and data transfer, which were not read.

**Release dates of what the specification adds or bumps** (GitHub release time, UTC; Forgejo from Codeberg). The rule is 7 days on 2026-11-24.

| Component | Version | Released | 7 days old |
|---|---|---|---|
| Cilium | 1.20.5 | 2026-11-17 09:53 | yes, since 2026-11-24 09:53; before it 1.20.4 (2026-10-23) |
| vCluster | 0.37.7 | 2026-11-10 | yes |
| vCluster (planned ring) | 0.38.0 | 2026-11-17 14:54 | yes, since 2026-11-24 14:54; the vendor's page says 2026-11-18 |
| Kubernetes images for vCluster | v1.36.6, v1.35.10 | 2026-10-28 | yes |
| CoreDNS (Streams) | 1.15.0 | 2026-10-21 | yes |
| Gateway API CRDs | v1.7.0 | 2026-10-29 | yes |
| agentgateway | v1.7.0 | 2026-10-27 | yes |
| SPIRE | 1.16.0 | 2026-11-05 | yes |
| chart `spire` (helm-charts-hardened) | 0.31.0 | 2026-11-16 13:59 | yes |
| spiffe-csi-driver | 0.3.0 | 2026-10-23 | yes; 0.4.0 is of 2026-11-24, too young |
| spire-controller-manager | 0.8.1 | 2026-10-31 | yes |
| Argo CD | 3.6.1 | 2026-11-04 | yes; 3.6.2 (2026-11-18) and 3.6.3 (2026-11-24) are too young |
| External Secrets Operator | 2.15.0 | 2026-11-10 | yes |
| Keycloak | 26.8.2 | 2026-11-05 | yes |
| **Forgejo** | **15.0.12** | **2026-11-18 19:28** | **no, from 2026-11-25 19:28; the newest that is: 15.0.11 (2026-10-26)** |
| cert-manager (EKS community add-on) | v1.21.3 | 2026-10-23 upstream | yes; the add-on's own version is open |
| crane (go-containerregistry) | v0.22.1 | 2026-09-04 | yes |
| Grafana Alloy | v1.22.0 | 2026-11-13 | yes |
| kube-state-metrics | v2.20.0 | 2026-08-18 08:46 | yes (>90 days; `kubernetes/kube-state-metrics`, Apache-2.0, not archived, ~6,242 stars, last push 2026-11-24, 4 releases in 2026) |
| kubelogin | v1.36.4 | 2026-09-08 | yes |
| Prometheus Operator CRDs | not pinned in the specification | newest v0.95.2 (2026-11-12) | pin at A3 |

Forgejo's support dates hold as written: 15.0 is the LTS line "supported until 15 July 2027", 17.0 until 28 January 2027 (<https://forgejo.org/releases/>).

## 9. Pods per node: prefix delegation and `maxPods`

Read on 2026-11-25. Observed on the probe before: `t4g.large` 35 pods, `t4g.medium` 17, which is the ENI arithmetic of the VPC CNI's table (`misc/eni-max-pods.txt` at `v1.22.4`: `t4g.large 35`, `t4g.medium 17`); nine DaemonSets fill a quarter or half of that before any workload.

**Answer.**
1. Prefix delegation works on every instance type this repository uses, and Cilium in chaining mode does not take part in it. What it needs is free, contiguous /28 blocks in the node's subnet; this repository's subnets have about 254 of them.
2. The managed node groups `system` and `steuerung` get `maxPods` from EKS, because their launch templates name no AMI; nothing of this repository may set it there. Karpenter's nodes get it only from `kubelet.maxPods` of their `EC2NodeClass`; without it Karpenter writes the ENI arithmetic.
3. AWS's number with prefix delegation is 110 below 30 vCPU and 250 above. On AL2023 the memory nodeadm reserves for the kubelet does not grow with it: it stays 442 MiB on `t4g.medium` and 640 MiB on `t4g.large`.

**Evidence, prefix delegation.**
- "To assign IP prefixes to your nodes, your nodes must be AWS Nitro-based", with VPC CNI 1.9.0 or later for IPv4 (<https://docs.aws.amazon.com/eks/latest/userguide/cni-increase-ip-addresses-procedure.html>). T4g is in the list "Virtualized instances built on the Nitro System", Nitro v2 (<https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-nitro-instances.html>). No NodePool names the class `sandboxed` yet. Its candidates are x86 types with nested virtualization or `.metal` types, all Nitro, and the VPC CNI README supports prefix delegation on bare metal from v1.11 (`README.md` at `v1.22.4`).
- The subnets "must have sufficient contiguous `/28` [...] blocks. [...] Using IP prefixes can fail if IP addresses are scattered throughout the subnet CIDR"; the error is `InsufficientCidrBlocks` (same page). Every node of an installation, Karpenter's included (`karpenter_subnet_id`), sits in `aws_subnet.private[0]`, `cidrsubnet(spec.netz.cidr, 4, 0)`: a /20 for the example's /16, 4096 addresses or 256 /28 blocks. AWS takes the first four and the last address, so 254 blocks are whole at the start. Single addresses (a node's primary address, the EKS control plane's interfaces) split at most one block each. A node with 110 pods and `WARM_PREFIX_TARGET=1` holds at most ⌈110/16⌉ + 1 = 8 prefixes, so the subnet carries about 30 full nodes. A `spec.netz.cidr` smaller than /16 shrinks this by the same factor; at /24 the private subnets are /28 and prefix delegation cannot work.
- Warm pool: "In most cases, the recommended value of 1 for `WARM_PREFIX_TARGET` will provide a good mix of fast pod launch times while minimizing unused IP addresses"; `WARM_IP_TARGET` below 16 is for when addresses must be saved (<https://docs.aws.amazon.com/eks/latest/best-practices/prefix-mode-linux.html>). The README at `v1.22.4` warns that `WARM_IP_TARGET` "will cause additional calls to the EC2 API". Addresses are not short here, so the setting is `WARM_PREFIX_TARGET=1`, the value of the project's own manifest (`config/master/aws-k8s-cni.yaml` at `v1.22.4`).
- Cilium: its chaining page for 1.20 does not mention prefix delegation. It states that the AWS plugin does "IP address management (IPAM) via ENIs" and Cilium attaches to the devices that plugin sets up (<https://docs.cilium.io/en/v1.20/installation/cni-chaining-aws-cni/>). Prefix delegation changes only how `ipamd` obtains addresses from EC2, so the chain is unchanged. Cilium's own EKS chaining test does not set `ENABLE_PREFIX_DELEGATION` (`conformance-aws-cni.yaml` at `v1.20.5`), so no project test covers the combination. The Cilium issues about prefix delegation (#32205, #32209) concern Cilium's own ENI IPAM, which mode `chained` does not use.
- Transition: "we recommend that you create new node groups [...] rather than doing a rolling replacement of existing nodes. Running Pods on a node that has both IP addresses and prefixes assigned can lead to inconsistency in the advertised IP address capacity" (<https://docs.aws.amazon.com/eks/latest/userguide/cni-increase-ip-addresses.html>). Here the rolling update replaces every old node within the same apply, so a mixed node lives only until it is drained.

**Evidence, who sets `maxPods`.**
- Managed node groups: "When you use a managed node group without a custom AMI, Amazon EKS enforces a cap on `maxPods` in the node's user data. For instances with less than 30 vCPUs, the cap is `110`. [...] This value takes precedence over any other `maxPods` configuration" (<https://docs.aws.amazon.com/eks/latest/userguide/choosing-instance-type.html>, "How maxPods is determined"). With prefix delegation: "If you plan to deploy a managed node group without a launch template, or with a launch template that you haven't specified an AMI ID in [...] Managed node groups automatically calculate the maximum number of Pods for you" (procedure page). `aws_launch_template.system` and `.steuerung` carry user data but no `image_id`; the groups name `ami_type` and `release_version`. So EKS writes `maxPods`, and a value in this repository's `NodeConfig` would be overridden. When EKS writes it again: "the next AMI or launch template update of your node group results in new nodes coming up with the changed value" (cni-increase-ip-addresses page). So an installation that runs needs one launch template update after the switch. The comment added to the `NodeConfig` is that update.
- Karpenter 1.15.0: without `kubelet.maxPods`, the pod count is `ENILimitedPods` for AL2023 (`pkg/providers/instancetype/types.go`, `func pods`: `SupportsENILimitedPodDensity`), and the resolver writes that number into the node's kubelet configuration (`pkg/providers/amifamily/resolver.go`, lines 385 to 393). Karpenter has no knowledge of the VPC CNI's prefix mode. The CRD's `spec.kubelet` takes any kubelet field and "Karpenter reads the fields relevant to scheduling (maxPods, [...])" (`vorlagen/karpenter/crds.yaml`). So `kubelet.maxPods: 110` goes into both classes.

**Evidence, the number and the reserved memory.**
- The number: the managed node group's cap above, 110 below 30 vCPU and 250 above; the procedure's own example is `maxPods: 110`. Every size the repository allows has 2 to 8 vCPU (`t4g.medium`, `t4g.large`, and the pool `shared`'s `large`, `xlarge`, `2xlarge`). With prefixes, a `t4g.medium` could address 3 × 5 × 16 + 2 = 242 pods and a `t4g.large` 3 × 11 × 16 + 2 = 530, so 110 is the cap on both. A `.metal` type of the class `sandboxed` would be allowed 250; 110 is below that and still valid.
- Reserved memory: nodeadm at `v20261112` sets `kubeReserved.memory` to `11 * maxPods + 255` MiB, where `maxPods` is its own ENI calculation or `maxPodsExpression` (`nodeadm/internal/kubelet/config.go`, `withDefaultReservedResources`, lines 292 to 306, and `getMemoryMebibytesToReserve`). A `kubelet.config.maxPods` from a `NodeConfig` goes into a separate drop-in file, `config.json.d/40-nodeadm.conf`, and does not change that number (same file, `writeKubeletConfig`; nodeadm's own test `test/e2e/cases/custom-max-pods-expression/scenarios/kubelet-config-max-pods` expects a drop-in holding only `maxPods`). EKS's injected value overrides `maxPodsExpression`, so it arrives the same way. Karpenter assumes the same for AL2023: `UsesENILimitedMemoryOverhead: true` for the default family (`resolver.go` line 151), so it plans `kubeReserved` from the ENI count (`types.go`, `kubeReservedResources`). On `t4g.medium` the reserve stays 11 × 17 + 255 = 442 MiB and on `t4g.large` 11 × 35 + 255 = 640 MiB. If it followed 110 it would be 1465 MiB: 1023 MiB more on `t4g.medium` and 825 MiB more on `t4g.large`. The CPU reserve does not depend on pods: 70m for 2 vCPU, which gives the observed 1930m allocatable. The consequence is that per-pod overhead beyond 17 or 35 pods is not reserved and is covered only by the eviction threshold. This is AWS's behaviour on every AL2023 node with prefix delegation, not a choice made here.

## Still open, settled by the first apply

| # | Open | Command | Expected output |
|---|---|---|---|
| 1 | `db.t4g.micro` with PostgreSQL 18 can be ordered in eu-central-1 (before the apply, read-only, free) | `aws rds describe-orderable-db-instance-options --engine postgres --engine-version 18.6 --db-instance-class db.t4g.micro --region eu-central-1 --query 'OrderableDBInstanceOptions[0].[EngineVersion,DBInstanceClass,SupportsIAMDatabaseAuthentication]' --output text` | `18.6	db.t4g.micro	True` |
| 2 | Add-on versions for 1.36 that no page lists (before the apply, read-only, free) | `for a in aws-ebs-csi-driver snapshot-controller eks-pod-identity-agent cert-manager; do aws eks describe-addon-versions --kubernetes-version 1.36 --addon-name $a --query 'addons[0].addonVersions[0].addonVersion' --output text; done` | four lines, each a version ending in `-eksbuild.<n>`; the same command for `coredns`, `kube-proxy`, `vpc-cni` prints the versions of point 3 or newer |
| 3 | Every pod is under Cilium after the restart (A2) | `kubectl get pods -A -o json \| jq '[.items[] \| select(.spec.hostNetwork != true and .status.phase == "Running")] \| length'` and `kubectl get ciliumendpoints -A --no-headers \| wc -l` | the same number twice |
| 4 | The layer's DNS rule works in chaining mode (A2). In a test namespace: a pod `probe`, and a `CiliumNetworkPolicy` with the layer's rule 10b (`toEndpoints` the `kube-dns` pods, port 53, `rules.dns: [matchName: <identity host>]`) | `kubectl -n a2 exec probe -- getent hosts <identity host>`; then `kubectl -n a2 exec probe -- getent hosts example.org; echo $?` | an address and the name; then no address and `2` |
| 5 | The `kube-apiserver` entity matches the EKS endpoint (A2). Same pod, the policy extended by `toEntities: [kube-apiserver]` | `kubectl -n a2 exec probe -- sh -c 'curl -sk -o /dev/null -w "%{http_code}" --max-time 5 https://$KUBERNETES_SERVICE_HOST/readyz'`, once with the entity rule and once without (the address, not the name: the DNS rule refuses every other name) | an HTTP status (`200`; `401` or `403` also prove reach); without the rule `000` and exit code 28 |
| 6 | The EKS build of CoreDNS accepts both rewrites (A5) | `kubectl -n kube-system rollout status deploy/coredns --timeout=120s`; from a host pod `getent hosts <identity host>`; `kubectl get svc -n zentrale keycloak -o jsonpath='{.spec.clusterIP}'` | `deployment "coredns" successfully rolled out`; the address from `getent` equals the ClusterIP |
| 7 | The entry Service is a ClusterIP and no load balancer exists (A4) | `kubectl get svc -n agentgateway-system entry -o jsonpath='{.spec.type}'`; `kubectl get svc -A -o jsonpath='{range .items[?(@.spec.type=="LoadBalancer")]}{.metadata.name}{"\n"}{end}'` | `ClusterIP`; no line |
| 8 | Passthrough by server name through a port-forward (A4, and section 9 check 1) | `kubectl port-forward -n agentgateway-system svc/entry 8444:443 &` then `openssl s_client -connect 127.0.0.1:8444 -servername <stream>.<domain> </dev/null 2>/dev/null \| openssl x509 -noout -ext subjectAltName` | a line that contains `DNS:<stream>.<domain>`: the backend's own certificate |
| 9 | Keycloak accepts a host service-account token on EKS (A5; decides the mounted token and bug 54193) | `curl -s -o /dev/null -w '%{http_code}' --cacert <installation CA> -d grant_type=client_credentials -d client_id=<controllerClientId> -d client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer -d client_assertion=$(kubectl create token <controller service account> -n <controller namespace> --audience https://<identity host>:8443/realms/<realm>) https://<identity host>:8443/realms/<realm>/protocol/openid-connect/token` from a host pod *(the audience value is a proposal: the realm's issuer)* | `200` |
| 10 | A person's login returns a token for the Stream (section 9 check 2; needs the login client of point 5) | `kubectl oidc-login get-token --oidc-issuer-url=https://<identity host>:8443/realms/<realm> --oidc-client-id=<login client> --certificate-authority=<installation CA>`, then `kubectl --server https://127.0.0.1:8444 --tls-server-name <stream>.<domain> --certificate-authority <virtual cluster CA> --token <token> auth whoami` | a credential with `status.token`; `whoami` prints `oidc:<sub>` and the group path |
| 11 | `aws_kms` takes Pod Identity credentials (B2, only if decision 4 is replicated) | `kubectl get pod -n spire spire-server-0 -o jsonpath='{.status.containerStatuses[?(@.name=="spire-server")].ready}'`; `aws kms list-aliases --query "length(Aliases[?starts_with(AliasName, 'alias/SPIRE_SERVER/<trust domain>/')])"` | `true`; a number of 1 or more |
| 12 | Pod Identity reaches pods under Cilium in ENI mode (only if decision 2's alternative is taken) | from a pod whose service account has a Pod Identity association: `aws sts get-caller-identity --query Arn --output text` | the ARN of the associated role, not of the node role |
| 13 | Forgejo 15.0.12 takes status writes with identity-service tokens (U24), unchanged | section 9 check 8 | the status `<statusContext>/check` on the pull request |
| 14 | Prefix delegation is on (point 9) | `kubectl -n kube-system get ds aws-node -o jsonpath='{range .spec.template.spec.containers[?(@.name=="aws-node")].env[*]}{.name}={.value}{"\n"}{end}' \| grep -E '^(ENABLE_PREFIX_DELEGATION\|WARM_PREFIX_TARGET\|WARM_IP_TARGET\|MINIMUM_IP_TARGET)='` | `ENABLE_PREFIX_DELEGATION=true` and `WARM_PREFIX_TARGET=1`, no `WARM_IP_TARGET` or `MINIMUM_IP_TARGET` line |
| 15 | EKS writes 110 for both node groups, Karpenter's class too (point 9) | `kubectl get nodes -o custom-columns=NAME:.metadata.name,TYPE:.metadata.labels.node\.kubernetes\.io/instance-type,GROUP:.metadata.labels.eks\.amazonaws\.com/nodegroup,POOL:.metadata.labels.karpenter\.sh/nodepool,PODS:.status.allocatable.pods` | `110` in every row |
| 16 | The kubelet's memory reserve stays at the ENI value (point 9) | `kubectl get --raw /api/v1/nodes/<node>/proxy/configz \| jq -c '.kubeletconfig \| {maxPods, kubeReserved}'` on a `t4g.large` and a `t4g.medium` node | `maxPods` 110; `kubeReserved.memory` `640Mi` and `442Mi` |

## What could not be reached

- No AWS access: rows 1 and 2 above are the two facts that a read-only call would have closed today.
- Cilium's connectivity test sources are not in the repository at `v1.20.5`, so which single tests the filter `!fqdn,!l7` drops was not read; the filter and its comment were.
- The EKS add-on configuration schema itself (`aws eks describe-addon-configuration`) was not read; the `corefile` key is taken from AWS's user guide.
- Release dates of EKS `eksbuild` add-on versions are not published.
