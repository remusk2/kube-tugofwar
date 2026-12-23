"""Decide when changes to a field are a fight, and describe it."""

import hashlib
import json
import secrets
from collections import Counter
from dataclasses import dataclass, field

from .fields import MISSING, UNKNOWN, Path, Writer, argo_ignore, changes, flatten, show, who_wrote

# New for every run, so a fingerprint cannot be used to check guesses later.
SALT = secrets.token_bytes(16)
# A to B and back to A can be one person changing their mind. Going to B again cannot.
RETURNS_NEEDED = 2
# One return is still worth showing if someone else put the old value back this fast.
UNDONE_WITHIN = 60


def _frozen(value: object) -> str:
    return "" if value is MISSING else json.dumps(value, sort_keys=True)


@dataclass
class Contest:
    """Every change seen to one field of one object."""

    kind: str
    namespace: str
    name: str
    group: str
    path: Path
    first: float = 0
    last: float = 0
    times: int = 0
    returns: int = 0
    quick_undo: bool = False
    last_writer: Writer | None = None
    seen: set = field(default_factory=set)
    current: str = ""
    writers: dict[Writer, Counter] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)

    def add(self, when: float, old: object, new: object, writer: Writer) -> None:
        if not self.times:
            self.first = when
            self.seen.add(_frozen(old))
        value = _frozen(new)
        others = self.last_writer not in (None, UNKNOWN, writer) and writer != UNKNOWN
        if others and value in self.seen and when - self.last <= UNDONE_WITHIN:
            self.quick_undo = True
        self.last_writer = writer
        self.last, self.current = when, value
        self.times += 1
        self.returns += value in self.seen
        self.seen.add(value)
        self.writers.setdefault(writer, Counter())[value] += 1
        self.texts[value] = display(self.kind, self.path, new)

    @property
    def is_fight(self) -> bool:
        return self.returns >= RETURNS_NEEDED

    @property
    def is_undone(self) -> bool:
        return self.quick_undo and not self.is_fight

    @property
    def subject(self) -> str:
        return f"{self.target}  {show(self.path)}"

    @property
    def target(self) -> str:
        return f"{self.kind.lower()} {self.namespace + '/' if self.namespace else ''}{self.name}"

    def headline(self) -> str:
        return f"{self.subject}  changed {self.times} times in {duration(self.last - self.first)}"


def duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest}s" if minutes else f"{rest}s"


def display(kind: str, path: Path, value: object) -> str:
    """A short form of the value. Values that often hold credentials are only fingerprinted."""
    if value is MISSING:
        return "(removed)"
    text = value if isinstance(value, str) else json.dumps(value)
    if kind in ("ConfigMap", "Secret") and path[0] in ("data", "binaryData", "stringData") or "env" in path:
        return f"(hidden, {hashlib.sha256(SALT + text.encode()).hexdigest()[:6]})"
    text = "".join(c if c.isprintable() else "?" for c in text)
    return text if len(text) <= 50 else text[:47] + "..."


class Referee:
    def __init__(self):
        self.objects: dict[tuple, tuple[dict, dict]] = {}
        self.contests: dict[tuple, Contest] = {}

    def see(self, obj: dict, when: float) -> list[Contest]:
        """Take in a new version of an object. Returns what this change turned into a finding."""
        meta = obj["metadata"]
        group = obj["apiVersion"].rpartition("/")[0]
        key = (group, obj["kind"], meta.get("namespace", ""), meta["name"])
        flat = flatten(obj)
        old_obj, old_flat = self.objects.get(key, (None, None))
        self.objects[key] = (obj, flat)
        if old_obj is None or old_obj["metadata"].get("uid") != meta.get("uid"):
            return []
        confirmed = []
        for path, old, new in changes(old_flat, flat):
            contest = self.contests.get((key, path))
            if contest is None:
                contest = Contest(obj["kind"], key[2], key[3], group, path)
                self.contests[key, path] = contest
            before = contest.is_fight, contest.is_undone
            contest.add(when, old, new, who_wrote(path, new, obj, old_obj))
            if (contest.is_fight or contest.is_undone) and before != (contest.is_fight, contest.is_undone):
                confirmed.append(contest)
        return confirmed

    def forget(self, obj: dict) -> None:
        meta = obj["metadata"]
        group = obj["apiVersion"].rpartition("/")[0]
        self.objects.pop((group, obj["kind"], meta.get("namespace", ""), meta["name"]), None)

    def fights(self) -> list[Contest]:
        return sorted((c for c in self.contests.values() if c.is_fight), key=lambda c: -c.times)

    def undone(self) -> list[Contest]:
        return [c for c in self.contests.values() if c.is_undone]


def is_argo(writer: Writer) -> bool:
    return writer.name.startswith("argocd")


def explain(contest: Contest, autoscaler: str | None = None) -> list[str]:
    """The report for one fight."""
    lines = [contest.headline()]
    width = max(len(w.name) for w in contest.writers)
    for writer, values in sorted(contest.writers.items(), key=lambda i: -i[1].total()):
        told = ", ".join(contest.texts[v] for v, _ in values.most_common(3))
        if len(values) > 3:
            told += f" and {len(values) - 3} more"
        note = f"  (autoscaler {autoscaler})" if autoscaler and writer.subresource == "scale" else ""
        lines.append(f"  {writer.name:{width}}  sets {told}{note}")
    known = [w for w in contest.writers if w != UNKNOWN]
    argo = any(is_argo(w) for w in known)
    if len(known) < 2:
        lines.append(
            "  Only one writer is on record. It may be undoing its own change, or a webhook may be editing its"
        )
        lines.append("  requests: those edits are recorded under whoever sent the request.")
    elif argo:
        lines.append("  Fix: take the field out of Git, or tell Argo CD to leave it alone:")
        lines.append("    ignoreDifferences:")
        lines.append(
            f"    - {{group: {json.dumps(contest.group)}, kind: {contest.kind}, {argo_ignore(contest.path)}}}"
        )
        lines.append("    syncPolicy: {syncOptions: [RespectIgnoreDifferences=true]}")
    else:
        lines.append("  Fix: let only one of them set this field.")
    return lines
