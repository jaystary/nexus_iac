# infra

The OpenTofu roots of an installation; each root has its Terragrunt unit `terragrunt.hcl`, which includes [`root.hcl`](root.hcl) (`make ausrollen INSTALLATION=<installation>`).

Terragrunt v1.2.1 (darwin_arm64, SHA-256 `54007138efec39b52c1ba987e1211ab8fd8d0a6c361468d1de26327fe52d9541`, checked against the release's `SHA256SUMS`), with OpenTofu 1.12.12 (path: `TERRAGRUNT` in the `Makefile`); pinned versions (`tools/toolchain/versions.json`), each at least 14 days old.
