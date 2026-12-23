"""Load an inventory directory: parse YAML, validate against the schema, resolve references."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from .model import Component, Edge, Inventory, Issue, Severity

YAML_SUFFIXES = (".yaml", ".yml")

PathPart = str | int


@cache
def schema_text() -> str:
    """The component JSON Schema bundled with the package, as written."""
    return (
        resources.files("cmdb_as_code")
        .joinpath("schema/component.schema.json")
        .read_text(encoding="utf-8")
    )


@cache
def load_schema() -> dict[str, Any]:
    """Return the component JSON Schema bundled with the package."""
    schema: dict[str, Any] = json.loads(schema_text())
    return schema


@cache
def _validator() -> jsonschema.protocols.Validator:
    schema = load_schema()
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    validator: jsonschema.protocols.Validator = cls(
        schema, format_checker=jsonschema.FormatChecker()
    )
    return validator


def format_path(parts: Sequence[PathPart]) -> str:
    """Render ('depends_on', 1, 'target') as 'depends_on[1].target'."""
    out = ""
    for part in parts:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


def node_line(node: Any, parts: Sequence[PathPart]) -> int:
    """Best-effort 1-based line number of the deepest node along ``parts``."""
    if node is None:
        return 0
    line: int = node.start_mark.line + 1
    current = node
    for part in parts:
        nxt = None
        if isinstance(current, yaml.MappingNode) and isinstance(part, str):
            for key_node, value_node in current.value:
                if key_node.value == part:
                    line = key_node.start_mark.line + 1
                    nxt = value_node
                    break
        elif (
            isinstance(current, yaml.SequenceNode)
            and isinstance(part, int)
            and 0 <= part < len(current.value)
        ):
            nxt = current.value[part]
            line = nxt.start_mark.line + 1
        if nxt is None:
            break
        current = nxt
    return line


def _duplicate_keys(node: Any, path: tuple[PathPart, ...] = ()) -> Iterator[tuple[Any, str]]:
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key_node, value_node in node.value:
            key = str(key_node.value)
            if key in seen:
                yield key_node, format_path((*path, key))
            seen.add(key)
            yield from _duplicate_keys(value_node, (*path, key))
    elif isinstance(node, yaml.SequenceNode):
        for i, item in enumerate(node.value):
            yield from _duplicate_keys(item, (*path, i))


@dataclass
class LoadResult:
    inventory: Inventory
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is Severity.WARNING]


def iter_record_files(root: Path) -> list[Path]:
    """All YAML files under ``root`` in a stable order, skipping hidden paths."""
    if root.is_file():
        return [root]
    files = [
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix in YAML_SUFFIXES
        and not any(part.startswith(".") for part in p.relative_to(root).parts)
    ]
    return sorted(files, key=lambda p: p.relative_to(root).as_posix())


def display_path(path: Path) -> str:
    """Path relative to the current directory when possible, for messages."""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def issue_at(
    component: Component,
    parts: Sequence[PathPart],
    rule: str,
    severity: Severity,
    message: str,
) -> Issue:
    """Build an Issue pointing at ``parts`` inside a component's file."""
    return Issue(
        file=display_path(component.file),
        line=node_line(component.node, parts),
        severity=severity,
        rule=rule,
        path=format_path(parts),
        message=message,
    )


def _parse_file(path: Path, issues: list[Issue]) -> tuple[dict[str, Any], Any] | None:
    shown = display_path(path)
    try:
        text = path.read_text(encoding="utf-8")
        nodes = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        docs = list(yaml.safe_load_all(text))
    except (OSError, UnicodeDecodeError) as exc:
        issues.append(Issue(shown, 0, Severity.ERROR, "yaml", "", f"cannot read file: {exc}"))
        return None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else 0
        problem = getattr(exc, "problem", None) or str(exc)
        issues.append(Issue(shown, line, Severity.ERROR, "yaml", "", f"invalid YAML: {problem}"))
        return None
    if len(docs) != 1:
        issues.append(
            Issue(
                shown,
                1,
                Severity.ERROR,
                "yaml",
                "",
                f"expected exactly one YAML document, found {len(docs)}",
            )
        )
        return None
    data, node = docs[0], nodes[0]
    if not isinstance(data, dict):
        issues.append(
            Issue(shown, 1, Severity.ERROR, "yaml", "", "a record must be a YAML mapping")
        )
        return None
    for key_node, key_path in _duplicate_keys(node):
        issues.append(
            Issue(
                shown,
                key_node.start_mark.line + 1,
                Severity.ERROR,
                "yaml",
                key_path,
                "duplicate key (the last value would silently win)",
            )
        )
    return data, node


def _schema_issues(path: Path, data: dict[str, Any], node: Any) -> list[Issue]:
    shown = display_path(path)
    out = []
    errors = sorted(_validator().iter_errors(data), key=lambda e: list(map(str, e.absolute_path)))
    for err in errors:
        parts = list(err.absolute_path)
        out.append(
            Issue(
                file=shown,
                line=node_line(node, parts),
                severity=Severity.ERROR,
                rule="schema",
                path=format_path(parts),
                message=_schema_message(err),
            )
        )
    return out


