"""Semantic rules that run after schema validation and reference resolution.

Each rule is configurable in ``cmdb.config.yaml`` (severity ``error``/``warning``/``off`` plus
rule-specific options). Defaults live in :data:`cmdb_as_code.config.DEFAULT_RULES`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config
from .graph import build_graph
from .loader import LoadResult, issue_at, load_inventory
from .model import CLASSIFICATIONS, Inventory, Issue, Severity, classification_rank

RuleFn = Callable[[Inventory, dict[str, Any], Severity], Iterator[Issue]]


@dataclass(frozen=True)
class Rule:
    id: str
    summary: str
    check: RuleFn


def _owner_required(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for comp in inv.sorted_components():
        if comp.kind in opts["kinds"] and comp.owner is None:
            yield issue_at(comp, [], "owner-required", sev, f"a {comp.kind} must have an owner")


def _tier_required(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for comp in inv.sorted_components():
        if comp.kind in opts["kinds"] and comp.tier is None:
            yield issue_at(comp, [], "tier-required", sev, f"a {comp.kind} should declare a tier")


def _classification_required(
    inv: Inventory, opts: dict[str, Any], sev: Severity
) -> Iterator[Issue]:
    for comp in inv.sorted_components():
        if comp.kind in opts["kinds"] and comp.data_classification is None:
            yield issue_at(
                comp,
                [],
                "classification-required",
                sev,
                f"a {comp.kind} must declare data_classification ({', '.join(CLASSIFICATIONS)})",
            )


def _oncall_for_tier(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for comp in inv.sorted_components():
        if comp.tier is None or comp.tier > opts["max_tier"] or comp.is_team:
            continue
        team = inv.owner_of(comp.id)
        if team is None:
            yield issue_at(
                comp, ["tier"], "oncall-for-tier", sev, f"tier-{comp.tier} needs an owning team"
            )
        elif not team.contacts.get("oncall"):
            yield issue_at(
                comp,
                ["owner"],
                "oncall-for-tier",
                sev,
                f"tier-{comp.tier} component owned by '{team.name}', which has no contacts.oncall",
            )


def _runbook_for_tier(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for comp in inv.sorted_components():
        if comp.tier is None or comp.tier > opts["max_tier"] or comp.kind not in opts["kinds"]:
            continue
        if not comp.links.get("runbook"):
            yield issue_at(
                comp,
                ["links"] if comp.links else ["tier"],
                "runbook-for-tier",
                sev,
                f"tier-{comp.tier} {comp.kind} needs links.runbook",
            )


def _acyclic(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    types = set(opts["edge_types"])
    graph = build_graph(inv)
    for cycle in graph.find_cycles(types):
        first, second = cycle[0], cycle[1]
        edge = next(e for e in graph.out_edges(first, types) if e.target == second)
        yield issue_at(
            inv.components[first],
            ["depends_on", edge.index],
            "acyclic",
            sev,
            f"dependency cycle over {'/'.join(sorted(types))} edges: {' -> '.join(cycle)}",
        )


def _edge_target_kind(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    allowed: dict[str, list[str]] = opts["allowed"]
    for edge in inv.edges:
        target = inv.components[edge.target]
        kinds = allowed.get(edge.type)
        if kinds is not None and target.kind not in kinds:
            yield issue_at(
                inv.components[edge.source],
                ["depends_on", edge.index, "type"],
                "edge-target-kind",
                sev,
                f"'{edge.type}' cannot target a {target.kind} ('{edge.target}'); "
                f"allowed: {', '.join(kinds)}",
            )


def _tier_inversion(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for edge in inv.edges:
        if edge.type not in opts["edge_types"]:
            continue
        src, dst = inv.components[edge.source], inv.components[edge.target]
        if src.tier is not None and dst.tier is not None and dst.tier > src.tier:
            yield issue_at(
                src,
                ["depends_on", edge.index],
                "tier-inversion",
                sev,
                f"tier-{src.tier} component {edge.type} tier-{dst.tier} '{dst.id}'; "
                "it can be no more reliable than its weakest hard dependency",
            )


def _classification_flow(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for edge in inv.edges:
        if edge.type not in opts["edge_types"]:
            continue
        src, dst = inv.components[edge.source], inv.components[edge.target]
        if src.data_classification is None or dst.data_classification is None:
            continue
        if classification_rank(dst.data_classification) > classification_rank(
            src.data_classification
        ):
            yield issue_at(
                src,
                ["depends_on", edge.index],
                "classification-flow",
                sev,
                f"{src.data_classification} component {edge.type} "
                f"{dst.data_classification} data from '{dst.id}'; raise its classification "
                "or document why the data is not retained",
            )


def _environment_coverage(inv: Inventory, opts: dict[str, Any], sev: Severity) -> Iterator[Issue]:
    for edge in inv.edges:
        if edge.type not in opts["edge_types"]:
            continue
        src, dst = inv.components[edge.source], inv.components[edge.target]
        if not src.environments or not dst.environments or dst.kind == "external":
            continue
        missing = [env for env in src.environments if env not in dst.environments]
        if missing:
            yield issue_at(
                src,
                ["depends_on", edge.index],
                "environment-coverage",
                sev,
                f"'{dst.id}' is not declared in environment(s) {', '.join(missing)}",
            )


RULES: dict[str, Rule] = {
    r.id: r
    for r in (
        Rule("owner-required", "Listed kinds must have an owner.", _owner_required),
        Rule("tier-required", "Listed kinds should declare a tier.", _tier_required),
        Rule(
            "classification-required",
            "Listed kinds must declare data_classification.",
            _classification_required,
        ),
        Rule(
            "oncall-for-tier",
            "Components at or above max_tier must be owned by a team with contacts.oncall.",
            _oncall_for_tier,
        ),
        Rule(
            "runbook-for-tier",
            "Components at or above max_tier must have links.runbook.",
            _runbook_for_tier,
        ),
        Rule("acyclic", "No dependency cycles over the listed edge types.", _acyclic),
        Rule(
            "edge-target-kind",
            "Each edge type may only point at certain kinds.",
            _edge_target_kind,
        ),
        Rule(
            "tier-inversion",
            "A component should not hard-depend on a less critical tier.",
            _tier_inversion,
        ),
        Rule(
            "classification-flow",
            "A component should not read data classified above its own classification.",
            _classification_flow,
        ),
        Rule(
            "environment-coverage",
            "Dependencies should exist in every environment the dependent runs in.",
            _environment_coverage,
        ),
    )
}


def run_rules(inv: Inventory, config: Config) -> list[Issue]:
    issues: list[Issue] = []
    for rule_id, rule in RULES.items():
        setting = config.rule(rule_id)
        if setting.severity == "off":
            continue
        issues.extend(rule.check(inv, setting.options, Severity(setting.severity)))
    return issues


def validate(path: Path, config: Config) -> LoadResult:
    """Load ``path`` and run schema checks, reference checks and every enabled rule."""
    result = load_inventory(path)
    if path.is_file():
        return result
    result.issues = sorted({*result.issues, *run_rules(result.inventory, config)})
    return result
