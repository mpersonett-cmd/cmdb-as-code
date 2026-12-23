# Record format

Every component is one YAML file at `inventory/<system>/<name>.yaml`. The machine-readable
definition is [`schema/component.schema.json`](../schema/component.schema.json) (JSON Schema
2020-12); `cmdb schema` prints the same schema. This page explains the fields and the rules
that run on top of the schema.

- [Layout](#layout)
- [Fields](#fields)
- [Kinds](#kinds)
- [Edges](#edges)
- [References](#references)
- [Runtime hints for drift](#runtime-hints-for-drift)
- [Rules](#rules)
- [Configuration](#configuration)

## Layout

```text
inventory/
  org/
    team-payments.yaml
  payments/
    payments-api.yaml
    payments-db.yaml
  storefront/
    checkout-api.yaml
```

- The directory is the `system`; the file name is the `name`. `cmdb validate` fails with
  `file-location` if they disagree.
- `.yaml` and `.yml` both work. Paths that start with a dot (such as `.git/`) are skipped.
- A component's ID is `system/name`, for example `payments/payments-db`.
- Teams can live in any system directory. `org/` is the convention.

## Fields

| Field | Type | Applies to | Notes |
|---|---|---|---|
| `kind` | enum | all | Required. See [Kinds](#kinds). |
| `name` | slug | all | Required. Lowercase letters, digits and `-`, at most 63 characters. |
| `system` | slug | all | Required. |
| `description` | string | all | One or two sentences. Shown in the docs. |
| `owner` | reference | not teams | A team record. Required by `owner-required` for most kinds. |
| `tier` | integer 1-4 | not teams | 1 is customer-facing and revenue-critical, 4 is best effort. |
| `data_classification` | enum | not teams | `public`, `internal`, `confidential` or `restricted`. |
| `environments` | list of slugs | not teams | For example `[staging, production]`. |
| `depends_on` | list of edges | not teams | See [Edges](#edges). |
| `runtime` | mapping | not teams or externals | See [Runtime hints](#runtime-hints-for-drift). |
| `links` | mapping of slug to URL | all | `runbook` is checked by `runbook-for-tier`. Others are free-form (`dashboard`, `repo`, `docs`, `status`, ...). Values must start with `http://`, `https://` or `mailto:`. |
| `tags` | list of slugs | all | Free-form. |
| `contacts` | mapping | teams only | `chat`, `email`, `oncall` (the paging schedule or escalation policy). |
| `vendor` | string | externals only | The company that provides it. |

Unknown fields are errors, so a typo such as `ownr:` fails validation instead of being
ignored.

## Kinds

| Kind | Use for |
|---|---|
| `service` | Anything that runs your code: APIs, workers, cron jobs. |
| `database` | Relational and document databases. |
| `cache` | Redis, Memcached and similar. Losing it is survivable but noticeable. |
| `queue` | Queues, topics and streams. |
| `bucket` | Object storage. |
| `cluster` | Shared compute such as a Kubernetes cluster. Services point at it with `runs_on`. |
| `pipeline` | Delivery pipelines. They point at what they release with `deploys`. |
| `external` | Something a vendor runs: payment provider, email API, carrier. |
| `team` | An owning team. Teams are not graph nodes; they are linked with `owner`. |

## Edges

`depends_on` lists what this component needs. Edges point from the dependent to the
dependency.

```yaml
depends_on:
  - target: payments/payments-api
    type: calls
    description: Authorise the card before creating the order.   # optional
```

| Type | Meaning | Sync? | Allowed targets (default) |
|---|---|---|---|
| `calls` | Request/response, such as HTTP or gRPC | yes | service, external |
| `reads` | Reads data | yes | database, bucket, cache, queue, external |
| `writes` | Writes data | yes | database, bucket, cache, queue, external |
| `publishes` | Sends messages | no | queue, external |
| `consumes` | Receives messages | no | queue, external |
| `runs_on` | Runs on shared infrastructure | no* | cluster |
| `deploys` | Releases the target | no | service, cluster, data stores |

\* `runs_on` is not a request path, but losing the cluster takes the workload down, so
`impact` and `deps` follow it by default. They do not follow `deploys` unless you pass
`--edge-type deploys`.

A component that both reads and writes the same store lists two edges. Listing the same
edge twice is a `duplicate-edge` warning.

Why typed edges and not a plain list? Different questions need different edges: cycle checks
only care about synchronous edges, data classification only flows through `reads` and
`consumes`, and blast radius should not include delivery edges. See
[ADR 0001](adr/0001-one-file-per-component-typed-edges.md).

## References

`owner` and `depends_on[].target` accept:

- `system/name`: exact.
- `name`: the component with that name in the same system if there is one, otherwise the
  only component with that name anywhere. If several systems have it, validation fails with
  `ambiguous reference` and lists the full IDs to choose from.

The same rules apply to component arguments on the command line (`cmdb impact payments-db`).

## Runtime hints for drift

`runtime` tells `cmdb drift` where to find the live object.

```yaml
runtime:
  kubernetes:
    cluster: k8s-main          # optional; matched against `cmdb drift --cluster`
    namespace: payments        # required
    kind: Deployment           # required: Deployment, StatefulSet, DaemonSet or CronJob
    name: payments-api         # optional; defaults to the component name
    container: payments-api    # optional; defaults to the first container
    replicas: 3                # optional; compared with spec.replicas
    image: registry.acme-shop.example/payments/payments-api   # optional; no tag or digest
  terraform:
    address: module.payments.aws_rds_cluster.payments          # required
    attributes:                # optional; each value is compared with the state as a string
      engine_version: "16.2"
      storage_encrypted: true
      tags.cost-center: shop   # dotted paths reach into maps and lists
```

Image comparison normalises both sides (`nginx:1.27` becomes `docker.io/library/nginx`) and
ignores tags and digests, so a routine release is not drift but pulling from the wrong
registry is.

If a declared workload is not found in its namespace but exactly one undeclared workload
with the same kind and name exists in another namespace, it is reported as a `namespace`
mismatch, not as one missing and one unmanaged object.

Terraform resources count as unmanaged only if their type is in `drift.terraform_types`
(databases, caches, buckets, queues, topics, clusters by default), so IAM policies and
security groups don't flood the report. Data sources are ignored.

## Rules

Always on (cannot be configured): valid YAML with one mapping per file and no duplicate keys,
the JSON Schema, `file-location`, `duplicate-id`, `reference` (targets and owners resolve,
owners are teams, no self-dependencies), and `duplicate-edge` (warning).

Configurable rules, with their default severity and options:

| Rule | Default | Options | Fails when |
|---|---|---|---|
| `owner-required` | error | `kinds` | A listed kind has no `owner`. |
| `tier-required` | warning | `kinds` | A listed kind has no `tier`. |
| `classification-required` | error | `kinds` | A listed kind has no `data_classification`. |
| `oncall-for-tier` | error | `max_tier: 1` | A component at tier ≤ `max_tier` has no owner, or its owner has no `contacts.oncall`. |
| `runbook-for-tier` | error | `max_tier: 1`, `kinds` | A listed kind at tier ≤ `max_tier` has no `links.runbook`. |
| `acyclic` | error | `edge_types: [calls, reads, writes]` | There is a cycle using only these edge types. One cycle is reported per strongly connected component, as the shortest loop through its first member. |
| `edge-target-kind` | error | `allowed: {type: [kinds]}` | An edge points at a kind not allowed for its type. Overrides merge per edge type. |
| `tier-inversion` | warning | `edge_types: [calls, reads, writes]` | A component depends on a component with a higher (less critical) tier number. |
| `classification-flow` | warning | `edge_types: [reads, consumes]` | A component reads data classified above its own classification. |
| `environment-coverage` | warning | `edge_types: [calls, reads, writes]` | A dependency is missing from an environment the dependent runs in. Externals and components without `environments` are skipped. |

`cmdb validate --strict` treats warnings as errors.

## Configuration

`cmdb.config.yaml` is found in the current directory or the nearest parent, or given with
`--config`. Paths are relative to the config file. Every key is optional.

```yaml
inventory: inventory

rules:
  owner-required: error                         # a severity on its own...
  runbook-for-tier: { severity: error, max_tier: 2 }   # ...or severity plus options
  environment-coverage: off
  edge-target-kind:
    allowed:
      calls: [service, external, database]      # only `calls` changes; other types keep defaults

docs:
  out: site
  title: Service catalog
  diagram_edge_types: [calls, reads, writes, publishes, consumes]

drift:
  ignore_namespaces: [kube-system, kube-public, kube-node-lease]
  workload_kinds: [Deployment, StatefulSet, DaemonSet, CronJob]
  terraform_types: [aws_db_instance, aws_s3_bucket, aws_sqs_queue]   # replaces the default list
```

Unknown keys, rules and options are errors, so typos in the configuration are caught too.
