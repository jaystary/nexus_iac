# Argo CD: the runtime pins

One file, no code. Argo CD itself comes from the OpenTofu root [`infra/cell-addons`](../cell-addons/README.md).

`runtime.json` names the two images that run, each by the digest the mirror catalog [`infra/spiegel/images.txt`](../spiegel/images.txt) holds for it: Argo CD v3.6.1 (the upstream index for amd64 and arm64, created 2026-11-04; the version the workspace layer is tested on) and Redis 8.2.10-alpine (the upstream ARM64 image). `infra/cell-addons/main.tf` reads the digests from it, and its plan refuses a render in which a pod runs any other image.

A new pin is a change of this file and of the catalog line in the same commit; `make spiegel` copies the image before the plan.

Operation without a model: the file is data.
