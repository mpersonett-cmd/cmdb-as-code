"""The ``cmdb`` command line.

Exit codes: 0 = OK, 1 = findings (validation errors, drift, stale docs), 2 = usage or input error.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .analysis import ComponentNotFound, Traversal, dependencies, find_component, impact, summary
from .config import Config, ConfigError, load_config
from .docs import compare_site, render_site, write_site
from .drift import Category, DriftInputError, DriftReport, detect_drift
from .loader import LoadResult, display_path, schema_text
from .model import EDGE_TYPES, Inventory
from .render import render_dot, render_json, render_mermaid, select
from .rules import validate

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2


class UsageError(Exception):
    """A problem with arguments or inputs; printed without a traceback, exit code 2."""


# --------------------------------------------------------------------------- helpers


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _table(rows: list[list[str]], indent: str = "  ") -> list[str]:
    if not rows:
        return []
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    out = []
    for row in rows:
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])] + [row[-1]]
        out.append((indent + "  ".join(cells)).rstrip())
    return out


def _load_config(args: argparse.Namespace) -> Config:
    explicit = Path(args.config) if args.config else None
    return load_config(explicit)


def _inventory_path(args: argparse.Namespace, config: Config) -> Path:
    given = getattr(args, "inventory", None)
    return Path(given) if given else config.inventory


def _load_valid(args: argparse.Namespace, config: Config) -> Inventory:
    """Load and validate; refuse to analyse an inventory with errors."""
    path = _inventory_path(args, config)
    if not path.exists():
        raise UsageError(
            f"inventory not found: {display_path(path)} (use --inventory or set it in the config)"
        )
    result = validate(path, config)
    if result.errors:
        for issue in result.errors[:10]:
            print(issue.format(), file=sys.stderr)
        more = len(result.errors) - 10
        if more > 0:
            print(f"... and {more} more", file=sys.stderr)
        raise UsageError(
            f"the inventory has {len(result.errors)} error(s); fix them first "
            f"(cmdb validate {display_path(path)})"
        )
    return result.inventory


def _edge_types(args: argparse.Namespace) -> list[str] | None:
    types: list[str] | None = getattr(args, "edge_type", None)
    return types or None


# --------------------------------------------------------------------------- commands


def cmd_validate(args: argparse.Namespace, out: TextIO) -> int:
    config = _load_config(args)
    path = Path(args.path) if args.path else config.inventory
    if not path.exists():
        raise UsageError(f"path not found: {path}")
    result: LoadResult = validate(path, config)
    failed = bool(result.errors) or (args.strict and bool(result.warnings))
    if args.format == "json":
        payload = {
            "path": display_path(path),
            "components": len(result.inventory.components),
            "ok": not failed,
            "errors": [i.to_dict() for i in result.errors],
            "warnings": [i.to_dict() for i in result.warnings],
        }
        out.write(json.dumps(payload, indent=2) + "\n")
    else:
        for issue in result.issues:
            out.write(issue.format() + "\n")
        status = "FAILED" if failed else "OK"
        records = _plural(len(result.inventory.components), "valid record")
        out.write(
            f"{status}: {records} in {display_path(path)}, "
            f"{len(result.errors)} error(s), {len(result.warnings)} warning(s)\n"
        )
    return EXIT_FINDINGS if failed else EXIT_OK


def cmd_graph(args: argparse.Namespace, out: TextIO) -> int:
    config = _load_config(args)
    inventory = _load_valid(args, config)
    if args.system and args.system not in inventory.systems():
        raise UsageError(
            f"unknown system '{args.system}' (known: {', '.join(inventory.systems())})"
        )
    view = select(inventory, system=args.system, edge_types=_edge_types(args))
    if args.format == "mermaid":
        out.write(render_mermaid(view))
    elif args.format == "dot":
        out.write(render_dot(view))
    else:
        out.write(render_json(view, inventory))
    return EXIT_OK


def _describe(inventory: Inventory, traversal: Traversal) -> str:
    root = traversal.root
    bits = [root.kind]
    if root.tier is not None:
        bits.append(f"tier {root.tier}")
    bits.append(f"owner {inventory.owner_name(root.id)}")
    return f"{root.id} ({', '.join(bits)})"


def _print_traversal(inventory: Inventory, traversal: Traversal, out: TextIO) -> None:
    n = len(traversal.affected)
    direct = len(traversal.direct)
    if traversal.direction == "impact":
        out.write(f"Blast radius of {_describe(inventory, traversal)}\n")
        verb = "depends on it" if n == 1 else "depend on it"
        noun = "component" if n == 1 else "components"
        summary_line = f"{n} {noun} {verb}: {direct} direct, {n - direct} transitive."
    else:
        out.write(f"Dependencies of {_describe(inventory, traversal)}\n")
        summary_line = f"It depends on {n} component(s): {direct} direct, {n - direct} transitive."
    out.write(f"Edge types: {', '.join(traversal.edge_types)}\n\n{summary_line}\n")
    if not traversal.affected:
        return
    for tier, items in traversal.by_tier():
        heading = f"Tier {tier}" if tier is not None else "Untiered"
        out.write(f"\n{heading} ({len(items)})\n")
        rows = []
        for item in items:
            reach = item.reach
            if reach.hops == 1:
                how = f"direct, {reach.edge_type}"
            else:
                middle = " -> ".join(reach.path[1:-1])
                how = f"{reach.hops} hops via {middle}"
            rows.append([item.component.id, item.component.kind, item.owner, how])
        for line in _table(rows):
            out.write(line + "\n")
    if traversal.direction == "impact" and traversal.owners:
        out.write("\nOwners to notify\n")
        rows = []
        for owner in traversal.owners:
            tier_label = f"tier {owner.highest_tier}" if owner.highest_tier else "untiered"
            count = len(owner.components)
            rows.append(
                [
                    owner.team,
                    owner.chat or "-",
                    f"page: {owner.oncall}" if owner.oncall else "no on-call",
                    tier_label,
                    _plural(count, "component"),
                ]
            )
        for line in _table(rows):
            out.write(line + "\n")


def _cmd_traverse(args: argparse.Namespace, out: TextIO, direction: str) -> int:
    config = _load_config(args)
    inventory = _load_valid(args, config)
    try:
        component = find_component(inventory, args.component)
        fn = impact if direction == "impact" else dependencies
        traversal = fn(inventory, component, _edge_types(args))
    except ComponentNotFound as exc:
        raise UsageError(str(exc)) from exc
    if args.format == "json":
        out.write(json.dumps(traversal.to_dict(inventory), indent=2) + "\n")
    else:
        _print_traversal(inventory, traversal, out)
    return EXIT_OK


def cmd_impact(args: argparse.Namespace, out: TextIO) -> int:
    return _cmd_traverse(args, out, "impact")


def cmd_deps(args: argparse.Namespace, out: TextIO) -> int:
    return _cmd_traverse(args, out, "deps")


def cmd_docs(args: argparse.Namespace, out: TextIO) -> int:
    config = _load_config(args)
    inventory = _load_valid(args, config)
    target = Path(args.out) if args.out else config.docs_out
    pages = render_site(inventory, config.docs_title, config.docs_diagram_edge_types)
    if args.check:
        diff = compare_site(pages, target)
        if diff.clean:
            out.write(f"OK: {len(pages)} pages in {display_path(target)} are up to date\n")
            return EXIT_OK
        for name in diff.changed:
            out.write(f"out of date: {display_path(target / name)}\n")
        for name in diff.missing:
            out.write(f"missing:     {display_path(target / name)}\n")
        for name in diff.stale:
            out.write(f"stale:       {display_path(target / name)}\n")
        out.write(f"Docs are out of date. Run: cmdb docs --out {display_path(target)}\n")
        return EXIT_FINDINGS
    written = write_site(pages, target)
    out.write(f"Wrote {len(written)} pages to {display_path(target)}\n")
    return EXIT_OK


def _print_drift(report: DriftReport, out: TextIO) -> None:
    for source, checked in report.checked.items():
        out.write(
            f"{source}: {report.inputs[source]} "
            f"({checked['declared']} declared, {checked['live']} live in scope)\n"
        )
    for source in report.checked:
        findings = [f for f in report.findings if f.source == source]
        out.write(f"\n{source.upper()} ({_plural(len(findings), 'finding')})\n")
        rows = [
            [
                f.category.value.upper(),
                f.object,
                f.component or "(not in inventory)",
                f.message if f.category is Category.MISMATCH else "",
            ]
            for f in findings
        ]
        if not rows:
            out.write("  no drift\n")
        for line in _table(rows):
            out.write(line + "\n")
    counts = report.counts()
    out.write(
        f"\nSummary: {counts['missing']} missing, {counts['mismatch']} mismatched, "
        f"{counts['unmanaged']} unmanaged\n"
    )


def cmd_drift(args: argparse.Namespace, out: TextIO) -> int:
    if not args.kubernetes and not args.terraform:
        raise UsageError("give at least one of --kubernetes FILE or --terraform FILE")
    config = _load_config(args)
    inventory = _load_valid(args, config)
    try:
        report = detect_drift(
            inventory,
            config.drift,
            kubernetes=Path(args.kubernetes) if args.kubernetes else None,
            terraform=Path(args.terraform) if args.terraform else None,
            cluster=args.cluster,
        )
    except DriftInputError as exc:
        raise UsageError(str(exc)) from exc
    if args.format == "json":
        out.write(json.dumps(report.to_dict(), indent=2) + "\n")
    else:
        _print_drift(report, out)
    fail_on = {Category(c) for c in args.fail_on.split(",") if c} if args.fail_on else set()
    return EXIT_FINDINGS if report.has_drift(fail_on) else EXIT_OK


def _print_report(data: dict[str, Any], out: TextIO) -> None:
    out.write(
        f"{data['components']} components, {data['systems']} systems, "
        f"{data['teams']} teams, {data['edges']} dependencies\n"
    )
    sections = [
        ("By system", "by_system"),
        ("By kind", "by_kind"),
        ("By owner", "by_owner"),
        ("By tier", "by_tier"),
        ("By data classification", "by_data_classification"),
    ]
    for title, key in sections:
        out.write(f"\n{title}\n")
        for line in _table([[k, str(v)] for k, v in data[key].items()]):
            out.write(line + "\n")
    out.write("\nLargest blast radius (transitive dependents)\n")
    for line in _table([[d["id"], str(d["dependents"])] for d in data["largest_blast_radius"]]):
        out.write(line + "\n")
    out.write("\nGaps\n")
    for key, items in data["gaps"].items():
        label = key.replace("_", " ")
        out.write(f"  {label}: {len(items)}\n")
        for item in items:
            out.write(f"    - {item}\n")


def cmd_report(args: argparse.Namespace, out: TextIO) -> int:
    config = _load_config(args)
    inventory = _load_valid(args, config)
    data = summary(inventory)
    if args.format == "json":
        out.write(json.dumps(data, indent=2) + "\n")
    else:
        _print_report(data, out)
    return EXIT_OK


def cmd_schema(args: argparse.Namespace, out: TextIO) -> int:
    out.write(schema_text())
    return EXIT_OK


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cmdb",
        description="CMDB as code: validate, graph and drift-check a YAML inventory.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config",
        metavar="FILE",
        help="config file (default: cmdb.config.yaml in the current directory or a parent)",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def with_inventory(p: argparse.ArgumentParser) -> None:
        p.add_argument("-i", "--inventory", metavar="DIR", help="inventory directory")

    def with_edge_types(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--edge-type",
            action="append",
            choices=EDGE_TYPES,
            metavar="TYPE",
            help=f"only follow these edge types (repeatable; one of {', '.join(EDGE_TYPES)})",
        )

    p = sub.add_parser("validate", help="check records against the schema and rules")
    p.add_argument(
        "path",
        nargs="?",
        help="inventory directory, or one record file (YAML and schema checks only)",
    )
    p.add_argument("--format", choices=["text", "json"], default="text")
    p.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("graph", help="print the dependency graph")
    with_inventory(p)
    with_edge_types(p)
    p.add_argument("--system", help="only this system and its direct neighbours")
    p.add_argument("--format", choices=["mermaid", "dot", "json"], default="mermaid")
    p.set_defaults(func=cmd_graph)

    for name, helptext, func in (
        ("impact", "blast radius: everything that depends on a component", cmd_impact),
        ("deps", "everything a component depends on", cmd_deps),
    ):
        p = sub.add_parser(name, help=helptext)
        with_inventory(p)
        with_edge_types(p)
        p.add_argument("component", help="component as 'name' or 'system/name'")
        p.add_argument("--format", choices=["text", "json"], default="text")
        p.set_defaults(func=func)

    p = sub.add_parser("docs", help="generate Markdown docs (one page per system)")
    with_inventory(p)
    p.add_argument("--out", metavar="DIR", help="output directory (default from config)")
    p.add_argument(
        "--check", action="store_true", help="fail if the docs in --out are not up to date"
    )
    p.set_defaults(func=cmd_docs)

    p = sub.add_parser("drift", help="compare the inventory with exported live state")
    with_inventory(p)
    p.add_argument("--kubernetes", metavar="FILE", help="output of kubectl get ... -A -o json")
    p.add_argument(
        "--terraform", metavar="FILE", help="terraform state pull or terraform show -json output"
    )
    p.add_argument("--cluster", help="only check components whose kubernetes.cluster matches")
    p.add_argument("--format", choices=["text", "json"], default="text")
    p.add_argument(
        "--fail-on",
        default="missing,mismatch,unmanaged",
        metavar="LIST",
        help="comma-separated categories that cause exit 1 (default: all; '' never fails)",
    )
    p.set_defaults(func=cmd_drift)

    p = sub.add_parser("report", help="summary statistics and gaps")
    with_inventory(p)
    p.add_argument("--format", choices=["text", "json"], default="text")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("schema", help="print the record JSON Schema")
    p.set_defaults(func=cmd_schema)
    return parser


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    try:
        if args.command == "drift" and args.fail_on:
            bad = [c for c in args.fail_on.split(",") if c and c not in {x.value for x in Category}]
            if bad:
                raise UsageError(f"--fail-on: unknown categories {', '.join(bad)}")
        code: int = args.func(args, stream)
    except (UsageError, ConfigError) as exc:
        print(f"cmdb: error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except BrokenPipeError:  # e.g. `cmdb graph | head`
        return EXIT_OK
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
