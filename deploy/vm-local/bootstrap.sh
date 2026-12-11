#!/usr/bin/env bash
set -euo pipefail
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
platform_root=${ACCELERATOR_PLATFORM_ROOT:-$(cd -- "$source_root/.." && pwd)}
export ACCELERATOR_PLATFORM_ROOT="$platform_root"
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
docker_socket=$(python3 "$source_root/deploy/vm-local/installation.py" --value dockerSocket)
docker_data=$(python3 "$source_root/deploy/vm-local/installation.py" --value dockerData)
k3s_data=$(python3 "$source_root/deploy/vm-local/installation.py" --value k3sData)
cluster_cidr=$(python3 "$source_root/deploy/vm-local/installation.py" --value clusterCIDR)
service_cidr=$(python3 "$source_root/deploy/vm-local/installation.py" --value serviceCIDR)
cluster_dns=$(python3 "$source_root/deploy/vm-local/installation.py" --value clusterDNS)
node_name=$(python3 "$source_root/deploy/vm-local/installation.py" --value nodeName)
export DOCKER_HOST="unix://$docker_socket"
mkdir -p "$source_root/bin/demo" "$platform_root/credentials" "$platform_root/evidence"
chmod 700 "$platform_root/credentials"
operator_group=$(id -gn)
for unit in accelerator-build-docker accelerator-vm-k3s; do
  unit_path="/etc/systemd/system/$unit.service"
  if [[ -e "$unit_path" ]] && ! python3 - "$unit_path" "$tools" <<'PY'
import sys
from pathlib import Path
text=Path(sys.argv[1]).read_text()
raise SystemExit(0 if 'ExecStart='+sys.argv[2]+'/bin/' in text or 'ExecStart="'+sys.argv[2]+'/bin/' in text else 1)
PY
  then
    printf 'Service %s belongs to a different installation. Retaining it.\n' "$unit_path" >&2
    exit 1
  fi
done
python3 "$source_root/deploy/vm-local/installation.py" --record >/dev/null
sudo tee /etc/systemd/system/accelerator-build-docker.service >/dev/null <<EOF
# Accelerator installation: $platform_root
[Unit]
Description=Accelerator VM image build engine
After=network.target
[Service]
Type=notify
Environment="PATH=$tools/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="LD_LIBRARY_PATH=$tools/lib"
ExecStart="$tools/bin/dockerd" "--host=unix://$docker_socket" "--data-root=$docker_data" --exec-root=/run/accelerator-build-docker --pidfile=/run/accelerator-build-docker.pid --group=$operator_group --iptables=false --bridge=none --ip-forward=false --ip-masq=false
Delegate=yes
KillMode=process
LimitNOFILE=1048576
Restart=on-failure
[Install]
WantedBy=multi-user.target
EOF
sudo mkdir -p "$k3s_data/agent/images"
sudo cp --reflink=auto "$platform_root/images/k3s-system-images.tar" "$k3s_data/agent/images/vm-system-images.tar"
sudo tee /etc/systemd/system/accelerator-vm-k3s.service >/dev/null <<EOF
# Accelerator installation: $platform_root
[Unit]
Description=Accelerator VM local Kubernetes control plane
After=network-online.target
Wants=network-online.target
[Service]
Type=notify
ExecStart="$tools/bin/k3s" server "--data-dir=$k3s_data" "--node-name=$node_name" "--write-kubeconfig=$platform_root/credentials/admin.yaml" --write-kubeconfig-mode=600 "--cluster-cidr=$cluster_cidr" "--service-cidr=$service_cidr" "--cluster-dns=$cluster_dns" --flannel-backend=host-gw --prefer-bundled-bin --disable=traefik --disable=servicelb --disable=metrics-server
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
