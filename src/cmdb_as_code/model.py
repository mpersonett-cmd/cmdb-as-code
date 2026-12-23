"""Core data types: components, edges, issues and the loaded inventory."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

KINDS: tuple[str, ...] = (
    "service",
    "database",
    "queue",
    "bucket",
    "cache",
    "external",
    "team",
    "cluster",
    "pipeline",
)

EDGE_TYPES: tuple[str, ...] = (
    "calls",
    "reads",
    "writes",
    "publishes",
    "consumes",
    "deploys",
    "runs_on",
)

#: Edges that describe request/response or data access at run time.
RUNTIME_EDGE_TYPES: tuple[str, ...] = ("calls", "reads", "writes", "publishes", "consumes")

#: Edges followed by ``impact``/``deps`` by default: everything except delivery (``deploys``).
TRAVERSAL_EDGE_TYPES: tuple[str, ...] = (*RUNTIME_EDGE_TYPES, "runs_on")

#: Edges that a component needs to be up right now (as opposed to async or delivery edges).
SYNC_EDGE_TYPES: tuple[str, ...] = ("calls", "reads", "writes")

CLASSIFICATIONS: tuple[str, ...] = ("public", "internal", "confidential", "restricted")


def classification_rank(value: str | None) -> int:
    """Return a sortable rank for a data classification; unknown/None ranks lowest."""
    if value is None or value not in CLASSIFICATIONS:
        return -1
    return CLASSIFICATIONS.index(value)


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, order=True)
class Issue:
    """A validation finding tied to a file and a path inside it."""

    file: str
    line: int
    severity: Severity
    rule: str
    path: str
    message: str

    def format(self) -> str:
        where = f"{self.file}:{self.line}" if self.line else self.file
        path = f" {self.path}:" if self.path else ""
        return f"{where}: {self.severity.value} [{self.rule}]{path} {self.message}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "severity": self.severity.value,
            "rule": self.rule,
            "path": self.path,
            "message": self.message,
        }


@dataclass(frozen=True, order=True)
class Edge:
    """A typed, directed dependency: ``source`` depends on ``target``."""

    source: str
    target: str
    type: str
    description: str | None = field(default=None, compare=False)
    index: int = field(default=0, compare=False)
    """Position of the entry in the source component's ``depends_on`` list."""


@dataclass(frozen=True)
class DependencyRef:
    """A ``depends_on`` entry as written, before reference resolution."""

    target: str
    type: str
    description: str | None
    index: int


@dataclass
class Component:
    """One inventory record."""

    kind: str
    name: str
    system: str
    file: Path
    raw: dict[str, Any]
    owner: str | None = None
    tier: int | None = None
    data_classification: str | None = None
    description: str | None = None
    environments: tuple[str, ...] = ()
    depends_on: tuple[DependencyRef, ...] = ()
    runtime: dict[str, Any] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    tags: tuple[str, ...] = ()
    contacts: dict[str, str] = field(default_factory=dict)
    vendor: str | None = None
    node: Any = field(default=None, repr=False, compare=False)
    """The composed YAML node, used to map paths to line numbers."""

    @property
    def id(self) -> str:
        return f"{self.system}/{self.name}"

    @property
    def is_team(self) -> bool:
        return self.kind == "team"

    @classmethod
    def from_record(cls, data: dict[str, Any], file: Path, node: Any = None) -> Component:
        deps = tuple(
            DependencyRef(
                target=str(d["target"]),
                type=str(d["type"]),
                description=d.get("description"),
                index=i,
            )
            for i, d in enumerate(data.get("depends_on") or [])
        )
        return cls(
            kind=data["kind"],
            name=data["name"],
            system=data["system"],
            file=file,
            raw=data,
            owner=data.get("owner"),
            tier=data.get("tier"),
            data_classification=data.get("data_classification"),
            description=data.get("description"),
            environments=tuple(data.get("environments") or ()),
            depends_on=deps,
            runtime=dict(data.get("runtime") or {}),
            links=dict(data.get("links") or {}),
            tags=tuple(data.get("tags") or ()),
            contacts=dict(data.get("contacts") or {}),
            vendor=data.get("vendor"),
            node=node,
        )


@dataclass
class Inventory:
    """All components that loaded and passed schema validation, plus resolved edges."""

    root: Path
    components: dict[str, Component]
    edges: list[Edge]
    owners: dict[str, str]
    """Component id -> resolved team id (only for owners that resolved)."""

    def get(self, component_id: str) -> Component:
        return self.components[component_id]

    @property
    def teams(self) -> list[Component]:
        return [c for c in self.sorted_components() if c.is_team]

    def sorted_components(self) -> list[Component]:
        return [self.components[k] for k in sorted(self.components)]

    def systems(self) -> list[str]:
        """Systems that contain at least one non-team component, sorted."""
        return sorted({c.system for c in self.components.values() if not c.is_team})

    def owner_of(self, component_id: str) -> Component | None:
        team_id = self.owners.get(component_id)
        return self.components.get(team_id) if team_id else None

    def owner_name(self, component_id: str) -> str:
        team = self.owner_of(component_id)
        return team.name if team else "-"
