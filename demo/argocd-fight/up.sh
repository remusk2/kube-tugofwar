#!/bin/sh
# Start a real fight between Argo CD and an autoscaler on a new kind cluster. Needs kind, kubectl and curl.
set -e
cd "$(dirname "$0")"
export KUBECONFIG="$PWD/kubeconfig"
ARGO=v3.6.7
kind get clusters | grep -qx tugofwar-demo || kind create cluster --name tugofwar-demo --wait 60s
kubectl create namespace argocd
# The pull policy change lets this work with images that are already loaded into the node.
curl -fsSL "https://raw.githubusercontent.com/argoproj/argo-cd/$ARGO/manifests/core-install.yaml" |
  sed 's/imagePullPolicy: Always/imagePullPolicy: IfNotPresent/' |
  kubectl -n argocd apply --server-side -f - >/dev/null
kubectl -n argocd rollout status deploy/argocd-repo-server --timeout=5m
kubectl -n argocd rollout status sts/argocd-application-controller --timeout=5m
# A Git repository inside the repo server, so nothing outside the cluster is needed.
kubectl -n argocd exec -i deploy/argocd-repo-server -c argocd-repo-server -- sh -c '
  mkdir -p /tmp/shop && cd /tmp/shop && git init -q -b main . && cat > web.yaml && git add . &&
  git -c user.name=demo -c user.email=demo@example.com commit -qm "web: 2 replicas"' < web.yaml
kubectl create namespace shop
kubectl apply -f autoscaler.yaml -f app.yaml
