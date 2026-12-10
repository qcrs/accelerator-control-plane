#!/usr/bin/env python3
"""Boot three device-free VMs without system installs, bridges, or host mounts."""
from pathlib import Path
import argparse
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import os
import secrets
import socket
import stat
import subprocess
import tempfile
import time
import urllib.request

SOURCE = Path(__file__).resolve().parent
LAB = SOURCE.parents[1] / 'dist/vm-safe-smoke-20261210'
ROOT = LAB / "qemu-root"
LOGS = LAB / "logs"
LOGS.mkdir(exist_ok=True)
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

INIT = r'''#!/bin/busybox sh
set -eu
BB=/bin/busybox
export PATH=/bin
$BB mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
$BB mount -t proc proc /proc
$BB mount -t sysfs sysfs /sys
name=unknown
token=unknown
for arg in $($BB cat /proc/cmdline); do
  case "$arg" in vm_name=*) name=${arg#vm_name=};; test_token=*) token=${arg#test_token=};; esac
done
$BB hostname "$name"
for module in __SMOKE_MODULES__; do
  $BB insmod /modules/$module.ko
done
configure() {
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    for path in /sys/class/net/*; do
      if [ "$($BB cat "$path/address")" = "$1" ]; then
        $BB ifconfig "${path##*/}" "$2" netmask "$3" up
        return 0
      fi
    done
    $BB sleep 0.1
  done
  echo "VM_INTERFACE_MISSING $1"
  exit 1
}
$BB ifconfig lo 127.0.0.1 up
case "$name" in
  vm1-client)
    configure 52:54:00:77:00:01 10.0.2.15 255.255.255.0
    configure 52:54:00:77:01:01 10.77.1.1 255.255.255.252
    configure 52:54:00:77:02:01 10.77.2.1 255.255.255.252
    ;;
  vm2-corex)
    configure 52:54:00:77:00:02 10.0.2.15 255.255.255.0
    configure 52:54:00:77:01:02 10.77.1.2 255.255.255.252
    ;;
  vm3-mlu)
    configure 52:54:00:77:00:03 10.0.2.15 255.255.255.0
    configure 52:54:00:77:02:03 10.77.2.2 255.255.255.252
    ;;
  *) exit 1;;
esac
cpu_sum=0
i=1
while [ "$i" -le 10000 ]; do cpu_sum=$((cpu_sum+i)); i=$((i+1)); done
[ "$cpu_sum" -eq 50005000 ]
printf '%s\n' "$name:$token:device-free-vm-smoke" > /tmp/payload
set -- $($BB sha256sum /tmp/payload)
checksum=$1
boot_id=$($BB cat /proc/sys/kernel/random/boot_id)
kernel=$($BB uname -r)
arch=$($BB uname -m)
accelerators=0
for path in /sys/bus/pci/devices/*/vendor; do
  [ -f "$path" ] || continue
  case "$($BB cat "$path")" in 0x1e3e|0xcabc) accelerators=$((accelerators+1));; esac
done
device_nodes=0
for path in /dev/iluvatar* /dev/cambricon*; do
  [ ! -e "$path" ] || device_nodes=$((device_nodes+1))
done
printf '{"name":"%s","token":"%s","architecture":"%s","kernel":"%s","bootId":"%s","cpuSum":%s,"sha256":"%s","acceleratorPciDevices":%s,"acceleratorDeviceNodes":%s}\n' "$name" "$token" "$arch" "$kernel" "$boot_id" "$cpu_sum" "$checksum" "$accelerators" "$device_nodes" > /www/state.json
/tools/busybox httpd -p 8080 -h /www
echo "VM_IDENTITY $($BB cat /www/state.json)"
echo "VM_NETWORK_BEGIN"
$BB ifconfig
$BB route -n
echo "VM_NETWORK_END"
echo "VM_MOUNTS_BEGIN"
$BB cat /proc/mounts
echo "VM_MOUNTS_END"
echo "VM_READY $name"
while IFS= read -r action; do
  case "$action" in
    peers)
      [ "$name" = vm1-client ] || continue
      for peer in 10.77.1.2 10.77.2.2; do
        if result=$($BB wget -q -T 10 -O - "http://$peer:8080/state.json"); then
          echo "VM_PEER $peer $result"
        else
          echo "VM_PEER_FAIL $peer"
        fi
      done
      echo "VM_PEERS_DONE"
      ;;
    shutdown)
      echo "VM_SHUTDOWN $name"
      $BB sync
      $BB poweroff -f
      ;;
  esac
done
'''


