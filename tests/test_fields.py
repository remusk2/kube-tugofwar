import pytest

from kube_tugofwar.fields import MISSING, UNKNOWN, argo_ignore, changes, flatten, show, who_wrote


def deployment(replicas=2, image="web:1", managers=(), **meta):
    entries = [
        {"manager": name, "time": when, "fieldsV1": fields, **({"subresource": sub} if sub else {})}
        for name, when, fields, sub in managers
    ]
    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "uid": "1", "managedFields": entries, **meta},
        "spec": {"replicas": replicas, "template": {"spec": {"containers": [
            {"name": "app", "image": image, "args": ["a", "b"]}, {"name": "side", "image": "side:1"},
        ]}}},
        "status": {"replicas": 9},
    }  # fmt: skip


def one_change(old, new):
    (change,) = changes(flatten(old), flatten(new))
    return change


REPLICAS = {"f:spec": {"f:replicas": {}}}
IMAGE = {
    "f:spec": {"f:template": {"f:spec": {"f:containers": {'k:{"name":"app"}': {".": {}, "f:image": {}}}}}}
}


def test_status_and_bookkeeping_are_ignored():
    old, new = deployment(resourceVersion="1", generation=1), deployment(resourceVersion="2", generation=2)
    new["status"] = {"replicas": 1}
    new["metadata"]["annotations"] = {"deployment.kubernetes.io/revision": "3"}
    assert changes(flatten(old), flatten(new)) == []


def test_owner_is_the_writer_whatever_the_times_say():
    managers = [
        ("argocd-controller", "2026-01-01T00:00:09Z", IMAGE, ""),
        ("kcm", "2026-01-01T00:00:01Z", REPLICAS, "scale"),
    ]
    new = deployment(replicas=5, managers=managers)
    path, before, after = one_change(deployment(), new)
    assert (show(path), before, after) == ("spec.replicas", 2, 5)
    writer = who_wrote(path, after, new)
    assert (writer.name, writer.subresource) == ("kcm", "scale")


def test_list_items_are_matched_by_name_not_position():
    new = deployment(image="web:2", managers=[("kcm", "t2", REPLICAS, ""), ("ci", "t1", IMAGE, "")])
    new["spec"]["template"]["spec"]["containers"].reverse()
    path, _, after = one_change(deployment(), new)
    assert show(path) == "spec.template.spec.containers[app].image"
    assert who_wrote(path, after, new).name == "ci"


def test_removed_field_belongs_to_whoever_saved_last():
    old = deployment(annotations={"a.b/c": "1"}, managers=[("x", "t1", REPLICAS, ""), ("y", "t1", IMAGE, "")])
    new = deployment(managers=[("x", "t1", REPLICAS, ""), ("y", "t2", IMAGE, "")])
    path, _, after = one_change(old, new)
    assert after is MISSING and show(path) == "metadata.annotations[a.b/c]"
    assert who_wrote(path, after, new, old).name == "y"


def test_no_managed_fields():
    new = deployment(replicas=3)
    path, _, after = one_change(deployment(), new)
    assert who_wrote(path, after, new) == UNKNOWN


def test_field_owned_as_a_block():
    fields = {"f:spec": {"f:selector": {}}}
    new = {"metadata": {"managedFields": [{"manager": "op", "fieldsV1": fields}]}}
    assert who_wrote(("spec", "selector", "app"), "web", new).name == "op"


@pytest.mark.parametrize("path, want", [
    (("spec", "replicas"), 'jsonPointers: ["/spec/replicas"]'),
    (("metadata", "annotations", "a.b/c~d"), 'jsonPointers: ["/metadata/annotations/a.b~1c~0d"]'),
])  # fmt: skip
def test_argo_pointer(path, want):
    assert argo_ignore(path) == want


def test_argo_list_item():
    path, *_ = one_change(deployment(), deployment(image="web:2"))
    want = r'jqPathExpressions: [".spec.template.spec.containers[] | select(.name == \"app\").image"]'
    assert argo_ignore(path) == want
