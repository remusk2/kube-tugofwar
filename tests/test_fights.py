import io
import json
import os
import signal
import stat
import subprocess
import sys

import pytest

from kube_tugofwar.cli import documents, seconds
from kube_tugofwar.fights import Referee, display, explain


def version(value, manager, *, sub="", kind="Deployment", uid="1", path=("spec", "replicas")):
    top, leaf = path
    fields = {f"f:{top}": {f"f:{leaf}": {}}}
    entry = {"manager": manager, "time": "2026-01-01T00:00:00Z", "fieldsV1": fields}
    if sub:
        entry["subresource"] = sub
    group = "apps/v1" if kind == "Deployment" else "v1"
    return {
        "apiVersion": group, "kind": kind, top: {leaf: value},
        "metadata": {"name": "web", "namespace": "shop", "uid": uid, "managedFields": [entry]},
    }  # fmt: skip


def play(*versions):
    referee = Referee()
    found = [f for i, v in enumerate(versions) for f in referee.see(v, i * 10.0)]
    return referee, found


ARGO = lambda n: version(n, "argocd-controller")
HPA = lambda n: version(n, "kube-controller-manager", sub="scale")


def test_back_and_forth_is_a_fight():
    referee, found = play(ARGO(2), HPA(5), ARGO(2), HPA(5), ARGO(2))
    assert len(set(map(id, found))) == 1 and referee.fights() == found[-1:] and referee.undone() == []
    text = "\n".join(explain(found[0], "web-hpa"))
    assert "deployment shop/web  spec.replicas  changed 4 times in 30s" in text
    assert "argocd-controller        sets 2" in text
    assert "kube-controller-manager  sets 5  (autoscaler web-hpa)" in text
    assert "RespectIgnoreDifferences=true" in text and '"/spec/replicas"' in text


def test_a_moving_value_is_still_a_fight():
    assert play(ARGO(2), HPA(5), ARGO(2), HPA(6), ARGO(2))[1]


@pytest.mark.parametrize("versions", [
    [ARGO(2), HPA(5)],
    [HPA(2), HPA(3), HPA(4), HPA(5), HPA(6)],
    [ARGO(2), ARGO(2), ARGO(2), ARGO(2)],
])  # fmt: skip
def test_normal_changes_are_not_fights(versions):
    assert play(*versions)[1] == []


def test_one_quick_undo_is_reported_but_is_not_a_fight():
    referee, found = play(ARGO(2), HPA(5), ARGO(2))
    assert referee.fights() == [] and referee.undone() == found


def test_going_back_later_or_alone_is_normal():
    slow = Referee()
    for when, seen in [(0, ARGO(2)), (10, HPA(5)), (500, ARGO(2))]:
        slow.see(seen, when)
    alone, _ = play(ARGO(2), HPA(5), HPA(2))
    assert slow.undone() == [] and alone.undone() == [] and alone.fights() == []


def test_a_recreated_object_starts_over():
    versions = [ARGO(2), HPA(5), ARGO(2), version(5, "x", uid="2")]
    assert play(*versions)[0].fights() == []


def test_one_writer_gets_the_webhook_note():
    fight = play(ARGO(1), ARGO(2), ARGO(1), ARGO(2))[1][0]
    assert "webhook" in "\n".join(explain(fight))


def test_other_tools_get_no_argo_advice():
    fight = play(version(1, "a"), version(2, "b"), version(1, "a"), version(2, "b"))[1][0]
    text = "\n".join(explain(fight))
    assert "only one of them" in text and "Argo" not in text


def test_values_that_may_be_credentials_are_hidden():
    make = lambda v, m: version(v, m, kind="ConfigMap", path=("data", "password"))
    fight = play(make("hunter2", "a"), make("other", "b"), make("hunter2", "a"), make("other", "b"))[1][0]
    text = "\n".join(explain(fight))
    assert "hunter2" not in text and "other" not in text and "hidden" in text
    assert "s3cret" not in display("Deployment", ("spec", "containers", {}, "env", {}, "value"), "s3cret")


def test_control_characters_are_replaced():
    assert "\x1b" not in display("Deployment", ("metadata", "annotations", "a"), "\x1b[2J")


@pytest.mark.parametrize("indent", [None, 4])
def test_documents(indent):
    docs = [{"a": {"b": 1}}, {"c": "}"}, {"d": {"e": {}}}]
    text = "".join(json.dumps(d, indent=indent) + "\n" for d in docs)
    assert list(documents(io.StringIO(text))) == docs


def test_seconds():
    assert [seconds(t) for t in ("90", "90s", "5m", "1h")] == [90, 90, 300, 3600]


FAKE = """#!{python}
import json, sys, time
args = sys.argv[1:]
if args[0] != "--context" or args[2] != "get":
    sys.exit("error: only --context may come before get")
if "-A" not in args and "-n" not in args:
    sys.exit("error: watching the default namespace only")
if "hpa" in args:
    print(json.dumps({{"items": []}})); sys.exit()
if "nosuch" in args:
    print("error: no such resource", file=sys.stderr); sys.exit(1)
for v in json.load(open({data!r})):
    print(json.dumps({{"type": "MODIFIED", "object": v}}, indent=4), flush=True)
time.sleep(30)
"""


@pytest.fixture
def run(tmp_path):
    data = tmp_path / "events"
    data.write_text(json.dumps([ARGO(2), HPA(5), ARGO(2), HPA(5)]))
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(FAKE.format(python=sys.executable, data=str(data)))
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "PYTHONPATH": os.pathsep.join(sys.path)}

    def start(*args):
        return subprocess.Popen(
            [sys.executable, "-m", "kube_tugofwar.cli", "--context", "x", *args],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip

    return start


def test_ctrl_c_shows_the_result(run):
    proc = run("deploy", "nosuch")
    while "fight found" not in (line := proc.stderr.readline()):
        assert line
    proc.send_signal(signal.SIGINT)
    out, _ = proc.communicate(timeout=10)
    assert proc.returncode == 0 and "1 fight in" in out and "sets 5" in out


def test_nothing_to_watch_is_an_error(run):
    proc = run("nosuch")
    _, err = proc.communicate(timeout=20)
    assert proc.returncode == 1 and "no such resource" in err
