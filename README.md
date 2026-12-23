# cmdb-as-code

**CMDB as code: reviewable, diffable, testable.**

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Dependencies: 2](https://img.shields.io/badge/runtime%20deps-PyYAML%20%2B%20jsonschema-lightgrey)

`cmdb-as-code` keeps your configuration management database where your engineers already
work: in a git repository, as one small YAML file per component. A single `cmdb` command
validates the records, draws the dependency graph, answers "what breaks if this goes down?",
publishes a Markdown service catalog, and checks the inventory against what is actually
running in Kubernetes and Terraform.

```text
$ cmdb impact orders-db
Blast radius of fulfillment/orders-db (database, tier 1, owner team-fulfillment)
4 components depend on it: 2 direct, 2 transitive.

Tier 1 (3)
  fulfillment/order-service  service  team-fulfillment  direct, reads
  storefront/checkout-api    service  team-storefront   2 hops via fulfillment/order-service
  ...
```

## Why a CMDB in git?

Most CMDBs are a GUI in front of a database. Records drift out of date because updating them
is a separate chore, nobody reviews the changes, and nothing fails when they are wrong.
Keeping the inventory as code fixes the incentives:

| | GUI CMDB | cmdb-as-code |
|---|---|---|
| **Change process** | Edit a form; no review | Pull request, reviewed by the owning team (`CODEOWNERS`) |
| **History** | Audit log, if enabled | `git log -p inventory/payments/payments-db.yaml` |
| **Correctness** | Whatever was typed | Schema + rules in CI: owners exist, tier-1 has on-call and a runbook, no sync dependency cycles |
| **Freshness** | Decays silently | `cmdb drift` compares records with live Kubernetes and Terraform state, nightly |
| **Consumers** | Proprietary API | Plain YAML, JSON output, Markdown docs, Mermaid and Graphviz diagrams |
| **Cost** | Licences, admins | A Python package and a CI job |

The trade-off: a git inventory has no UI for non-engineers and no live discovery. It works
best as the reviewed source of truth that other tools (a portal, an incident bot, a
ServiceNow sync) read from. See the [roadmap](#roadmap).

## How it fits together

```mermaid
flowchart LR
  subgraph repo["Git repository"]
    inv[("inventory/system/component.yaml")]
    cfg["cmdb.config.yaml<br/>(rules, docs, drift)"]
  end
  subgraph cmdb["cmdb CLI"]
    load["load + JSON Schema"] --> rules["semantic rules"] --> model["graph model"]
  end
  inv --> load
  cfg --> rules
  model --> cmd_validate["validate<br/>(CI gate)"]
  model --> cmd_graph["graph<br/>(Mermaid / DOT / JSON)"]
  model --> cmd_impact["impact / deps<br/>(blast radius)"]
  model --> cmd_docs["docs<br/>(Markdown catalog)"]
  model --> cmd_report["report<br/>(gaps and stats)"]
  live["kubectl get -o json<br/>terraform state"] --> cmd_drift["drift<br/>(missing / unmanaged / mismatch)"]
  model --> cmd_drift
```

## Quick start

```bash
git clone https://github.com/mpersonett-cmd/cmdb-as-code && cd cmdb-as-code
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
cmdb validate examples/inventory
cmdb impact payments-db
```

The repository ships with an example inventory for **Acme Shop**, a fictional online store:
23 components in four systems (`storefront`, `payments`, `fulfillment`, `platform`), four
teams, three third-party providers, and a Kubernetes export plus a Terraform state file with
deliberate drift. The [generated catalog](examples/site/index.md) shows what `cmdb docs`
produces.

## Commands

| Command | What it does | Exit codes |
|---|---|---|
| `cmdb validate [path]` | Schema, references and rules. Errors are `file:line: path: message`. `--strict` fails on warnings, `--format json` for tooling. | 0 OK, 1 errors |
| `cmdb graph [--system X] [--format mermaid\|dot\|json]` | The dependency graph, or one system plus its direct neighbours. `--edge-type` filters. | 0 |
| `cmdb impact <component>` | Blast radius: everything that transitively depends on it, grouped by tier, with the teams to page. | 0, 2 unknown component |
| `cmdb deps <component>` | Everything it transitively depends on. | 0, 2 |
| `cmdb docs [--out DIR] [--check]` | One Markdown page per system plus an index. Byte-for-byte deterministic, so `--check` can gate CI. | 0, 1 out of date |
| `cmdb drift --kubernetes F [--terraform F]` | Declared vs live: missing, unmanaged and mismatched attributes. `--format json`, `--fail-on`. | 0 clean, 1 drift |
| `cmdb report` | Counts by system, kind, owner, tier and data class; largest blast radius; gaps such as missing runbooks. | 0 |
| `cmdb schema` | Print the record JSON Schema. | 0 |

Every command reads `cmdb.config.yaml` from the current directory or a parent (or
`--config FILE`). Exit code 2 always means a usage or input problem.

Components are referred to as `name` when the name is unique, or `system/name`.

## Sample output

### Blast radius

```text
$ cmdb impact orders-db
Blast radius of fulfillment/orders-db (database, tier 1, owner team-fulfillment)
Edge types: calls, reads, writes, publishes, consumes, runs_on

4 components depend on it: 2 direct, 2 transitive.

Tier 1 (3)
  fulfillment/order-service  service  team-fulfillment  direct, reads
  storefront/checkout-api    service  team-storefront   2 hops via fulfillment/order-service
  storefront/web-frontend    service  team-storefront   3 hops via fulfillment/order-service -> storefront/checkout-api

Tier 2 (1)
  fulfillment/warehouse-worker  service  team-fulfillment  direct, writes

Owners to notify
  team-fulfillment  #team-fulfillment  page: fulfillment-primary  tier 1  2 components
  team-storefront   #team-storefront   page: storefront-primary   tier 1  2 components
```

`cmdb impact k8s-main` shows all ten workloads on the shared cluster, through `runs_on` edges.
`deploys` edges (pipeline to service) are left out of blast radius unless you ask for them
with `--edge-type deploys`, because a broken pipeline stops releases, not traffic.

### Drift

```text
$ cmdb drift --kubernetes examples/drift/kubectl-get-all.json \
             --terraform examples/drift/terraform.tfstate.json --cluster k8s-main
kubernetes: examples/drift/kubectl-get-all.json (10 declared, 11 live in scope)
terraform: examples/drift/terraform.tfstate.json (9 declared, 10 live in scope)

KUBERNETES (6 findings)
  MISSING    Deployment fulfillment/warehouse-worker        fulfillment/warehouse-worker
  MISMATCH   Deployment payments/fraud-scorer               payments/fraud-scorer         namespace: declared payments, live default
  MISMATCH   Deployment storefront/checkout-api             storefront/checkout-api       image: declared registry.acme-shop.example/storefront/checkout-api, live docker.io/acmeshop/checkout-api:2.14.0
  MISMATCH   Deployment storefront/web-frontend             storefront/web-frontend       replicas: declared 3, live 5
  UNMANAGED  Deployment storefront/promo-banner-experiment  (not in inventory)
  UNMANAGED  StatefulSet fulfillment/legacy-label-printer   (not in inventory)

TERRAFORM (5 findings)
  MISSING    module.storefront.aws_s3_bucket.product_images     storefront/product-images
  MISMATCH   module.fulfillment.aws_db_instance.orders          fulfillment/orders-db      instance_class: declared db.r6g.xlarge, live db.r6g.large
  MISMATCH   module.platform.aws_eks_cluster.main               platform/k8s-main          version: declared 1.30, live 1.29
  UNMANAGED  aws_s3_bucket.tmp_export                           (not in inventory)
  UNMANAGED  module.fulfillment.aws_sqs_queue.order_events_dlq  (not in inventory)

Summary: 2 missing, 5 mismatched, 4 unmanaged
```

### Validation

```text
$ cmdb validate tests/fixtures/bad-inventory
tests/fixtures/bad-inventory/shop/api.yaml:4: error [oncall-for-tier] owner: tier-1 component owned by 'team-x', which has no contacts.oncall
tests/fixtures/bad-inventory/shop/api.yaml:8: error [reference] depends_on[0].target: unknown component 'missing-thing'
tests/fixtures/bad-inventory/shop/api.yaml:11: error [edge-target-kind] depends_on[1].type: 'publishes' cannot target a database ('shop/db'); allowed: queue, external
tests/fixtures/bad-inventory/shop/api.yaml:12: error [acyclic] depends_on[2]: dependency cycle over calls/reads/writes edges: shop/api -> shop/worker -> shop/api
tests/fixtures/bad-inventory/shop/api.yaml:12: warning [tier-inversion] depends_on[2]: tier-1 component calls tier-2 'shop/worker'; it can be no more reliable than its weakest hard dependency
tests/fixtures/bad-inventory/shop/typo.yaml:1: error [schema] unknown field(s) ('ownr' was unexpected)
...
FAILED: 5 valid records in tests/fixtures/bad-inventory, 13 error(s), 1 warning(s)
```

### Graph

`cmdb graph --system payments` renders on GitHub as:

```mermaid
flowchart LR
  subgraph s_fulfillment["fulfillment"]
    n_fulfillment__order_service["order-service"]
  end
  subgraph s_payments["payments"]
    n_payments__fraud_models[/"fraud-models"\]
    n_payments__fraud_scorer["fraud-scorer"]
    n_payments__payment_events>"payment-events"]
    n_payments__payments_api["payments-api"]
    n_payments__payments_db[("payments-db")]
    n_payments__paystream{{"paystream"}}
  end
  subgraph s_storefront["storefront"]
    n_storefront__checkout_api["checkout-api"]
  end
  n_fulfillment__order_service -.->|consumes| n_payments__payment_events
  n_payments__fraud_scorer -->|reads| n_payments__fraud_models
  n_payments__payments_api -->|calls| n_payments__fraud_scorer
  n_payments__payments_api -.->|publishes| n_payments__payment_events
  n_payments__payments_api -->|writes| n_payments__payments_db
  n_payments__payments_api -->|calls| n_payments__paystream
  n_storefront__checkout_api -->|calls| n_payments__payments_api
  classDef tier1 stroke-width:3px
  class n_payments__fraud_models,n_payments__fraud_scorer,n_payments__payment_events,n_payments__payments_api,n_payments__payments_db,n_payments__paystream tier1
  classDef context stroke-dasharray:4 3,opacity:0.7
  class n_fulfillment__order_service,n_storefront__checkout_api context
```

(This one is filtered with `--edge-type calls --edge-type reads --edge-type writes --edge-type
publishes --edge-type consumes` to leave out the `runs_on` and `deploys` edges.)

## Record format

One file per component at `inventory/<system>/<name>.yaml`. The path must match the record,
so a file can never claim to be something else.

```yaml
# inventory/payments/payments-api.yaml
kind: service                 # service, database, queue, bucket, cache, external, team, cluster, pipeline
name: payments-api
system: payments
description: Authorises, captures and refunds card payments.
owner: team-payments          # a team record
tier: 1                       # 1 (most critical) .. 4
data_classification: restricted   # public, internal, confidential, restricted
environments: [staging, production]
depends_on:                   # typed edges: calls, reads, writes, publishes, consumes, deploys, runs_on
  - { target: fraud-scorer, type: calls }
  - { target: paystream, type: calls }
  - { target: payments-db, type: writes }
  - { target: payment-events, type: publishes }
  - { target: platform/k8s-main, type: runs_on }
runtime:                      # hints for `cmdb drift`
  kubernetes:
    cluster: k8s-main
    namespace: payments
    kind: Deployment
    container: payments-api
    replicas: 3
    image: registry.acme-shop.example/payments/payments-api
links:
  runbook: https://runbooks.acme-shop.example/payments/payments-api
  dashboard: https://grafana.acme-shop.example/d/payments
tags: [pci, revenue]
```

Teams are records too (`kind: team`, usually in `inventory/org/`) with `contacts.chat`,
`contacts.email` and `contacts.oncall`. Third parties are `kind: external` with a `vendor`.

The full reference, including every edge type and rule, is in
[docs/record-format.md](docs/record-format.md). The JSON Schema is in
[schema/component.schema.json](schema/component.schema.json); add
`# yaml-language-server: $schema=<path>/component.schema.json` to the top of a record to get
completion and inline errors in editors that use the YAML language server.

## Rules

Each rule's severity (`error`, `warning`, `off`) and options are set in `cmdb.config.yaml`:

| Rule | Default | Checks |
|---|---|---|
| `owner-required` | error | Every non-team component has an owner. |
| `tier-required` | warning | Services, data stores, externals and clusters declare a tier. |
| `classification-required` | error | Services and data stores declare `data_classification`. |
| `oncall-for-tier` | error | Tier ≤ `max_tier` (1) is owned by a team with `contacts.oncall`. |
| `runbook-for-tier` | error | Tier ≤ `max_tier` (1) has `links.runbook`. |
| `acyclic` | error | No cycles over `calls`/`reads`/`writes`. Async cycles through queues are fine. |
| `edge-target-kind` | error | Edges point at sensible kinds: `publishes` targets a queue, `runs_on` a cluster, and so on. |
| `tier-inversion` | warning | A component does not hard-depend on a less critical tier. |
| `classification-flow` | warning | A component does not read data classified above its own level. |
| `environment-coverage` | warning | A dependency exists in every environment the dependent runs in. |

Always on: valid YAML, the schema, file location, unique IDs, references that resolve, and
owners that are teams.

```yaml
# cmdb.config.yaml
inventory: inventory
rules:
  runbook-for-tier: { severity: error, max_tier: 2 }
  tier-inversion: error
  environment-coverage: off
docs:
  out: site
  title: Service catalog
drift:
  ignore_namespaces: [kube-system, monitoring]
```

## Drift detection

`cmdb drift` never calls a cloud or cluster API. It reads exports, so the same check runs on
a laptop, in CI, and in tests:

```bash
kubectl get all -A -o json > live.json          # or: kubectl get deploy,sts,ds,cronjob -A -o json
terraform state pull > state.json               # or: terraform show -json > state.json
cmdb drift --kubernetes live.json --terraform state.json --cluster k8s-main
```

| Finding | Kubernetes | Terraform |
|---|---|---|
| **missing** | A declared workload (`kind namespace/name`) is not running | A declared address is not in state |
| **unmanaged** | A top-level workload is not in the inventory (system namespaces ignored) | A resource of a tracked type (databases, buckets, queues, clusters, ...) is not in the inventory |
| **mismatch** | `replicas`, image repository (tag and digest ignored, registry compared), or namespace | Any attribute listed under `runtime.terraform.attributes`, dotted paths allowed |

Use `--fail-on missing,mismatch` to choose which categories fail the build.
[examples/drift-check.yml](examples/drift-check.yml) is a GitHub Actions workflow that runs
drift nightly and opens (or updates) an issue when something changed.

## Using it for your own estate

1. Copy `cmdb.config.yaml` and start an `inventory/` directory: teams first, then your
   tier-1 services and the data stores they touch. Twenty records is enough to be useful.
2. Add `CODEOWNERS` entries per system directory so each team reviews its own records.
3. Gate pull requests on `cmdb validate` and `cmdb docs --check` (see
   [.github/workflows/ci.yml](.github/workflows/ci.yml)).
4. Turn on the nightly drift workflow once the `runtime` hints are filled in.
5. Point incident tooling at `cmdb impact <component> --format json` for "who do we page?".

## Design

- [ADR 0001: one file per component, typed edges](docs/adr/0001-one-file-per-component-typed-edges.md)
- Graph algorithms (BFS for impact and deps, Tarjan's SCC for cycles) are under 200 lines of
  plain Python with no recursion, so there is no `networkx` dependency and no recursion limit.
- Output is sorted everywhere. The same inventory always produces the same bytes, which is
  what makes `cmdb docs --check` and golden-file tests possible.

## Development

```bash
pip install -e '.[dev]'
pytest -q
ruff check . && ruff format --check .
mypy
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Roadmap

- **Importers** that draft records from AWS Config, GCP Cloud Asset Inventory and Azure
  Resource Graph, so a new inventory starts at 80% instead of 0%.
- **Live drift sources**: optional direct Kubernetes and cloud API readers alongside file
  exports.
- **ServiceNow export**: push components and relationships to `cmdb_ci` tables, so the git
  inventory stays the source of truth while ITSM keeps working.
- **Backstage interop**: export to and import from `catalog-info.yaml` (`Component`,
  `Resource`, `System`, `Group`, `dependsOn`).
- **Ownership and on-call sync**: check `contacts.oncall` against the paging tool's schedules.
- **Change risk in pull requests**: comment with the blast radius of every component a PR
  touches.
- **SLO links**: attach SLOs to components and roll error budgets up the dependency graph.

## License

[MIT](LICENSE)
