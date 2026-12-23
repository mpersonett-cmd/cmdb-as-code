# ADR 0001: One file per component, with typed dependency edges

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

The inventory has to be edited by many teams, reviewed in pull requests, and read by tools
that answer operational questions ("what breaks if this goes down?", "who do we page?",
"does production match what we wrote down?"). Two shape decisions drive almost everything
else: how records are split into files, and how relationships between components are
modelled.

### File layout options

1. **One big file** for the whole estate.
2. **One file per system**, listing all of that system's components.
3. **One file per component** at `inventory/<system>/<component>.yaml`.

### Relationship options

1. **Untyped list**: `depends_on: [a, b, c]`.
2. **Typed edges**: `depends_on: [{target: a, type: calls}, ...]` with a fixed vocabulary.
3. **Free-form labels** on edges.

## Decision

**One YAML file per component**, at a path that must match its `system` and `name`, and
**typed edges** from a closed set: `calls`, `reads`, `writes`, `publishes`, `consumes`,
`deploys`, `runs_on`.

## Reasons

### One file per component

- **Ownership maps onto the file system.** `CODEOWNERS` can give each system directory to
  its team, and a pull request that touches `payments/` asks the payments team for review
  automatically.
- **Small, focused diffs.** Changing one database is a change to one short file. Per-system
  files grow to hundreds of lines and produce merge conflicts whenever two people touch the
  same system on the same day.
- **Stable history.** `git log inventory/payments/payments-db.yaml` is the full history of
  that component. In a shared file you need `git log -L` and patience.
- **Errors point somewhere useful.** A validation error is `file:line`, and the file is the
  component.
- **Path equals identity.** Because the path must match `system/name`, a file cannot
  silently claim to be a different component, and renaming a component is a visible
  `git mv`.

The cost is more files and some repetition (`system:` appears in every file). We accept the
repetition because it makes each file self-describing when read alone, for example in a
code review or a search result.

### Typed edges

Different questions need different subsets of the graph:

| Question | Edges that matter |
|---|---|
| Is there a synchronous dependency cycle? | `calls`, `reads`, `writes` |
| What does a cluster outage take down? | everything plus `runs_on` |
| Does restricted data flow into a less protected service? | `reads`, `consumes` |
| Which services does this pipeline release? | `deploys` |

With an untyped list, every one of these questions either over-reports (an async loop
through a queue looks like a deadly cycle) or needs per-question exceptions. Typed edges
also let validation catch modelling mistakes: `publishes` to a database or `runs_on` a
service is almost certainly wrong (`edge-target-kind`).

Free-form labels were rejected because tools cannot reason about them, and every team would
invent its own vocabulary. The closed set is small enough to learn in one sitting. Adding a
type later is a minor schema change.

### Direction

Edges point from the dependent to the dependency (`checkout-api -> payments-api`). That is
how engineers describe their own service ("we call payments"), so each team records its own
outbound dependencies in its own files, and reviews stay inside the owning team. Blast
radius walks the edges backwards.

## Consequences

- Validation must check the whole tree, not single files, because references cross files.
  `cmdb validate` loads everything, then resolves references, then runs rules.
- Bare names (`target: payments-db`) are convenient but can become ambiguous when another
  system adds a component with the same name. Resolution prefers the same system, then a
  unique global name, and fails loudly when it is ambiguous. Cross-system references can
  always be written in full (`payments/payments-db`).
- The publisher of a queue and its consumers are linked only through the queue. `impact` on
  a publisher does not list the consumers. This matches how failures propagate in practice
  (a queue buffers), but it means "who consumes my events?" is answered with
  `cmdb impact <queue>`, not `cmdb impact <publisher>`.
- Teams are records but not graph nodes. Ownership is an attribute (`owner`), not an edge,
  so team changes never alter the dependency graph.
