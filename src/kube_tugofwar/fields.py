"""Compare two versions of an object and work out who wrote each field."""

import json
from dataclasses import dataclass

MISSING = object()
# A path is a tuple of steps: a string for a map key, a dict for a list item.
Path = tuple

ITEM_KEYS = ("name", "containerPort", "port", "mountPath", "key", "topologyKey", "type", "ip", "uid")
IGNORED_METADATA = {"resourceVersion", "generation", "managedFields", "uid", "creationTimestamp", "selfLink"}
IGNORED_ANNOTATIONS = {
    "kubectl.kubernetes.io/last-applied-configuration",
    "deployment.kubernetes.io/revision",
    "control-plane.alpha.kubernetes.io/leader",
}


@dataclass(frozen=True)
class Writer:
    name: str
    subresource: str = ""


UNKNOWN = Writer("unknown")


def _item_key(items: list) -> str | None:
    """The field that tells list items apart, if there is one."""
    if not items or not all(isinstance(i, dict) for i in items):
        return None
    for key in ITEM_KEYS:
        values = [json.dumps(i.get(key)) for i in items if key in i]
        if len(values) == len(items) == len(set(values)):
            return key
    return None


def _flatten(value, path: Path, out: dict) -> None:
    if isinstance(value, dict) and value:
        for key, child in value.items():
            _flatten(child, (*path, key), out)
    elif isinstance(value, list) and (key := _item_key(value)):
        for item in value:
            _flatten(item, (*path, _Item(key, item)), out)
    else:
        out[path] = value


class _Item(dict):
    """A list item used as a path step. Two items are the same step if their key field matches."""

    def __init__(self, key: str, item: dict):
        super().__init__(item)
        self.id = (key, json.dumps(item[key]))

    def __hash__(self):
        return hash(self.id)

    def __eq__(self, other):
        return isinstance(other, _Item) and self.id == other.id

    def __ne__(self, other):
        return not self == other


def flatten(obj: dict) -> dict[Path, object]:
    """Every setting in the object, without status and bookkeeping fields."""
    out: dict[Path, object] = {}
    for key, value in obj.items():
        if key == "metadata":
            value = {k: v for k, v in value.items() if k not in IGNORED_METADATA}
            notes = {k: v for k, v in value.get("annotations", {}).items() if k not in IGNORED_ANNOTATIONS}
            value = {**value, "annotations": notes}
            if not notes:
                del value["annotations"]
        elif key in ("status", "apiVersion", "kind"):
            continue
        _flatten(value, (key,), out)
    return out


def changes(old: dict[Path, object], new: dict[Path, object]) -> list[tuple[Path, object, object]]:
    found = [(p, old.get(p, MISSING), v) for p, v in new.items() if old.get(p, MISSING) != v]
    found += [(p, v, MISSING) for p, v in old.items() if p not in new]
    # A map that went from {} to {"a": 1} shows up twice; the inner path says it all.
    return [
        c
        for c in found
        if not (c[1] in ({}, []) and c[2] is MISSING) and not (c[1] is MISSING and c[2] in ({}, []))
    ]


def _owns(tree: dict, path: Path) -> bool:
    for step in path:
        if not tree or set(tree) == {"."}:
            return True  # owned as one block from here down
        if isinstance(step, dict):
            tree = next((sub for key, sub in tree.items() if _matches(key, step)), None)
        else:
            tree = tree.get(f"f:{step}")
        if tree is None:
            return False
    return True


def _matches(key: str, item: dict) -> bool:
    if not key.startswith("k:"):
        return False
    return all(item.get(name) == value for name, value in json.loads(key[2:]).items())


def _writer(entry: dict) -> Writer:
    return Writer(entry.get("manager") or "unknown", entry.get("subresource", ""))


def who_wrote(path: Path, value: object, new: dict, old: dict | None = None) -> Writer:
    """The writer of a field that just changed.

    Changing a value takes the field away from everyone else, so its owner is the one who wrote it.
    A removed field has no owner; then it is whoever saved the object last.
    """
    entries = new["metadata"].get("managedFields") or []
    if value is not MISSING:
        owners = [e for e in entries if _owns(e.get("fieldsV1") or {}, path)]
        if owners:
            return _writer(max(owners, key=lambda e: e.get("time", "")))
    before = (old or {}).get("metadata", {}).get("managedFields") or []
    touched = [e for e in entries if e not in before and e.get("subresource") != "status"]
    return _writer(max(touched, key=lambda e: e.get("time", ""))) if touched else UNKNOWN


def _plain_key(key: str) -> bool:
    return key.replace("_", "a").isalnum() and not key[0].isdigit()


def show(path: Path) -> str:
    out = ""
    for step in path:
        if isinstance(step, _Item):
            out += f"[{json.loads(step.id[1])}]"
        elif _plain_key(step):
            out += f".{step}"
        else:
            out += f"[{step}]"
    return out.lstrip(".")


def argo_ignore(path: Path) -> str:
    """The same field as an Argo CD ignoreDifferences entry."""
    if any(isinstance(step, dict) for step in path):
        out = ""
        for step in path:
            if isinstance(step, _Item):
                key, value = step.id
                out += f"[] | select(.{key} == {value})"
            else:
                out += f".{step}" if _plain_key(step) else f"[{json.dumps(step)}]"
        return f"jqPathExpressions: [{json.dumps(out)}]"
    pointer = "".join("/" + step.replace("~", "~0").replace("/", "~1") for step in path)
    return f"jsonPointers: [{json.dumps(pointer)}]"
