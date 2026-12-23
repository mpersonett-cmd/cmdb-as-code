# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-23

First release.

### Added

- Record format: one YAML file per component at `inventory/<system>/<name>.yaml`, with
  kinds `service`, `database`, `queue`, `bucket`, `cache`, `external`, `team`, `cluster` and
  `pipeline`, and typed edges `calls`, `reads`, `writes`, `publishes`, `consumes`, `deploys`
  and `runs_on`. JSON Schema in `schema/component.schema.json`.
- `cmdb validate`: YAML, schema, reference and file-location checks, plus ten configurable
  rules (`owner-required`, `tier-required`, `classification-required`, `oncall-for-tier`,
  `runbook-for-tier`, `acyclic`, `edge-target-kind`, `tier-inversion`,
  `classification-flow`, `environment-coverage`). Errors include file, line and field path.
- `cmdb graph`: Mermaid, Graphviz DOT and JSON output, for the whole estate or one system.
- `cmdb impact` and `cmdb deps`: transitive blast radius and dependencies, grouped by tier,
  with the owning teams and their on-call to notify.
- `cmdb docs`: deterministic Markdown catalog with Mermaid diagrams; `--check` for CI.
- `cmdb drift`: compares records with `kubectl get -o json` exports and Terraform state
  (raw state or `terraform show -json`) and reports missing, unmanaged and mismatched
  objects (replicas, image repository, namespace, Terraform attributes).
- `cmdb report`: counts by system, kind, owner, tier and data classification; largest blast
  radius; gaps such as missing runbooks.
- `cmdb schema`: prints the record schema.
- `cmdb.config.yaml` for rule severities and options, docs and drift settings.
- Example inventory for a fictional shop, with drift fixtures, a generated catalog in
  `examples/site/`, and an example nightly drift workflow.

[Unreleased]: https://github.com/mpersonett-cmd/cmdb-as-code/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/mpersonett-cmd/cmdb-as-code/releases/tag/v0.1.0