def _schema_message(err: jsonschema.ValidationError) -> str:
    if err.validator == "additionalProperties":
        return str(err.message).replace("Additional properties are not allowed", "unknown field(s)")
    if err.validator == "not" and isinstance(err.validator_value, dict):
        fields = [
            sub["required"][0]
            for sub in err.validator_value.get("anyOf", [err.validator_value])
            if isinstance(sub, dict) and "required" in sub
        ]
        present = [f for f in fields if isinstance(err.instance, dict) and f in err.instance]
        kind = err.instance.get("kind") if isinstance(err.instance, dict) else None
        if present:
            return f"field(s) {', '.join(present)} not allowed on a '{kind}' record"
    return str(err.message)


def resolve_reference(
    ref: str, from_system: str, components: dict[str, Component], by_name: dict[str, list[str]]
) -> tuple[str | None, str | None]:
    """Resolve ``ref`` to a component id.

    ``system/name`` is exact. A bare ``name`` resolves to the same system first, then to a
    name that is unique across the inventory. Returns ``(id, None)`` or ``(None, reason)``.
    """
    if "/" in ref:
        return (ref, None) if ref in components else (None, f"unknown component '{ref}'")
    local = f"{from_system}/{ref}"
    if local in components:
        return local, None
    candidates = by_name.get(ref, [])
    if len(candidates) == 1:
        return candidates[0], None
    if not candidates:
        return None, f"unknown component '{ref}'"
    return None, f"ambiguous reference '{ref}': use one of {', '.join(sorted(candidates))}"


def load_inventory(root: Path) -> LoadResult:
    """Load every record under ``root``. Invalid records are reported and left out."""
    root = Path(root)
    issues: list[Issue] = []
    if not root.exists():
        issues.append(Issue(root.as_posix(), 0, Severity.ERROR, "yaml", "", "path does not exist"))
        return LoadResult(Inventory(root, {}, [], {}), issues)

    components: dict[str, Component] = {}
    inventory_root = root if root.is_dir() else root.parent
    for path in iter_record_files(root):
        parsed = _parse_file(path, issues)
        if parsed is None:
            continue
        data, node = parsed
        schema_issues = _schema_issues(path, data, node)
        if schema_issues:
            issues.extend(schema_issues)
            continue
        component = Component.from_record(data, path, node)
        expected = Path(component.system) / f"{component.name}{path.suffix}"
        rel = path.relative_to(inventory_root) if root.is_dir() else None
        if rel is not None and rel != expected:
            issues.append(
                issue_at(
                    component,
                    [],
                    "file-location",
                    Severity.ERROR,
                    f"record '{component.id}' must live at {expected.as_posix()} "
                    f"(found {rel.as_posix()})",
                )
            )
        if component.id in components:
            other = display_path(components[component.id].file)
            issues.append(
                issue_at(
                    component,
                    ["name"],
                    "duplicate-id",
                    Severity.ERROR,
                    f"'{component.id}' is already defined in {other}",
                )
            )
            continue
        components[component.id] = component

    if root.is_file():
        # A single record: YAML and schema checks only; references need the whole tree.
        return LoadResult(Inventory(inventory_root, components, [], {}), sorted(issues))

    by_name: dict[str, list[str]] = {}
    for cid, comp in components.items():
        by_name.setdefault(comp.name, []).append(cid)

    edges: list[Edge] = []
    owners: dict[str, str] = {}
    for cid in sorted(components):
        comp = components[cid]
        if comp.owner is not None:
            team_id, reason = resolve_reference(comp.owner, comp.system, components, by_name)
            if team_id is None:
                reason = str(reason).replace("unknown component", "unknown team")
                issues.append(issue_at(comp, ["owner"], "reference", Severity.ERROR, reason))
            elif not components[team_id].is_team:
                issues.append(
                    issue_at(
                        comp,
                        ["owner"],
                        "reference",
                        Severity.ERROR,
                        f"owner '{comp.owner}' is a {components[team_id].kind}, not a team",
                    )
                )
            else:
                owners[cid] = team_id
        seen: set[tuple[str, str]] = set()
        for dep in comp.depends_on:
            target, reason = resolve_reference(dep.target, comp.system, components, by_name)
            parts: list[PathPart] = ["depends_on", dep.index, "target"]
            if target is None:
                issues.append(issue_at(comp, parts, "reference", Severity.ERROR, f"{reason}"))
                continue
            if components[target].is_team:
                issues.append(
                    issue_at(
                        comp,
                        parts,
                        "reference",
                        Severity.ERROR,
                        f"'{dep.target}' is a team; use 'owner' to link teams",
                    )
                )
                continue
            if target == cid:
                issues.append(
                    issue_at(
                        comp,
                        parts,
                        "reference",
                        Severity.ERROR,
                        "a component cannot depend on itself",
                    )
                )
                continue
            if (target, dep.type) in seen:
                issues.append(
                    issue_at(
                        comp,
                        ["depends_on", dep.index],
                        "duplicate-edge",
                        Severity.WARNING,
                        f"'{dep.type}' edge to '{target}' is listed more than once",
                    )
                )
                continue
            seen.add((target, dep.type))
            edges.append(Edge(cid, target, dep.type, dep.description, dep.index))

    inventory = Inventory(
        root=inventory_root, components=components, edges=sorted(edges), owners=owners
    )
    return LoadResult(inventory, sorted(issues))