def read_newc(data):
    offset = 0
    while offset + 110 <= len(data):
        if data[offset:offset + 6] not in (b"070701", b"070702"):
            raise ValueError("Unexpected initramfs format")
        header = [int(data[offset + 6 + i * 8:offset + 14 + i * 8], 16) for i in range(13)]
        size, namesize = header[6], header[11]
        name = data[offset + 110:offset + 110 + namesize - 1].decode()
        start = (offset + 110 + namesize + 3) & ~3
        if name == "TRAILER!!!":
            return
        yield name, data[start:start + size]
        offset = (start + size + 3) & ~3


def newc(entries):
    archive = bytearray()
    for inode, (name, mode, body, major, minor) in enumerate(entries + [("TRAILER!!!", 0, b"", 0, 0)], 1):
        encoded = name.encode() + b"\0"
        fields = [inode, mode, 0, 0, 1, 0, len(body), 0, 0, major, minor, len(encoded), 0]
        archive.extend(b"070701" + b"".join(f"{field:08x}".encode() for field in fields))
        archive.extend(encoded)
        archive.extend(b"\0" * (-len(archive) % 4))
        archive.extend(body)
        archive.extend(b"\0" * (-len(archive) % 4))
    return bytes(archive)


def make_initramfs(boot):
    module_files = boot.get('moduleFiles', [])
    module_names = [Path(p).stem for p in module_files] if module_files else ['failover', 'net_failover', 'virtio_mmio', 'virtio_net', 'rng-core', 'virtio-rng']
    modules = {name + '.ko' for name in module_names}
    script = INIT.replace('__SMOKE_MODULES__', ' '.join(module_names))
    entries = [(p, stat.S_IFDIR | 0o755, b"", 0, 0) for p in ("bin", "lib", "tools", "dev", "proc", "sys", "tmp", "www", "modules")]
    entries += [("dev/console", stat.S_IFCHR | 0o600, b"", 5, 1), ("dev/null", stat.S_IFCHR | 0o666, b"", 1, 3)]
    entries += [("bin/sh", stat.S_IFLNK | 0o777, b"busybox", 0, 0),
                ("tools/busybox", stat.S_IFREG | 0o755, Path('/usr/bin/busybox').read_bytes(), 0, 0),
                ("lib/libc.musl-aarch64.so.1", stat.S_IFLNK | 0o777, b"ld-musl-aarch64.so.1", 0, 0),
                ("init", stat.S_IFREG | 0o755, script.encode(), 0, 0)]
    found = set()
    runtime = set()
    for filename in module_files:
        module = Path(filename)
        assert module.suffix == '.ko' and str(module).startswith('/lib/modules/5.15.0-185-generic/kernel/')
        entries.append(('modules/' + module.name, stat.S_IFREG | 0o644, module.read_bytes(), 0, 0))
        found.add(module.name)
    for name, body in read_newc(gzip.decompress((LAB / "downloads/initramfs-virt").read_bytes())):
        filename = Path(name).name
        if not module_files and filename in modules:
            entries.append(("modules/" + filename, stat.S_IFREG | 0o644, body, 0, 0))
            found.add(filename)
        if name == 'usr/bin/busybox':
            entries.append(('bin/busybox', stat.S_IFREG | 0o755, body, 0, 0))
            runtime.add('busybox')
        if name == 'usr/lib/ld-musl-aarch64.so.1':
            entries.append(('lib/ld-musl-aarch64.so.1', stat.S_IFREG | 0o755, body, 0, 0))
            runtime.add('musl')
    if found != modules:
        raise RuntimeError("Missing guest modules: " + str(modules - found))
    if runtime != {'busybox', 'musl'}:
        raise RuntimeError('Missing Alpine guest runtime: ' + str(runtime))
    path = LAB / "smoke-initramfs.cpio.gz"
    path.write_bytes(gzip.compress(newc(entries), mtime=0))
    (LAB / "guest-init.sh").write_text(script)
    return path


def free_port():
    with socket.socket() as stream:
        stream.bind(("127.0.0.1", 0))
        return stream.getsockname()[1]


def qmp(path, execute):
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(5)
        stream.connect(str(path))
        with stream.makefile("rwb") as channel:
            json.loads(channel.readline())
            for request in ({"execute": "qmp_capabilities"}, {"execute": execute}):
                channel.write(json.dumps(request).encode() + b"\n")
                channel.flush()
                while True:
                    response = json.loads(channel.readline())
                    if "return" in response:
                        break
                    if "error" in response:
                        raise RuntimeError(response)
            return response["return"]


