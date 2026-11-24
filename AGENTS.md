# AGENTS.md

Rules for the agent that builds here, and for people. Read this first, then `README.md`, `docs/origin.md` and the
sections of `docs/SPEC.md` your issue names.

## The requirement

- `docs/SPEC.md` is the requirement. If it contradicts itself, the code or the layer, report it; do not build around it.
- New behaviour goes into the specification first, in the same pull request as the code.
- A value or claim without a checked source carries `(proposal)`.
- Reuse what is here before writing new: the starting material ran against AWS, a rewrite did not.
- Build the smallest complete change. Delete what the change makes unused.

## Work

- One issue, one branch, one pull request. The pull request text carries each proof bullet with its command and output.
- You file no issues. Questions and findings go through the mailbox to the coordinator.
- A finding is fixed in the issue where it was found.
- Two attempts per cause, then the cause is fixed. Nothing is run again because it was red.
- The coordinator reviews and merges: squash, with `Closes #n` when every proof bullet is met.

## AWS

- You have no AWS access and never ask for credentials. A run against AWS is requested with the exact command; the
  coordinator runs it on the pull request's head, rebased on `main`, and returns the output. A later rebase voids it.
- Every apply costs money and needs the owner's yes. Name the objects and instance classes before you ask.
- A probe installation is torn down right after its proof.
- OpenTofu state and KMS keys are never deleted. No `tofu state rm`. A destroy plan excludes every KMS key.
- The running Cell of the Cell model is never named in a command or an input here. It shares the account.
- Account-wide objects of the existing account (state bucket, budget, cost tags, cost report) belong to another
  repository: nothing here plans a change to them.

## Code

- Every setting comes from an input file with a schema. No installation, account, Factory or Stream name is bound in
  code; a second example with other names must render.
- One declarative writer per object: an OpenTofu root, an Argo CD Application or a controller. Scripts only check.
- No wrapper script around `tofu`. A make target is one `terragrunt run --all`.
- A step by hand is listed with its exact command in one file: `tools/ausrollen/ausserhalb-iac.md`.
- Images by digest from the installation's registry mirror; charts by version and digest (`infra/spiegel/images.txt`).
- A change under `infra/host/chart` or `infra/host/observability` raises that chart's `version` in the same pull request:
  `chart-oci.sh` publishes it under that version into a repository with immutable tags, which refuses a changed chart under an old version.
- A release is at least 7 days old before it is pinned, and comes from a maintained project. For a new dependency the
  pull request gives the facts: last release, its date, who maintains it, and what was considered instead.
- No secret, account number, home path or name of a person in the repository. The placeholder account is
  `999988887777`. Inputs of a real account stay out of the repository.
- No secret value in OpenTofu state: secrets are made in the cluster and live in Secrets Manager.
- German identifiers of the starting material stay as they are. New names, comments and documents are English.
- A comment says why, in one line. No ticket numbers of other repositories in new code.

## Proof

- Proof of infrastructure code is plan and apply on a probe installation: the command and what its output shows.
- No mock tests of AWS. Offline tests exist only for four kinds: guards against data loss, access rules, input lints,
  and generator drift (a committed render that must equal the fresh one).
- `make pre-ci` is green before review, on the runner as on a laptop. It runs the guard (`tools/guard/README.md`):
  its baseline only shrinks.
- A test is never weakened to make a change pass. A removed test is named in the pull request with its reason.
- Do not claim what you did not run. Say what is unverified.

## Commits and pull requests

- Conventional Commits in English. One commit, one intent. The body ends with `Refs #<issue>`.
- No attribution to a model, a vendor or a tool, in commits, pull requests or files.
- A pull request names what it changed, each proof bullet with command and output, the AWS runs it asks for with
  their cost objects, and what it left unverified.

## Language

- English. Simple words, short sentences, plain technical terms.
- Product terms stay as they are: installation, Stream, Factory, Zentrale, Gate.
