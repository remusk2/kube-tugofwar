"""Command line entry point."""

import argparse
import json
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Iterator

from .fights import Contest, Referee, duration, explain

DEFAULT_KINDS = [
    "deployments.apps", "statefulsets.apps", "daemonsets.apps", "services", "configmaps",
    "ingresses.networking.k8s.io", "horizontalpodautoscalers.autoscaling",
    "poddisruptionbudgets.policy", "serviceaccounts", "namespaces",
]  # fmt: skip


class Failure(Exception):
    pass


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def documents(lines: Iterable[str]) -> Iterator[dict]:
    """Split kubectl's output into JSON documents, printed on one line each or indented."""
    buffer: list[str] = []
    for line in lines:
        buffer.append(line)
        text = line.rstrip()
        if text == "}" or (len(buffer) == 1 and text.startswith('{"') and text.endswith("}")):
            yield json.loads("".join(buffer))
            buffer = []


class Watch(threading.Thread):
    """Follows one kind of object and puts every event on the queue."""

    def __init__(self, base: list[str], reach: list[str], kind: str, events: queue.Queue):
        super().__init__(daemon=True)
        self.kind, self.events = kind, events
        self.command = [
            *base,
            "get",
            kind,
            *reach,
            "--watch",
            "--output-watch-events",
            "--show-managed-fields",
            "-o",
            "json",
        ]
        self.process: subprocess.Popen | None = None
        self.stopped = False

    def run(self) -> None:
        while not self.stopped:
            self.process = subprocess.Popen(
                self.command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            errors: list[str] = []
            drain = threading.Thread(target=errors.extend, args=(self.process.stderr,), daemon=True)
            drain.start()
            worked = False
            for event in documents(self.process.stdout):
                worked = True
                self.events.put((self.kind, event, time.time()))
            code = self.process.wait()
            drain.join(timeout=2)
            if self.stopped:
                return
            # Servers end long watches now and then. An immediate error will not get better.
            if code and not worked:
                self.events.put((self.kind, None, "".join(errors).strip() or f"kubectl exited with {code}"))
                return
            time.sleep(1)

    def stop(self) -> None:
        self.stopped = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


def find_autoscaler(base: list[str], fight: Contest) -> str | None:
    """The autoscaler behind a change to replicas, if there is one."""
    if fight.path != ("spec", "replicas"):
        return None
    done = subprocess.run(
        [*base, "get", "hpa", "-n", fight.namespace, "-o", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        return None
    for hpa in json.loads(done.stdout)["items"]:
        target = hpa["spec"]["scaleTargetRef"]
        if (target["kind"], target["name"]) == (fight.kind, fight.name):
            return hpa["metadata"]["name"]
    return None


def seconds(text: str) -> int:
    match = re.fullmatch(r"(\d+)([smh]?)", text)
    if not match or not int(match[1]):
        raise argparse.ArgumentTypeError(f"not a duration: {text} (try 90s, 5m or 1h)")
    return int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600}[match[2]]


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="kube-tugofwar", description="Find controllers that keep overwriting each other. Only reads.",
    )  # fmt: skip
    parser.add_argument("kinds", nargs="*", help="what to watch, such as deploy or certificates.cert-manager.io "
                        "(default: common workload and network kinds)")  # fmt: skip
    parser.add_argument("--context", required=True, metavar="NAME", help="kubeconfig context to use")
    parser.add_argument("-n", "--namespace", metavar="NS", help="watch one namespace instead of all")
    parser.add_argument("--for", dest="duration", type=seconds, default=360, metavar="TIME",
                        help="how long to watch, such as 90s, 5m or 1h (default 6m)")  # fmt: skip
    args = parser.parse_args(argv)
    if any(k.startswith("-") for k in args.kinds):
        parser.error("bad kind")
    return args


def watch(args: argparse.Namespace) -> int:
    reach = ["-n", args.namespace] if args.namespace else ["-A"]
    base = ["kubectl", "--context", args.context]
    kinds = list(dict.fromkeys(k for arg in args.kinds for k in arg.split(",") if k)) or DEFAULT_KINDS
    if args.namespace and not args.kinds:
        kinds = [k for k in kinds if k != "namespaces"]
    events: queue.Queue = queue.Queue()
    watches = [Watch(base, reach, kind, events) for kind in kinds]
    referee, failed, start = Referee(), {}, time.time()
    where = f"namespace {args.namespace}" if args.namespace else "all namespaces"
    say(
        f"Watching {args.context}, {where}, for {duration(args.duration)}. Ctrl-C stops early and shows the result."
    )
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, signal.default_int_handler)
    for each in watches:
        each.start()
    try:
        while (left := start + args.duration - time.time()) > 0 and len(failed) < len(watches):
            try:
                kind, event, when = events.get(timeout=min(left, 1))
            except queue.Empty:
                continue
            if event is None:
                failed[kind] = when
                say(f"skipping {kind}: {when.splitlines()[-1]}")
            elif event["type"] == "DELETED":
                referee.forget(event["object"])
            elif event["type"] in ("ADDED", "MODIFIED"):
                for found in referee.see(event["object"], when):
                    what = "fight found" if found.is_fight else "change undone"
                    say(f"{time.strftime('%H:%M:%S')}  {what}: {found.subject}")
    except KeyboardInterrupt:
        pass
    finally:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, signal.SIG_IGN)
        for each in watches:
            each.stop()
    if len(failed) == len(watches):
        raise Failure("nothing could be watched")
    report(referee, base, time.time() - start)
    return 0


def report(referee: Referee, base: list[str], elapsed: float) -> None:
    fights, undone = referee.fights(), referee.undone()
    count = len(referee.objects)
    seen = f"{count} object{'s' * (count != 1)}"
    if not fights and not undone:
        print(f"\nNo fights in {duration(elapsed)} across {seen}.")
        return
    print(f"\n{len(fights)} fight{'s' * (len(fights) != 1)} in {duration(elapsed)} across {seen}\n")
    for each in fights:
        print("\n".join(explain(each, find_autoscaler(base, each))) + "\n")
    if undone:
        print(
            "Undone once. This is a fight if it keeps happening: controllers often slow down when they retry.\n"
        )
    for each in undone:
        print("\n".join(explain(each, find_autoscaler(base, each))) + "\n")


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    try:
        if not shutil.which("kubectl"):
            raise Failure("kubectl is not installed")
        return watch(args)
    except Failure as err:
        say(f"kube-tugofwar: {err}")
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
