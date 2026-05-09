#!/usr/bin/env bash
# kick-node.sh
# ใช้: ./kick-node.sh <NODE_NAME>

set -euo pipefail

if [ $# -ne 1 ]; then
  echo "Usage: $0 <NODE_NAME>"
  exit 1
fi

TARGET_NODE="$1"
SSH_USER="${WORKER_SSH_USER:-testuser}"
WORKER_SSH_OPTIONS="${WORKER_SSH_OPTIONS:--o StrictHostKeyChecking=no}"
read -r -a WORKER_SSH_ARGS <<< "${WORKER_SSH_OPTIONS}"
KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
export KUBECONFIG

kubectl_cmd() {
  if [[ -n "${KUBE_CONTEXT:-}" ]]; then
    kubectl --context "${KUBE_CONTEXT}" "$@"
  else
    kubectl "$@"
  fi
}

require_kubectl_access() {
  set +e
  if [[ -n "${KUBE_CONTEXT:-}" ]]; then
    kubectl config get-contexts "${KUBE_CONTEXT}" >/dev/null 2>&1
  else
    kubectl_cmd config current-context >/dev/null 2>&1
  fi
  CONTEXT_STATUS=$?
  kubectl_cmd get nodes >/dev/null 2>&1
  NODES_STATUS=$?
  set -e

  if [[ "${CONTEXT_STATUS}" -ne 0 ]]; then
    echo "[!] kubectl has no active context."
    echo "[!] Set KUBECONFIG=/path/to/admin.conf or KUBE_CONTEXT=<context-name> before starting the API."
    echo "[!] Current KUBECONFIG=${KUBECONFIG}"
    exit 1
  fi
  if [[ "${NODES_STATUS}" -ne 0 ]]; then
    echo "[!] kubectl cannot reach the Kubernetes API with KUBECONFIG=${KUBECONFIG}"
    exit 1
  fi
}

echo "[*] Kicking node: ${TARGET_NODE}"

require_kubectl_access

# 1) ดึง IP ก่อนลบ node
HOST_IP="$(kubectl_cmd get node "${TARGET_NODE}" -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null || true)"
if [[ -n "$HOST_IP" ]]; then
  echo "[*] Node IP = ${HOST_IP}"
else
  echo "[!] Cannot detect IP (still continue but remote reset skipped)"
fi

# 2) cordon + drain 
echo "[*] Cordon & drain node: ${TARGET_NODE}"
kubectl_cmd cordon "${TARGET_NODE}" || true

kubectl_cmd drain "${TARGET_NODE}" \
  --ignore-daemonsets \
  --delete-emptydir-data \
  --grace-period=30 \
  --timeout=3m || true

# 3) delete node 
echo "[*] Deleting node from cluster..."
kubectl_cmd delete node "${TARGET_NODE}" || true

# 4) Remote reset
if [[ -n "$HOST_IP" ]]; then
  echo "[*] Resetting worker $TARGET_NODE on $HOST_IP..."

  ssh "${WORKER_SSH_ARGS[@]}" "${SSH_USER}@${HOST_IP}" "
    echo '[*] kubeadm reset -f';
    sudo -n kubeadm reset -f || true;

    echo '[*] Stop kubelet';
    sudo -n systemctl stop kubelet || true;

    echo '[*] Cleaning kubelet, cni cache AND CONFIG';
    sudo -n rm -rf /var/lib/kubelet /var/lib/cni /etc/cni/net.d || true;

    echo '[*] Removing leftover CNI interfaces';
    sudo -n ip link delete cni0 2>/dev/null || true;
    sudo -n ip link delete flannel.1 2>/dev/null || true;
    sudo -n ip link delete tunl0 2>/dev/null || true;

    echo '[*] Restart containerd';
    sudo -n systemctl restart containerd || true;

    echo '[✓] Worker cleaned and ready for next join';
  "
else
  echo "[!] Skipped remote clean (unknown IP)"
fi

echo "[✓] Finished kick-node for ${TARGET_NODE}"
