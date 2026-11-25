# Backup of the Zentrale's Forgejo

Hourly snapshots of Forgejo's repositories (docs/SPEC.md 6.2). Forgejo keeps repositories and attachments on the claim
`zentrale/forgejo-data`; its database is the RDS instance of [`infra/datenbank`](../datenbank/README.md), whose automated
backups and point-in-time restore cover it.

**Creates:** the tag `fabrik:forgejo-sicherung` on the attached volume of `forgejo-data` (found by the EBS CSI tags of the
claim and the cluster), a DLM policy on that tag (hourly, 48 kept, enabled in every installation), and its IAM role,
limited to that volume, its key and the policy's own snapshots. Each snapshot carries the installation's tags,
`kubernetes.io/created-for/pvc/name = forgejo-data` and `fabrik:forgejo-sicherung-quelle = <volume id>`.

## Start and teardown

Part of `make ausrollen`, after `infra/zentrale/wurzel` (the volume exists once Forgejo has started). Destroyed before
the Zentrale. DLM keeps its snapshots when the policy goes: a probe's teardown deletes them by the listed step
(`tools/ausrollen/ausserhalb-iac.md`, "Abbau einer Cell", step 2a). The unit needs Forgejo running: while it is
scaled to 0 no volume is in use and its plan stops (B1.4 says when).

## Restore

The restore of `forgejo-data` from a snapshot into a new claim, the database to the same minute, and the switch back are
listed steps with their commands: `tools/ausrollen/ausserhalb-iac.md`, B1. After a restore the original volume stays
detached; the next `make ausrollen` moves the policy to the restored volume, because it targets only the attached one.

## Mode C

No model takes part: DLM takes and prunes the snapshots; a restore is the listed commands.
