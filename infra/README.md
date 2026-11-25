# infra

OpenTofu-Wurzeln von Zentrale und Cells; jede Wurzel einer Cell hat ihre Terragrunt-Einheit `terragrunt.hcl`, die [`root.hcl`](root.hcl) einbindet ([Spec 11](../docs/specs/11-cell-template.md#ausrollen-einer-cell-e23321), `make ausrollen INSTALLATION=<installation>`).

Terragrunt v1.2.1 (darwin_arm64, SHA-256 `54007138efec39b52c1ba987e1211ab8fd8d0a6c361468d1de26327fe52d9541`, gegen `SHA256SUMS` des Releases geprüft), mit OpenTofu 1.12.12 (Pfad: `TERRAGRUNT` im `Makefile`); gepinnte Versionen (`tools/toolchain/versions.json`), jeweils mindestens 14 Tage alt (Invariante 7).
