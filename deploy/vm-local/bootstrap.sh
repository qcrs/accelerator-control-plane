#!/usr/bin/env bash
set -euo pipefail
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
platform_root=$(cd -- "$source_root/.." && pwd)
tools="$platform_root/tools"
if [[ $(uname -m) != aarch64 ]]; then
  printf 'This offline tool bundle requires Linux ARM64.\n' >&2
  exit 1
fi
if [[ -e /etc/systemd/system/k3s.service ]]; then
  printf 'An existing K3s installation is present; retain it and configure the target cluster explicitly.\n' >&2
  exit 1
fi
export PATH="$tools/bin:$tools/go/bin:$PATH"
export LD_LIBRARY_PATH="$tools/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export DOCKER_HOST=unix:///run/accelerator-build-docker.sock
mkdir -p "$source_root/bin/demo" "$platform_root/credentials" "$platform_root/evidence"
chmod 700 "$platform_root/credentials"
operator_group=$(id -gn)
node_name=${ACCELERATOR_NODE_NAME:-$(hostname -s)}
sudo tee /etc/systemd/system/accelerator-build-docker.service >/dev/null <<EOF
[Unit]
Description=Accelerator VM image build engine
After=network.target
[Service]
Type=notify
Environment="PATH=$tools/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="LD_LIBRARY_PATH=$tools/lib"
ExecStart=$tools/bin/dockerd --host=unix:///run/accelerator-build-docker.sock --data-root=/var/lib/accelerator-build-docker --exec-root=/run/accelerator-build-docker --pidfile=/run/accelerator-build-docker.pid --group=$operator_group --iptables=false --bridge=none --ip-forward=false --ip-masq=false
Delegate=yes
KillMode=process
LimitNOFILE=1048576
Restart=on-failure
[Install]
WantedBy=multi-user.target
EOF
sudo mkdir -p /var/lib/accelerator-vm-k3s/agent/images
sudo ln -sfn "$platform_root/images/k3s-system-images.tar" /var/lib/accelerator-vm-k3s/agent/images/vm-system-images.tar
sudo tee /etc/systemd/system/accelerator-vm-k3s.service >/dev/null <<EOF
[Unit]
Description=Accelerator VM local Kubernetes control plane
After=network-online.target
Wants=network-online.target
[Service]
Type=notify
ExecStart=$tools/bin/k3s server --data-dir=/var/lib/accelerator-vm-k3s --node-name=$node_name --write-kubeconfig=$platform_root/credentials/admin.yaml --write-kubeconfig-mode=600 --cluster-cidr=10.52.0.0/16 --service-cidr=10.53.0.0/16 --cluster-dns=10.53.0.10 --flannel-backend=host-gw --prefer-bundled-bin --disable=traefik --disable=servicelb --disable=metrics-server
Delegate=yes
KillMode=process
LimitNOFILE=1048576
LimitNPROC=infinity
TasksMax=infinity
Restart=on-failure
[Install]
WantedBy=multi-user.target
EOF
sudo sysctl -w net.ipv4.ip_forward=1
sudo systemctl daemon-reload
sudo systemctl enable --now accelerator-build-docker.service accelerator-vm-k3s.service
for attempt in $(seq 1 90); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker info >/dev/null
docker load -i "$platform_root/images/platform-images.tar" > "$platform_root/evidence/docker-import.log"
if [[ -f "$platform_root/images/vm-built-images.tar" ]]; then
  docker load -i "$platform_root/images/vm-built-images.tar" >> "$platform_root/evidence/docker-import.log"
fi
# SDK images belong only in the build engine, avoiding another copy in K3s.
if [[ -f "$platform_root/images/sdk-builder-images.tar.gz" ]]; then
  docker load -i "$platform_root/images/sdk-builder-images.tar.gz" >> "$platform_root/evidence/docker-import.log"
fi
if [[ -f "$platform_root/images/vm-compiled-workloads.tar.gz" ]]; then
  docker load -i "$platform_root/images/vm-compiled-workloads.tar.gz" >> "$platform_root/evidence/docker-import.log"
fi
for attempt in $(seq 1 90); do
  if sudo "$tools/bin/k3s" kubectl --kubeconfig "$platform_root/credentials/admin.yaml" get --raw /readyz >/dev/null 2>&1; then break; fi
  sleep 1
done
sudo "$tools/bin/k3s" kubectl --kubeconfig "$platform_root/credentials/admin.yaml" wait --for=condition=Ready "node/$node_name" --timeout=120s
sudo "$tools/bin/k3s" ctr --namespace k8s.io images import --platform linux/arm64 "$platform_root/images/platform-images.tar" > "$platform_root/evidence/k3s-image-import.log"
if [[ -f "$platform_root/images/vm-built-images.tar" ]]; then
  sudo "$tools/bin/k3s" ctr --namespace k8s.io images import --platform linux/arm64 "$platform_root/images/vm-built-images.tar" >> "$platform_root/evidence/k3s-image-import.log"
fi
if [[ -f "$platform_root/images/vm-compiled-workloads.tar.gz" ]]; then
  sudo "$tools/bin/k3s" ctr --namespace k8s.io images import --platform linux/arm64 "$platform_root/images/vm-compiled-workloads.tar.gz" >> "$platform_root/evidence/k3s-image-import.log"
fi
printf 'VM local Docker and K3s are ready; all operations above ran inside this VM.\n'
