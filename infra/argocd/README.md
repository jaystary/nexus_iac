# Argo CD: Upstream- und Runtime-Pins

Zwei Pin-Dateien, kein Code. Argo CD Core selbst kommt aus der OpenTofu-Wurzel [`infra/cell-addons`](../cell-addons/README.md), in Cell 01 wie in jeder wegwerfbaren Cell ([Spec 51](../../docs/specs/51-revision-1-zustand.md#argo-cd-core-der-cell-01-aus-infracell-addons-e1414a), E14.14a). Die frühere Skript-Installation (`render.py`, `infra/build/argocd.sh`, `infra/build/argocd-os-patch.sh`) ist gelöscht; ihre Objekte in Cell 01 übernimmt das Release `argocd` ohne Skript-Schreiber.

- `upstream.json` bindet Argo CD 3.5.6 (Apache-2.0, Commit `c2b1e30`, Release 20.10.2026, verkürzte Altersfrist nur nach E-32) und Redis 8.2.10-alpine (AGPLv3 unter anderem, historischer Build vom 21.09.2026) an Index, Linux-ARM64-Manifest, Config-Digest, Signatur- und Provenance-Identität. Es ist die Belegbasis der Runtime-Pins und der Katalogzeilen in [`infra/spiegel/images.txt`](../spiegel/images.txt).
- `runtime.json` nennt die zwei Images, die laufen: die am 02.11.2026 gepatchten ARM64-Images aus dem ECR-Spiegel (Argo `sha256:9f487883…`, Redis `sha256:10d74f23…`) mit Quellcommit, Task, Receipt-, SBOM- und Scan-Hashes (ECR Basic, keine OS-Befunde am 02.11.2026). `infra/cell-addons/main.tf` liest daraus die Digests, `plan_guard.py` erlaubt an jedem Pod nur diese beiden. `advisory_review_complete`, `runtime_gates_complete` und `gitops_active` bleiben `false`.

Ein neuer Pin ist eine geprüfte Änderung dieser Dateien und des Katalogs; ein Multi-Arch-Pin (Argo CD 3.5.7, Redis 8.2.11) steht als offene Frage in Spec 51, weil die ARM64-Pins die Pods auf den ARM-Systemknoten der Cell 01 legen.

Mode C: Die Dateien sind Daten; Argo CD und die Wurzel brauchen kein Modell.
