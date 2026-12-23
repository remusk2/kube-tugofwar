# kube-tugofwar

Find Kubernetes controllers that keep overwriting each other, and see who sets what.

```bash
uvx kube-tugofwar --context staging
```

![kube-tugofwar finds Argo CD and an autoscaler changing the same replicas field back and forth, and prints a fix](https://raw.githubusercontent.com/remusk2/kube-tugofwar/main/demo/demo.gif)

Argo CD sets a Deployment to 2 replicas because Git says so. The autoscaler sets it to 5. Argo CD puts it back.
Both are doing their job, and pods start and stop until someone notices. The same thing happens with operators,
CI jobs and scripts that share a field. The usual signs are an app that keeps going OutOfSync and pods that
restart for no clear reason.

kube-tugofwar watches the cluster for a few minutes and shows every field that goes back and forth, who is on
each side, and what each one sets it to. When Argo CD is involved it also prints the setting that ends the fight.

It only reads, and it installs nothing in the cluster. It needs `kubectl` and Python 3.11 or newer.

## Use it

```bash
uvx kube-tugofwar --context staging                       # common kinds, all namespaces, 6 minutes
uvx kube-tugofwar --context staging -n shop --for 15m     # one namespace, for longer
uvx kube-tugofwar --context staging certificates.cert-manager.io deploy     # choose what to watch
```

Ctrl-C stops early and shows what it found so far.

By default it watches Deployments, StatefulSets, DaemonSets, Services, ConfigMaps, Ingresses, autoscalers,
PodDisruptionBudgets, ServiceAccounts and Namespaces. Name any other kind yourself, including custom resources.

## What it reports

- **A fight:** a field that returned to an earlier value at least twice, such as 2, 5, 2, 5.
- **Undone once:** a change that someone else reversed within a minute. Argo CD waits longer and longer between
  repeated self-heals, up to 5 minutes by default, so an old fight may only show up once in a short watch.

Normal rollouts and scaling are not reported, because the value does not go back.

## How it knows who did it

Kubernetes records which client last set each field, in `metadata.managedFields`. When a value changes, the new
owner of that field is the one who changed it. kube-tugofwar follows changes as they happen and reads the owner
each time, so there is no guessing from timestamps.

## Limits

- **Webhooks are hidden.** When a webhook edits a request, Kubernetes records the edit under whoever sent the
  request. If only one name shows up, the report says so.
- **Some fights change nothing.** If a webhook always turns the request back into what is already stored, the object
  never changes and there is nothing to see, even though Argo CD shows OutOfSync.
- **Names are what clients call themselves.** Two scripts that both use plain `kubectl edit` look like one writer.
- **`status` is not checked**, and neither are objects that are deleted and created again.
- **Possible credentials are hidden.** ConfigMap and Secret data and environment variables show only as a
  fingerprint that changes with every run. Secrets are not watched unless you name them. Other values, such as
  annotations and container arguments, are shown.
- Tested on kind with Kubernetes 1.36 and Argo CD 3.6. The Argo CD advice was tested for the `replicas` case.

Want an AI agent to look into the result without giving it your own cluster login? See
[kube-guestpass](https://github.com/remusk2/kube-guestpass).

## See a real fight

[`demo/argocd-fight`](https://github.com/remusk2/kube-tugofwar/tree/main/demo/argocd-fight) starts one between Argo CD and an autoscaler on a new kind cluster, with the output of a full run in `transcript/`.
Run `./up.sh` there, and `kind delete cluster --name tugofwar-demo` when you are done.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e . pytest ruff
.venv/bin/pytest
```

Apache-2.0
