"""Drift detection: compare declared ``runtime`` hints with exported live state.

Inputs are files, never live API calls, so drift checks are reproducible and testable:

* Kubernetes: ``kubectl get deploy,sts,ds,cronjob -A -o json`` (any ``List`` of objects).
* Terraform: a raw state file (``terraform state pull``) or ``terraform show -json``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from .config import DriftSettings
from .model import Component, Inventory


class DriftInputError(Exception):
    """An input file could not be read or is not in a supported format."""


class Category(StrEnum):
    MISSING = "missing"
    UNMANAGED = "unmanaged"
    MISMATCH = "mismatch"


CATEGORY_ORDER = {Category.MISSING: 0, Category.MISMATCH: 1, Category.UNMANAGED: 2}


@dataclass(frozen=True)
class Finding:
    category: Category
    source: str  # "kubernetes" | "terraform"
    object: str
    component: str | None = None
    attribute: str | None = None
    declared: str | None = None
    live: str | None = None

    @property
    def message(self) -> str:
        if self.category is Category.MISSING:
            return f"{self.object} is declared but not found"
        if self.category is Category.UNMANAGED:
            return f"{self.object} is live but not in the inventory"
        return f"{self.attribute}: declared {self.declared}, live {self.live}"

    def sort_key(self) -> tuple[str, int, str, str]:
        return (self.source, CATEGORY_ORDER[self.category], self.object, self.attribute or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "source": self.source,
            "object": self.object,
            "component": self.component,
            "attribute": self.attribute,
            "declared": self.declared,
            "live": self.live,
            "message": self.message,
        }


@dataclass
class DriftReport:
    findings: list[Finding] = field(default_factory=list)
    checked: dict[str, dict[str, int]] = field(default_factory=dict)
    inputs: dict[str, str] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        return {c.value: sum(1 for f in self.findings if f.category is c) for c in Category}

    def has_drift(self, fail_on: set[Category] | None = None) -> bool:
        cats = fail_on if fail_on is not None else set(Category)
        return any(f.category in cats for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "inputs": self.inputs,
            "checked": self.checked,
            "summary": self.counts(),
            "findings": [f.to_dict() for f in self.findings],
        }


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DriftInputError(f"cannot read: {exc.strerror or exc}") from exc
    except json.JSONDecodeError as exc:
        raise DriftInputError(f"invalid JSON: {exc}") from exc


# --------------------------------------------------------------------------- images


def image_repository(ref: str) -> str:
    """Normalise an image reference to ``registry/path`` without tag or digest.

    ``nginx:1.27`` -> ``docker.io/library/nginx``; ``ghcr.io/a/b@sha256:..`` -> ``ghcr.io/a/b``.
    """
    name = ref.split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        name = name[: len(name) - len(last)] + last.split(":", 1)[0]
    parts = name.split("/")
    if len(parts) == 1 or not ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        if len(parts) == 1:
            parts = ["library", *parts]
        parts = ["docker.io", *parts]
    return "/".join(parts)


# --------------------------------------------------------------------------- kubernetes


@dataclass(frozen=True)
class LiveWorkload:
    kind: str
    namespace: str
    name: str
    replicas: int | None
    containers: tuple[tuple[str, str], ...]

    @property
    def label(self) -> str:
        return f"{self.kind} {self.namespace}/{self.name}"


def _pod_spec(obj: dict[str, Any]) -> dict[str, Any]:
    spec = obj.get("spec") or {}
    if obj.get("kind") == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    template: dict[str, Any] = (spec.get("template") or {}).get("spec") or {}
    return template


def parse_kubernetes(data: Any, kinds: list[str]) -> list[LiveWorkload]:
    """Extract top-level workloads (no ownerReferences) of the given kinds."""
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        items = data["items"]
    elif isinstance(data, dict) and "kind" in data:
        items = [data]
    else:
        raise DriftInputError("expected a Kubernetes List (kubectl get ... -o json)")
    out = []
    for obj in items:
        if not isinstance(obj, dict) or obj.get("kind") not in kinds:
            continue
        meta = obj.get("metadata") or {}
        if meta.get("ownerReferences"):
            continue
        spec = obj.get("spec") or {}
        replicas = spec.get("replicas") if obj["kind"] in ("Deployment", "StatefulSet") else None
        if replicas is None and obj["kind"] in ("Deployment", "StatefulSet"):
            replicas = 1  # the API server default
        containers = tuple(
            (str(c.get("name", "")), str(c.get("image", "")))
            for c in _pod_spec(obj).get("containers") or []
        )
        out.append(
            LiveWorkload(
                kind=obj["kind"],
                namespace=meta.get("namespace") or "default",
                name=str(meta.get("name", "")),
                replicas=replicas,
                containers=containers,
            )
        )
    return sorted(out, key=lambda w: (w.kind, w.namespace, w.name))


def check_kubernetes(
    inventory: Inventory,
    live: list[LiveWorkload],
    settings: DriftSettings,
    cluster: str | None = None,
) -> tuple[list[Finding], dict[str, int]]:
    declared: list[tuple[Component, dict[str, Any]]] = []
    for comp in inventory.sorted_components():
        k8s = comp.runtime.get("kubernetes")
        if not k8s:
            continue
        if cluster is not None and k8s.get("cluster") not in (None, cluster):
            continue
        declared.append((comp, k8s))

    live_in_scope = [w for w in live if w.namespace not in settings.ignore_namespaces]
    index = {(w.kind, w.namespace, w.name): w for w in live_in_scope}
    declared_keys = {(k["kind"], k["namespace"], k.get("name", c.name)) for c, k in declared}
    matched: set[tuple[str, str, str]] = set()
    findings: list[Finding] = []

    for comp, k8s in declared:
        key = (k8s["kind"], k8s["namespace"], k8s.get("name", comp.name))
        label = f"{key[0]} {key[1]}/{key[2]}"
        workload = index.get(key)
        if workload is None:
            moved = [
                w
                for w in live_in_scope
                if (w.kind, w.name) == (key[0], key[2])
                and (w.kind, w.namespace, w.name) not in declared_keys
            ]
            if len(moved) == 1:
                workload = moved[0]
                findings.append(
                    Finding(
                        Category.MISMATCH,
                        "kubernetes",
                        label,
                        comp.id,
                        "namespace",
                        key[1],
                        workload.namespace,
                    )
                )
        if workload is None:
            findings.append(Finding(Category.MISSING, "kubernetes", label, comp.id))
            continue
        matched.add((workload.kind, workload.namespace, workload.name))

        want_replicas = k8s.get("replicas")
        if want_replicas is not None and workload.replicas != want_replicas:
            findings.append(
                Finding(
                    Category.MISMATCH,
                    "kubernetes",
                    label,
                    comp.id,
                    "replicas",
                    str(want_replicas),
                    str(workload.replicas),
                )
            )
        want_image = k8s.get("image")
        if want_image and workload.containers:
            container = k8s.get("container")
            images = dict(workload.containers)
            if container is not None and container not in images:
                findings.append(
                    Finding(
                        Category.MISMATCH,
                        "kubernetes",
                        label,
                        comp.id,
                        "container",
                        container,
                        ", ".join(sorted(images)) or "(none)",
                    )
                )
            else:
                live_image = images[container] if container else workload.containers[0][1]
                if image_repository(live_image) != image_repository(want_image):
                    findings.append(
                        Finding(
                            Category.MISMATCH,
                            "kubernetes",
                            label,
                            comp.id,
                            "image",
                            want_image,
                            live_image,
                        )
                    )

    for w in live_in_scope:
        if (w.kind, w.namespace, w.name) not in matched:
            findings.append(Finding(Category.UNMANAGED, "kubernetes", w.label))
    checked = {"declared": len(declared), "live": len(live_in_scope)}
    return findings, checked


# --------------------------------------------------------------------------- terraform


@dataclass(frozen=True)
class LiveResource:
    address: str
    type: str
    attributes: dict[str, Any]


def _index_suffix(key: Any) -> str:
    if key is None:
        return ""
    if isinstance(key, int):
        return f"[{key}]"
    return f'["{key}"]'


def parse_terraform(data: Any) -> list[LiveResource]:
    """Parse a raw state file (version 4) or ``terraform show -json`` output."""
    if not isinstance(data, dict):
        raise DriftInputError("expected a Terraform state or 'terraform show -json' document")
    out: list[LiveResource] = []
    if "values" in data or ("format_version" in data and "resources" not in data):
        root = (data.get("values") or {}).get("root_module") or {}
        stack = [root]
        while stack:
            module = stack.pop()
            for res in module.get("resources") or []:
                if res.get("mode", "managed") != "managed":
                    continue
                out.append(LiveResource(res["address"], res["type"], res.get("values") or {}))
            stack.extend(module.get("child_modules") or [])
    elif isinstance(data.get("resources"), list):
        for res in data["resources"]:
            if res.get("mode", "managed") != "managed":
                continue
            prefix = f"{res['module']}." if res.get("module") else ""
            base = f"{prefix}{res['type']}.{res['name']}"
            for inst in res.get("instances") or []:
                address = base + _index_suffix(inst.get("index_key"))
                out.append(LiveResource(address, res["type"], inst.get("attributes") or {}))
    else:
        raise DriftInputError("expected a Terraform state or 'terraform show -json' document")
    return sorted(out, key=lambda r: r.address)


def _lookup(attributes: dict[str, Any], dotted: str) -> tuple[bool, Any]:
    current: Any = attributes
    for part in dotted.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def _norm(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True)
    return str(value)


def check_terraform(
    inventory: Inventory, live: list[LiveResource], settings: DriftSettings
) -> tuple[list[Finding], dict[str, int]]:
    by_address = {r.address: r for r in live}
    findings: list[Finding] = []
    declared: set[str] = set()
    for comp in inventory.sorted_components():
        tf = comp.runtime.get("terraform")
        if not tf:
            continue
        address = tf["address"]
        declared.add(address)
        resource = by_address.get(address)
        if resource is None:
            findings.append(Finding(Category.MISSING, "terraform", address, comp.id))
            continue
        for attr, want in sorted((tf.get("attributes") or {}).items()):
            found, have = _lookup(resource.attributes, attr)
            have_s = _norm(have) if found else "(absent)"
            if have_s != _norm(want):
                findings.append(
                    Finding(
                        Category.MISMATCH,
                        "terraform",
                        address,
                        comp.id,
                        attr,
                        _norm(want),
                        have_s,
                    )
                )
    tracked = set(settings.terraform_types)
    in_scope = [r for r in live if r.type in tracked]
    for res in in_scope:
        if res.address not in declared:
            findings.append(Finding(Category.UNMANAGED, "terraform", res.address))
    return findings, {"declared": len(declared), "live": len(in_scope)}


# --------------------------------------------------------------------------- entry point


def detect_drift(
    inventory: Inventory,
    settings: DriftSettings,
    *,
    kubernetes: Path | None = None,
    terraform: Path | None = None,
    cluster: str | None = None,
) -> DriftReport:
    report = DriftReport()
    if kubernetes is not None:
        try:
            workloads = parse_kubernetes(_load_json(kubernetes), settings.workload_kinds)
        except DriftInputError as exc:
            raise DriftInputError(f"{kubernetes}: {exc}") from exc
        findings, checked = check_kubernetes(inventory, workloads, settings, cluster)
        report.findings.extend(findings)
        report.checked["kubernetes"] = checked
        report.inputs["kubernetes"] = kubernetes.as_posix()
    if terraform is not None:
        try:
            resources = parse_terraform(_load_json(terraform))
        except (DriftInputError, KeyError) as exc:
            raise DriftInputError(f"{terraform}: {exc}") from exc
        findings, checked = check_terraform(inventory, resources, settings)
        report.findings.extend(findings)
        report.checked["terraform"] = checked
        report.inputs["terraform"] = terraform.as_posix()
    report.findings.sort(key=Finding.sort_key)
    return report