def snapshot():
    before = json.loads((LAB / "host-before.json").read_text())
    state = {"time": dt.datetime.now(dt.timezone.utc).isoformat(),
             "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
             "cmdline": Path("/proc/cmdline").read_text().strip(),
             "dpkgStatusSha256": hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).hexdigest(),
             "driverBindings": {b: (Path("/sys/bus/pci/devices") / b / "driver").resolve().name for b in before["driverBindings"]},
             "iommuGroups": len(list(Path("/sys/kernel/iommu_groups").glob("*"))), "commands": {}}
    commands = {"corex": ["ixsmi"], "mlu": ["cnmon"],
                "pods": ["kubectl", "--request-timeout=10s", "-n", "accelerator-system", "get", "pods", "-o", "json"],
                "endpoints": ["kubectl", "--request-timeout=10s", "get", "acceleratorendpoints", "-o", "json"],
                "links": ["ip", "-j", "link"], "routes": ["ip", "-j", "route"]}
    for key, args in commands.items():
        result = subprocess.run(args, text=True, capture_output=True, timeout=20)
        state["commands"][key] = {"exitCode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
    return state


def host_checks(before, after):
    checks = {key: before[key] == after[key] for key in ("bootId", "cmdline", "dpkgStatusSha256", "driverBindings", "iommuGroups")}
    for key in ("links", "routes"):
        checks[key] = json.loads(before["commands"][key]["stdout"]) == json.loads(after["commands"][key]["stdout"])
    def pods(state):
        return {p["metadata"]["uid"]: {"name": p["metadata"]["name"], "phase": p["status"]["phase"],
                "containers": [(c["name"], c["restartCount"], c["ready"]) for c in p["status"].get("containerStatuses", [])]}
                for p in json.loads(state["commands"]["pods"]["stdout"])["items"]}
    checks["existingPodsUnchanged"] = pods(before) == pods(after)
    checks["deviceToolsHealthy"] = all(after["commands"][key]["exitCode"] == 0 for key in ("corex", "mlu"))
    endpoints = json.loads(after["commands"]["endpoints"]["stdout"])["items"]
    checks["runtimeEndpointsHealthy"] = len(endpoints) == 2 and all(e.get("status", {}).get("health") == "Healthy" for e in endpoints)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--accel', choices=['kvm', 'tcg'], default='kvm')
    args = parser.parse_args()
    boot = json.loads((LAB / 'boot-config.json').read_text()) if (LAB / 'boot-config.json').exists() else {}
    initrd = make_initramfs(boot)
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = ":".join(str(ROOT / p) for p in ("usr/lib/aarch64-linux-gnu", "lib/aarch64-linux-gnu"))
    env["QEMU_MODULE_DIR"] = str(ROOT / "usr/lib/aarch64-linux-gnu/qemu")
    api = None
    if args.accel == 'kvm':
        fd = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
        try:
            api = fcntl.ioctl(fd, 0xAE00, 0)
        finally:
            os.close(fd)
        assert api == 12
    sockets = Path(tempfile.mkdtemp(prefix="vm-smoke-"))
    peers = [free_port(), free_port()]
    token = secrets.token_hex(8)
    vms = []
    summary = {"startedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "accelerator": args.accel,
               "kvmApiVersion": api, "perVm": {"vcpus": 1, "memoryMiB": 256},
               "guestBootConfig": boot,
               "devicePassthrough": False, "hostFilesystemSharing": False, "vms": [], "errors": []}
    try:
        for index, name in enumerate(("vm1-client", "vm2-corex", "vm3-mlu"), 1):
            port = free_port()
            qmp_path = sockets / f"{index}.qmp"
            argv = ["nice", "-n", "10", str(ROOT / "usr/bin/qemu-system-aarch64"),
                    "-name", name, "-no-user-config", "-nodefaults", "-machine", "virt,gic-version=" + ('host' if args.accel == 'kvm' else '3'),
                    "-accel", args.accel, "-cpu", 'host' if args.accel == 'kvm' else 'cortex-a57', "-smp", "1", "-m", "256",
                    "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
                    "-L", str(ROOT / "usr/share/qemu"), "-kernel", boot.get('kernel', str(LAB / "downloads/Image")),
                    "-initrd", str(initrd), "-append", boot.get('kernelArguments', 'console=ttyAMA0 rdinit=/init panic=-1 loglevel=4') + f" vm_name={name} test_token={token}",
                    "-qmp", f"unix:{qmp_path},server=on,wait=off",
                    "-netdev", f"user,id=mgmt,restrict=on,ipv6=off,hostfwd=tcp:127.0.0.1:{port}-:8080",
                    "-device", f"virtio-net-device,netdev=mgmt,mac=52:54:00:77:00:0{index}",
                    "-object", "rng-random,id=rng0,filename=/dev/urandom", "-device", "virtio-rng-device,rng=rng0"]
            peer_configs = ((1, "listen", peers[0], 1), (2, "listen", peers[1], 1)) if index == 1 else ((index - 1, "connect", peers[index - 2], index),)
            for number, action, peer_port, mac_suffix in peer_configs:
                argv += ["-netdev", f"socket,id=peer{number},{action}=127.0.0.1:{peer_port}",
                         "-device", f"virtio-net-device,netdev=peer{number},mac=52:54:00:77:0{number}:0{mac_suffix}"]
            log_path = LOGS / (name + ".serial.log")
            log = log_path.open("wb")
            process = subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
            vm = {"name": name, "port": port, "qmp": qmp_path, "process": process, "log": log, "logPath": log_path}
            vms.append(vm)
            summary["vms"].append({"name": name, "pid": process.pid, "loopbackHttpPort": port, "command": argv})
            deadline = time.monotonic() + 15
            actual_kvm = None
            while actual_kvm is None:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"{name} did not start; inspect {log_path}")
                try:
                    actual_kvm = qmp(qmp_path, "query-kvm")
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(0.1)
            summary["vms"][-1]["qmpKvm"] = actual_kvm
            assert actual_kvm["enabled"] == (args.accel == 'kvm'), actual_kvm
            print("STARTED", name, "pid", process.pid, "KVM", actual_kvm, flush=True)

        for vm, record in zip(vms, summary["vms"]):
            deadline = time.monotonic() + 75
            while True:
                if vm["process"].poll() is not None:
                    raise RuntimeError(vm["name"] + " exited before HTTP identity was readable")
                try:
                    with HTTP.open(f"http://127.0.0.1:{vm['port']}/state.json", timeout=2) as response:
                        identity = json.load(response)
                    break
                except Exception:
                    if time.monotonic() > deadline:
                        raise RuntimeError(vm["name"] + " HTTP identity timed out")
                    time.sleep(0.2)
            expected = hashlib.sha256(f"{vm['name']}:{token}:device-free-vm-smoke\n".encode()).hexdigest()
            assert identity["name"] == vm["name"] and identity["token"] == token
            assert identity["architecture"] == "aarch64" and identity["cpuSum"] == 50005000
            assert identity["sha256"] == expected
            assert identity["acceleratorPciDevices"] == identity["acceleratorDeviceNodes"] == 0
            record["identity"] = identity
            record["status"] = "PASS"
            print("GUEST_VERIFIED", vm["name"], identity["kernel"], identity["bootId"], flush=True)
        assert len({record["identity"]["bootId"] for record in summary["vms"]}) == 3

        client = vms[0]
        client["process"].stdin.write(b"peers\n")
        client["process"].stdin.flush()
        deadline = time.monotonic() + 35
        while "VM_PEERS_DONE" not in client["logPath"].read_text(errors="replace"):
            if time.monotonic() > deadline:
                raise RuntimeError("Guest-to-guest HTTP test timed out")
            time.sleep(0.2)
        peer_results = []
        for line in client["logPath"].read_text(errors="replace").splitlines():
            if line.startswith("VM_PEER "):
                _, address, body = line.split(" ", 2)
                peer_results.append({"address": address, "identity": json.loads(body)})
        assert {p["identity"]["name"] for p in peer_results} == {"vm2-corex", "vm3-mlu"}, peer_results
        assert all(p["identity"]["token"] == token for p in peer_results)
        summary["guestToGuestHttp"] = peer_results
        print("GUEST_TO_GUEST_HTTP PASS: vm1 -> vm2, vm1 -> vm3", flush=True)
    except Exception as error:
        summary["errors"].append(str(error))
        print("SMOKE_ERROR", repr(error), flush=True)
    finally:
        for vm, record in zip(vms, summary["vms"]):
            process = vm["process"]
            if process.poll() is None:
                try:
                    process.stdin.write(b"shutdown\n")
                    process.stdin.flush()
                    process.wait(timeout=15)
                    record["gracefulShutdown"] = process.returncode == 0 and "VM_SHUTDOWN " in vm["logPath"].read_text(errors="replace")
                except Exception:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                    record["gracefulShutdown"] = False
            else:
                record["gracefulShutdown"] = False
            record["exitCode"] = process.returncode
            vm["log"].close()
            if process.stdin:
                try:
                    process.stdin.close()
                except BrokenPipeError:
                    pass
            for path in (vm["qmp"],):
                if path.exists():
                    path.unlink()
        sockets.rmdir()
        after = snapshot()
        (LAB / "host-after.json").write_text(json.dumps(after, ensure_ascii=False, indent=2) + "\n")
        summary["hostChecks"] = host_checks(json.loads((LAB / "host-before.json").read_text()), after)
        summary["allVmProcessesStopped"] = all(v["process"].poll() is not None for v in vms)
        summary["finishedAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
        summary["status"] = "PASS" if (not summary["errors"] and len(summary["vms"]) == 3
            and all(v.get("status") == "PASS" and v.get("gracefulShutdown") for v in summary["vms"])
            and all(summary["hostChecks"].values()) and summary["allVmProcessesStopped"]) else "FAIL"
        (LAB / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        print("RESULT", summary["status"], json.dumps(summary["hostChecks"]), flush=True)
    return 0 if summary["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
