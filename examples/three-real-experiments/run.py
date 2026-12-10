#!/usr/bin/env python3
"""Three independently runnable hardware demonstrations with captured evidence."""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import textwrap
import subprocess
import sys
import time
import urllib.request
import uuid


ROOT = Path(os.environ.get("PLATFORM_REPO", Path(__file__).resolve().parents[2])).resolve()
DEFAULT_BUNDLE = ROOT / "dist/k3s-correctness-20261119-v2"
DRIVERS = {
    "corex": {
        "devices": ["iluvatar0"],
        "command": ["/opt/workload/driver_smoke_app", "/opt/workload/driver_kernel.cubin"],
        "numerical": "DRIVER_SMOKE_NUMERICAL=PASS bytes=256",
        "patterns": [r"DRIVER_SHIM_PASS ", r"kind=H2D .*result=PASS", r"kind=D2H .*result=PASS"],
        "calculation": "driver_add; 256 bytes; CPU reference checked byte by byte",
    },
    "mlu": {
        "devices": ["cambricon_ctl", "cambricon_dev0", "cambricon_gdr", "cambricon_ipcm0"],
        "command": ["/opt/workload/mlu-remote-custom-kernel-test"],
        "numerical": "MLU_SMOKE_NUMERICAL=PASS elements=1024",
        "patterns": [r"^PASS preset BANG vector_add module=\d+ kernel=\d+$"],
        "calculation": "BANG vector_add; 1024 float elements; CPU reference a[i]+b[i]",
    },
}
NO_DEVICES = """for device in /dev/nvidia* /dev/iluvatar* /dev/cambricon* /dev/cndrv* /dev/mlu* /dev/davinci* /dev/ascend*; do
  if [ -e "$device" ]; then echo "FAIL local accelerator visible: $device"; exit 80; fi
done
echo LOCAL_ACCELERATOR_DEVICES=NONE
"""


def run(command, timeout=45, check=True):
    result = subprocess.run(list(map(str, command)), text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(shlex.join(list(map(str, command))) + "\n" + result.stderr + result.stdout)
    return result


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def wait(description, predicate, seconds=60, interval=.25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(description)


def numerical_check(text, driver, code):
    info = DRIVERS[driver]
    if code != 0 or info["numerical"] not in text or "LOCAL_ACCELERATOR_DEVICES=NONE" not in text:
        raise ValueError(f"{driver}: missing numerical/device proof or exitCode={code}")
    if any(not re.search(pattern, text, re.MULTILINE) for pattern in info["patterns"]):
        raise ValueError(driver + ": missing kernel/transfer verification")
    if re.search(r"NUMERICAL=FAIL|kernel mismatch|^FAIL\b", text, re.MULTILINE):
        raise ValueError(driver + ": workload reported a failure")


def screenshot(folder, lines):
    text = "\n".join(["========== 报告截图区 ==========", *lines, f"EVIDENCE_DIR={folder}"]) + "\n"
    (folder / "REPORT_SUMMARY.txt").write_text(text)
    rendered = ["REAL HARDWARE EXPERIMENT | EVIDENCE SUMMARY", ""]
    for line in lines:
        rendered.extend(textwrap.wrap(line, width=112, break_long_words=True, break_on_hyphens=False) or [""])
    rendered.extend(["", f"EVIDENCE_DIR={folder}"])
    width, top, row, height = 1800, 140, 38, 180 + len(rendered) * 38
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
           f'<rect width="{width}" height="{height}" fill="#101827"/>',
           f'<rect x="0" y="0" width="{width}" height="12" fill="#27c2a0"/>',
           '<text x="48" y="70" fill="#9fb4ca" font-family="DejaVu Sans" font-size="20">REAL HARDWARE EXPERIMENT REPORT</text>']
    for index, line in enumerate(rendered):
        if not line:
            continue
        color = "#61e2bf" if line == "RESULT=PASS" else "#f4f7fb"
        weight = "700" if line == "RESULT=PASS" else "400"
        svg.append(f'<text x="48" y="{top + index * row}" fill="{color}" font-family="DejaVu Sans Mono" font-size="22" font-weight="{weight}">{html_escape(line)}</text>')
    svg.append("</svg>")
    svg_path = folder / "REPORT_SUMMARY.svg"
    png_path = folder / "REPORT_SUMMARY.png"
    svg_path.write_text("\n".join(svg) + "\n")
    renderer = shutil.which("convert")
    if renderer:
        rendered_png = subprocess.run([renderer, str(svg_path), str(png_path)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if rendered_png.returncode:
            (folder / "screenshot-render-error.txt").write_text(rendered_png.stderr)
    print("\n" + text, flush=True)


def html_escape(value):
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def observe(gateway, port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://{gateway}:{port}/v1/observation", timeout=2) as response:
        return json.load(response)


def kube_json(*args, timeout=45):
    return json.loads(run(["kubectl", *args], timeout=timeout).stdout)


def inspect(name):
    return json.loads(run(["docker", "inspect", name]).stdout)[0]


def endpoint_claims(endpoint_name):
    items = kube_json("get", "leases", "-A", "-l",
                      "accelerator.qcrs.io/claim-type=remote-endpoint", "-o", "json")["items"]
    return [item for item in items
            if item.get("metadata", {}).get("annotations", {}).get("accelerator.qcrs.io/endpoint") == endpoint_name]


def runtime_snapshot_wait(gateway, port, driver, sessions, description, seconds=30):
    expected_driver = driver + "-remote"
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        try:
            last = observe(gateway, port)
            if (last.get("driver") == expected_driver and last.get("healthy") is True
                    and int(last.get("capacity", 0)) > 0
                    and int(last.get("activeSessions", -1)) == sessions
                    and int(last.get("cleanupErrors", -1)) == 0):
                return last
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(.1)
    raise TimeoutError(f"{description}; last_observation={last}")


def runtime_endpoint_available(endpoint, claim_list, k3s):
    status = endpoint.get("status", {})
    return (k3s.observed_idle(endpoint) and int(status.get("available") or 0) > 0
            and int(status.get("reserved") or 0) == 0 and not claim_list)


def runtime_experiment(args, folder):
    driver = args.driver
    info = DRIVERS[driver]
    endpoint_name = driver + "-remote-server"
    server_image_tag = args.server_image or endpoint_name + ":arm64-observed-v4"
    images = {
        "server": server_image_tag,
        "runtime": args.client_image or driver + "-remote-client:arm64-observed-v1",
        "workload": args.workload_image or driver + "-workload:arm64-observed-v1",
    }
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    containers = []
    volume = None
    port_forward = None
    port_forward_file = None
    cleanup_errors = []
    result = None
    server_log_baseline = ""
    k3s = load_suite()

    try:
        print(f"\n[1/6] {driver.upper()} images, Endpoint observation, and real device mapping", flush=True)
        bundle_path = args.bundle / "bundle.json"
        bundle = json.loads(bundle_path.read_text())
        bundle_images = bundle["images"]
        image_info = {}
        for role in ("runtime", "workload"):
            tag = images[role]
            image_info[role] = json.loads(run(["docker", "image", "inspect", tag]).stdout)[0]
            entry = bundle_images.get(tag.removeprefix("docker.io/library/"))
            if not entry or image_info[role]["Id"] != entry.get("dockerImageID"):
                raise ValueError(f"{role} Docker image does not match delivery bundle: {tag}")
            if image_info[role]["Architecture"] != "arm64":
                raise ValueError(f"{role} image is not ARM64: {tag}")
            print(f"IMAGE role={role} ref={tag} dockerImageID={image_info[role]['Id']} arch=arm64")

        endpoint = kube_json("get", "acceleratorendpoint/" + endpoint_name, "-o", "json")
        if endpoint["spec"]["runtime"]["driver"] != driver + "-remote":
            raise ValueError("Endpoint runtime driver does not match the requested experiment")
        server_selector = "app.kubernetes.io/name=" + endpoint_name
        server_pods = kube_json("get", "pods", "-n", "accelerator-system", "-l", server_selector, "-o", "json")["items"]
        ready_pods = [pod for pod in server_pods
                      if pod.get("status", {}).get("phase") == "Running"
                      and any(c.get("type") == "Ready" and c.get("status") == "True"
                              for c in pod.get("status", {}).get("conditions", []))]
        if len(ready_pods) != 1:
            raise ValueError(f"expected one Ready server Pod for {endpoint_name}, found {len(ready_pods)}")
        server_pod = ready_pods[0]
        server_container = next((c for c in server_pod["spec"]["containers"] if c["name"] == "server"), None)
        if not server_container:
            raise ValueError("remote server Pod has no server container")
        server_status = next((c for c in server_pod.get("status", {}).get("containerStatuses", [])
                              if c["name"] == "server"), None)
        if not server_status:
            raise ValueError("remote server container has no runtime image identity")
        actual_server_ref = server_container["image"]
        if args.server_image and actual_server_ref.removeprefix("docker.io/library/") != args.server_image.removeprefix("docker.io/library/"):
            raise ValueError(f"requested server image {args.server_image} differs from running server {actual_server_ref}")
        server_bundle = bundle_images.get(actual_server_ref.removeprefix("docker.io/library/"))
        actual_server_digest = server_status.get("imageID", "").rsplit("@", 1)[-1]
        if not server_bundle or actual_server_digest != server_bundle.get("configDigest"):
            raise ValueError("running server image digest does not match the selected delivery bundle")
        image_info["server"] = {"ref": actual_server_ref, "imageID": actual_server_digest,
                                 "pod": server_pod["metadata"]["name"], "bundleConfigDigest": server_bundle["configDigest"]}
        print(f"IMAGE role=server ref={actual_server_ref} runtimeImageID={actual_server_digest} arch=arm64 pod={server_pod['metadata']['name']}")

        expected_devices = ["/dev/" + name for name in info["devices"]]
        host_paths = [volume_spec.get("hostPath", {}).get("path")
                      for volume_spec in server_pod["spec"].get("volumes", [])]
        mounts = [mount.get("mountPath") for mount in server_container.get("volumeMounts", [])]
        for device in expected_devices:
            if not Path(device).is_char_device():
                raise ValueError("physical server device node is missing: " + device)
            if device not in host_paths or device not in mounts:
                raise ValueError("remote server Pod does not mount the physical device: " + device)
        if not server_container.get("securityContext", {}).get("privileged", False):
            raise ValueError("remote server container is not granted the configured device access")
        server_ip = server_pod["status"].get("podIP")
        if not server_ip:
            raise ValueError("remote server Pod has no IP address")
        print("SERVER_DEVICE_MAPPING=" + ",".join(expected_devices))
        print(f"SERVER_POD_IP={server_ip} SERVER_NODE={server_pod['spec'].get('nodeName')} SERVER_PRIVILEGED=true")

        before_claims = endpoint_claims(endpoint_name)
        if not runtime_endpoint_available(endpoint, before_claims, k3s):
            status = endpoint.get("status", {})
            raise ValueError("Endpoint is not currently allocatable: " + json.dumps({
                "health": status.get("health"), "confidence": status.get("confidence"),
                "sessions": status.get("activeSessions"), "reserved": status.get("reserved"),
                "available": status.get("available"), "claims": len(before_claims)}, ensure_ascii=False))
        baseline_logs = run(["kubectl", "-n", "accelerator-system", "logs",
                             server_pod["metadata"]["name"], "-c", "server"], check=False)
        if baseline_logs.returncode:
            raise RuntimeError("cannot capture the remote server log baseline: " + baseline_logs.stderr.strip())
        server_log_baseline = baseline_logs.stdout
        (folder / "server-before.log").write_text(server_log_baseline)
        write(folder / "endpoint-before.json", endpoint)
        write(folder / "server-pod.json", server_pod)
        write(folder / "images.json", image_info)
        print(f"CAN_OCCUPY_BEFORE=YES health={endpoint['status'].get('health')} confidence={endpoint['status'].get('confidence')} "
              f"sessions={endpoint['status'].get('activeSessions', 0)} reserved={endpoint['status'].get('reserved', 0)} "
              f"available={endpoint['status'].get('available')} claims={len(before_claims)}")

        bridge = json.loads(run(["docker", "network", "inspect", "bridge"]).stdout)[0]
        gateway = bridge["IPAM"]["Config"][0]["Gateway"]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((gateway, 0))
            data_port = sock.getsockname()[1]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((gateway, 0))
            observation_port = sock.getsockname()[1]
        while observation_port == data_port:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((gateway, 0))
                observation_port = sock.getsockname()[1]
        port_forward_file = (folder / "port-forward.log").open("w")
        port_forward = subprocess.Popen(
            ["kubectl", "-n", "accelerator-system", "port-forward", "--address", gateway,
             "pod/" + server_pod["metadata"]["name"], f"{data_port}:50051", f"{observation_port}:50052"],
            stdout=port_forward_file, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 20
        runtime_before = None
        while time.monotonic() < deadline:
            if port_forward.poll() is not None:
                raise RuntimeError("kubectl port-forward exited; see port-forward.log")
            try:
                runtime_before = observe(gateway, observation_port)
                if runtime_before.get("driver") == driver + "-remote":
                    break
            except (OSError, ValueError, KeyError, TypeError):
                pass
            time.sleep(.2)
        if not runtime_before or runtime_before.get("driver") != driver + "-remote":
            raise TimeoutError("remote runtime observation API did not become reachable")
        if (runtime_before.get("healthy") is not True or int(runtime_before.get("activeSessions", -1)) != 0
                or int(runtime_before.get("capacity", 0)) < 1 or int(runtime_before.get("cleanupErrors", -1)) != 0):
            raise ValueError("remote runtime is not healthy and session-free: " + json.dumps(runtime_before))
        write(folder / "observation-before.json", runtime_before)
        print(f"RUNTIME_OBSERVATION_BEFORE=healthy:{str(runtime_before['healthy']).lower()} "
              f"capacity:{runtime_before['capacity']} activeSessions:{runtime_before['activeSessions']} "
              f"cleanupErrors:{runtime_before['cleanupErrors']}")
        print(f"TOPOLOGY=client Docker bridge -> {gateway}:{data_port} port-forward -> server Pod {server_ip}:50051 -> real accelerator")

        print(f"\n[2/6] Prepare {driver.upper()} runtime libraries and a live remote-session probe", flush=True)
        volume = "acp-demo-" + driver + "-lib-" + uuid.uuid4().hex[:8]
        volume = run(["docker", "volume", "create", volume]).stdout.strip()
        runtime_root = f"/opt/{driver}-remote/lib"
        run(["docker", "run", "--rm", "--pull=never", "--network=none", "-v", volume + ":/runtime",
             images["runtime"], "/bin/cp", "-a", runtime_root + "/.", "/runtime/"])
        mount = "/opt/accelerator/" + driver
        library_path = mount if driver == "corex" else ":".join([mount, mount + "/shim", mount + "/driver-shim"])

        probe = "acp-demo-" + driver + "-probe-" + uuid.uuid4().hex[:8]
        if driver == "corex":
            probe_script = (NO_DEVICES + f"\necho SESSION_PROBE_CLIENT_DEVICES=NONE\n"
                            f"exec 3<>/dev/tcp/host.docker.internal/{data_port}\n"
                            "echo SESSION_PROBE_CONNECTED=YES\nsleep 20\n")
            probe_command = ["/bin/bash", "-ec", probe_script]
            probe_env = []
            probe_mounts = []
        else:
            runtime_root_path = Path(args.mlu_runtime_root).resolve()
            header = runtime_root_path / "include/remote_cnrt.h"
            archive = runtime_root_path / "build/libmlu_remote_client.a"
            if not header.is_file() or not archive.is_file():
                raise FileNotFoundError(f"MLU session probe needs {header} and {archive}; set --mlu-runtime-root")
            session_probe_binary = folder / "mlu-session-probe"
            build = run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                         "-I" + str(runtime_root_path / "include"), "-o", session_probe_binary,
                         ROOT / "examples/three-real-experiments/mlu_session_probe.c", archive, "-pthread"],
                        timeout=60, check=False)
            (folder / "mlu-session-probe-build.stdout").write_text(build.stdout)
            (folder / "mlu-session-probe-build.stderr").write_text(build.stderr)
            if build.returncode:
                raise RuntimeError("failed to build the real MLU Runtime session probe: " + build.stderr.strip())
            probe_mounts = ["-v", volume + ":" + mount + ":ro"]
            probe_env = ["-e", "MLU_REMOTE_HOST=host.docker.internal", "-e", "MLU_REMOTE_PORT=" + str(data_port),
                         "-e", "LD_LIBRARY_PATH=" + library_path]
            probe_script = (NO_DEVICES + "\necho SESSION_PROBE_CLIENT_DEVICES=NONE\nexec \"$@\"\n")
            probe_command = ["/bin/bash", "-ec", probe_script, "bash", "/opt/workload/mlu-session-probe", "20"]
            write(folder / "mlu-session-probe-build.json", {"compiler": run(["cc", "--version"]).stdout.splitlines()[0],
                  "source": str(ROOT / "examples/three-real-experiments/mlu_session_probe.c"),
                  "sourceSha256": hashlib.sha256((ROOT / "examples/three-real-experiments/mlu_session_probe.c").read_bytes()).hexdigest(),
                  "runtimeRoot": str(runtime_root_path), "binary": str(session_probe_binary),
                  "binarySha256": hashlib.sha256(session_probe_binary.read_bytes()).hexdigest()})
            (folder / "session-probe.stdout").write_text("")
        command = ["docker", "create", "--pull=never", "--name", probe, "--network", "bridge",
                   "--add-host", f"host.docker.internal:{gateway}", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", *probe_mounts, *probe_env, images["workload"],
                   *probe_command]
        run(command)
        containers.append(probe)
        if driver == "mlu":
            run(["docker", "cp", str(session_probe_binary), f"{probe}:/opt/workload/mlu-session-probe"])
        probe_spec = inspect(probe)
        if probe_spec["HostConfig"].get("Privileged") or probe_spec["HostConfig"].get("Devices"):
            raise ValueError("session probe unexpectedly has host accelerator access")
        run(["docker", "start", probe])
        busy = None
        probe_deadline = time.monotonic() + 35
        while time.monotonic() < probe_deadline:
            probe_state = inspect(probe)["State"]
            try:
                observed = observe(gateway, observation_port)
            except (OSError, ValueError, KeyError, TypeError):
                observed = None
            if observed and int(observed.get("activeSessions", -1)) == 1:
                busy = observed
            if not probe_state.get("Running"):
                break
            time.sleep(.1)
        probe_info = inspect(probe)
        probe_logs = run(["docker", "logs", probe], check=False)
        (folder / "session-probe.stdout").write_text(probe_logs.stdout)
        (folder / "session-probe.stderr").write_text(probe_logs.stderr)
        if probe_info["State"].get("Running") or probe_info["State"].get("ExitCode") != 0 or not busy or "LOCAL_ACCELERATOR_DEVICES=NONE" not in probe_logs.stdout:
            raise ValueError("real session probe failed to prove a no-device client, active session, and clean disconnect")
        if driver == "mlu" and ("MLU_SESSION_PROBE_CONNECTED=YES" not in probe_logs.stdout
                                 or "MLU_SESSION_PROBE_CLOSED=YES" not in probe_logs.stdout):
            raise ValueError("MLU live-session probe did not complete a real Runtime context and disconnect")
        write(folder / "observation-session-probe.json", busy)
        unavailable_endpoint = None
        endpoint_deadline = time.monotonic() + 30
        while time.monotonic() < endpoint_deadline:
            candidate = kube_json("get", "acceleratorendpoint/" + endpoint_name, "-o", "json")
            condition = next((item for item in candidate.get("status", {}).get("conditions", [])
                              if item.get("type") == "Ready"), {})
            status = candidate.get("status", {})
            if (status.get("confidence") == "Observed" and int(status.get("activeSessions") or 0) > 0
                    and int(status.get("reserved") or 0) == 0 and int(status.get("available") or 0) == 0
                    and condition.get("status") == "False"):
                unavailable_endpoint = candidate
                break
            time.sleep(.5)
        if unavailable_endpoint is None:
            raise TimeoutError("control plane did not block Endpoint allocation while a real unclaimed runtime session was active")
        write(folder / "endpoint-during-session.json", unavailable_endpoint)
        print(f"SESSION_PROBE=real_Runtime_context runtimeActiveSessions={busy['activeSessions']} "
              f"PLATFORM_CAN_OCCUPY=NO health={unavailable_endpoint['status'].get('health')} "
              f"reason={unavailable_endpoint['status'].get('reason')} reserved={int(unavailable_endpoint['status'].get('reserved') or 0)} "
              f"available={int(unavailable_endpoint['status'].get('available') or 0)} claims=0")
        runtime_after_probe = runtime_snapshot_wait(gateway, observation_port, driver, 0,
                                                    "runtime session did not clear after TCP probe", 35)
        endpoint_after_probe = None
        release_deadline = time.monotonic() + 90
        after_probe_claims = []
        while time.monotonic() < release_deadline:
            endpoint_after_probe = kube_json("get", "acceleratorendpoint/" + endpoint_name, "-o", "json")
            after_probe_claims = endpoint_claims(endpoint_name)
            if runtime_endpoint_available(endpoint_after_probe, after_probe_claims, k3s):
                break
            time.sleep(1)
        if endpoint_after_probe is None or not runtime_endpoint_available(endpoint_after_probe, after_probe_claims, k3s):
            raise TimeoutError("Endpoint did not become allocatable after real session cleanup")
        write(folder / "observation-after-probe.json", runtime_after_probe)
        write(folder / "endpoint-after-probe.json", endpoint_after_probe)
        print(f"AFTER_PROBE runtimeActiveSessions={runtime_after_probe['activeSessions']} "
              f"PLATFORM_CAN_OCCUPY=YES available={endpoint_after_probe['status'].get('available')} "
              f"claims={len(after_probe_claims)}")

        print(f"\n[3/6] Run the real {driver.upper()} numerical workload in a no-device client", flush=True)
        env = ["-e", driver.upper() + "_REMOTE_HOST=host.docker.internal",
               "-e", driver.upper() + "_REMOTE_PORT=" + str(data_port),
               "-e", "LD_LIBRARY_PATH=" + library_path]
        if driver == "corex":
            env += ["-e", "COREX_SMOKE_TRACE=1"]
        else:
            env += ["-e", f"LD_PRELOAD={mount}/shim/libcnrt.so:{mount}/driver-shim/libcndrv.so"]
        client = "acp-demo-" + driver + "-client-" + uuid.uuid4().hex[:8]
        client_script = (NO_DEVICES + f"\necho REMOTE_ENDPOINT=host.docker.internal:{data_port}\n"
                         "if \"$@\"; then rc=0; else rc=$?; fi\n"
                         "echo REMOTE_WORKLOAD_EXIT=$rc\nsleep 2\nexit $rc\n")
        run(["docker", "create", "--pull=never", "--name", client, "--network", "bridge",
             "--add-host", f"host.docker.internal:{gateway}", "--cap-drop=ALL",
             "--security-opt=no-new-privileges", "-v", volume + ":" + mount + ":ro", *env,
             images["workload"], "/bin/bash", "-ec", client_script, "bash", *info["command"]])
        containers.append(client)
        client_spec = inspect(client)
        if client_spec["HostConfig"].get("Privileged") or client_spec["HostConfig"].get("Devices"):
            raise ValueError("workload client unexpectedly has host accelerator access")
        if client_spec["Image"] != image_info["workload"]["Id"]:
            raise ValueError("workload container image ID differs from the inspected image")
        mounts_seen = client_spec.get("Mounts", [])
        if not any(m.get("Destination") == mount and m.get("RW") is False for m in mounts_seen):
            raise ValueError("client runtime libraries are not mounted read-only")
        run(["docker", "start", client])
        client_info = None
        client_ip = None
        during = []
        client_deadline = time.monotonic() + 120
        while time.monotonic() < client_deadline:
            client_info = inspect(client)
            sample = observe(gateway, observation_port)
            during.append(sample)
            network_info = client_info.get("NetworkSettings", {}).get("Networks", {}).get("bridge", {})
            client_ip = network_info.get("IPAddress") or client_ip
            if not client_info["State"].get("Running"):
                break
            time.sleep(.1)
        else:
            raise TimeoutError("remote numerical workload exceeded 120 seconds")
        client_logs = run(["docker", "logs", client])
        (folder / "client.stdout").write_text(client_logs.stdout)
        (folder / "client.stderr").write_text(client_logs.stderr)
        write(folder / "client.json", client_info)
        write(folder / "observation-during-kernel.json", during)
        code = int(client_info["State"].get("ExitCode", -1))
        text = client_logs.stdout + client_logs.stderr
        numerical_check(text, driver, code)
        for line in text.splitlines():
            if any(marker in line for marker in ("LOCAL_ACCELERATOR_DEVICES=NONE", "REMOTE_ENDPOINT=", "NUMERICAL=", "DRIVER_SHIM_PASS", "PASS preset")):
                print(line)
        if not client_ip:
            raise ValueError("Docker did not report a client bridge IP")
        print(f"CLIENT_IP={client_ip} CLIENT_PRIVILEGED=false CLIENT_DEVICE_MAPPINGS=NONE CLIENT_EXIT_CODE={code}")
        maximum_sessions = max([int(item.get("activeSessions", 0)) for item in during] or [0])
        print(f"RUNTIME_MAX_ACTIVE_SESSIONS_DURING_KERNEL={maximum_sessions}")

        runtime_after = runtime_snapshot_wait(gateway, observation_port, driver, 0,
                                              "runtime did not return to zero sessions after the kernel", 45)
        after_endpoint = None
        after_claims = []
        final_deadline = time.monotonic() + 90
        while time.monotonic() < final_deadline:
            after_endpoint = kube_json("get", "acceleratorendpoint/" + endpoint_name, "-o", "json")
            after_claims = endpoint_claims(endpoint_name)
            if runtime_endpoint_available(after_endpoint, after_claims, k3s):
                break
            time.sleep(1)
        if not after_endpoint or not runtime_endpoint_available(after_endpoint, after_claims, k3s):
            raise TimeoutError("Endpoint health, session count, and allocation ledger did not return to available")
        write(folder / "observation-after-kernel.json", runtime_after)
        write(folder / "endpoint-after.json", after_endpoint)
        print(f"CAN_OCCUPY_AFTER_TEST=YES health={after_endpoint['status'].get('health')} "
              f"sessions={after_endpoint['status'].get('activeSessions', 0)} reserved={after_endpoint['status'].get('reserved', 0)} "
              f"available={after_endpoint['status'].get('available')} claims={len(after_claims)}")

        server_after = run(["kubectl", "-n", "accelerator-system", "logs",
                            server_pod["metadata"]["name"], "-c", "server"], check=False)
        if server_after.returncode:
            raise RuntimeError("cannot read the remote server's real container log: " + server_after.stderr.strip())
        current_server_logs = server_after.stdout
        session_log = (current_server_logs[len(server_log_baseline):]
                       if current_server_logs.startswith(server_log_baseline) else current_server_logs)
        (folder / "server-after.log").write_text(current_server_logs)
        (folder / "server-session.log").write_text(session_log)
        expected_hardware = "iluvatar mr-v100" if driver == "corex" else "mlu370-s4"
        if expected_hardware not in current_server_logs.lower():
            raise ValueError("server log does not identify the expected physical accelerator: " + expected_hardware)
        if driver == "corex":
            has_real_session = "SESSION_ACCEPTED" in session_log and "LAUNCH_GENERIC" in session_log
            has_cleanup = "SESSION_CLEANUP_EMPTY=YES" in session_log
        else:
            has_real_session = session_log.count("native context created") >= 2
            has_cleanup = session_log.count("SESSION_CLEANUP_EMPTY") >= 2
        if not has_real_session or not has_cleanup:
            raise ValueError("server log delta lacks the real client session/kernel and cleanup evidence")
        write(folder / "result.json", {"result": "PASS", "driver": driver, "images": images,
              "clientExitCode": code, "numericalMarker": info["numerical"], "before": runtime_before,
              "sessionProbe": busy, "afterProbe": runtime_after_probe, "afterKernel": runtime_after,
              "endpointDuringSession": unavailable_endpoint, "endpointAfterProbe": endpoint_after_probe,
              "endpointAfter": after_endpoint, "serverPod": server_pod["metadata"]["name"],
              "serverPodIP": server_ip, "serverImageID": actual_server_digest,
              "serverDeviceMappings": expected_devices, "clientIP": client_ip,
              "clientPrivileged": False, "clientDeviceMappings": [], "maximumObservedSessionsDuringKernel": maximum_sessions})
        result = {"driver": driver, "images": images, "numericalMarker": info["numerical"],
                  "before": runtime_before, "busy": busy, "afterProbe": runtime_after_probe,
                  "endpointDuringSession": unavailable_endpoint, "endpointAfterProbe": endpoint_after_probe,
                  "afterKernel": runtime_after, "endpointAfter": after_endpoint,
                  "clientIP": client_ip, "maximumSessions": maximum_sessions, "clientExitCode": code,
                  "expectedHardware": expected_hardware, "serverPod": server_pod["metadata"]["name"],
                  "serverIP": server_ip, "serverImageID": actual_server_digest,
                  "serverDeviceMappings": expected_devices, "clientDeviceMappings": [],
                  "clientPrivileged": False, "imageInfo": image_info}
    finally:
        # Preserve server output before removing only this experiment's Docker resources.
        if "server_pod" in locals():
            server_logs = run(["kubectl", "-n", "accelerator-system", "logs",
                               server_pod["metadata"]["name"], "-c", "server"], check=False)
            if server_logs.returncode == 0:
                current = server_logs.stdout
                delta = current[len(server_log_baseline):] if current.startswith(server_log_baseline) else current
                (folder / "server-after.log").write_text(current)
                (folder / "server-session.log").write_text(delta)
            else:
                (folder / "server-log-error.txt").write_text(server_logs.stderr)
        for name in reversed(containers):
            logs = run(["docker", "logs", name], check=False)
            if logs.stdout or logs.stderr:
                (folder / (name + ".stdout")).write_text(logs.stdout)
                (folder / (name + ".stderr")).write_text(logs.stderr)
            removal = run(["docker", "rm", "--force", name], check=False)
            if removal.returncode:
                cleanup_errors.append(removal.stderr.strip())
        if volume:
            removal = run(["docker", "volume", "rm", volume], check=False)
            if removal.returncode:
                cleanup_errors.append(removal.stderr.strip())
        if port_forward and port_forward.poll() is None:
            port_forward.terminate()
            try:
                port_forward.wait(timeout=5)
            except subprocess.TimeoutExpired:
                port_forward.kill()
                port_forward.wait(timeout=5)
        if port_forward_file:
            port_forward_file.close()
        write(folder / "cleanup.json", {"errors": cleanup_errors, "containersRemoved": containers,
              "volumeRemoved": volume is not None, "portForwardStopped": port_forward is not None})
        if cleanup_errors and sys.exc_info()[0] is None:
            raise RuntimeError("experiment resource cleanup failed: " + repr(cleanup_errors))

    if result is None:
        raise RuntimeError("runtime experiment did not produce a result")
    if cleanup_errors:
        raise RuntimeError("experiment resource cleanup failed: " + repr(cleanup_errors))
    write(folder / "result.json", {"result": "PASS", **result})
    screenshot(folder, [f"EXPERIMENT={driver.upper()} Remote Runtime", "TOPOLOGY=No-device client -> isolated TCP port-forward -> accelerator server Pod",
                        f"SERVER_POD={result['serverPod']} SERVER_IP={result['serverIP']}",
                        f"SERVER_DEVICE_MOUNTS={','.join(result['serverDeviceMappings'])} SERVER_GPU_NPU={result['expectedHardware']}",
                        f"IMAGE_SERVER={images['server']} IMAGE_ID={result['imageInfo']['server']['imageID']}",
                        f"IMAGE_RUNTIME={images['runtime']} IMAGE_ID={result['imageInfo']['runtime']['Id']}",
                        f"IMAGE_WORKLOAD={images['workload']} IMAGE_ID={result['imageInfo']['workload']['Id']}",
                        "CLIENT_LOCAL_DEVICES=NONE CLIENT_DEVICE_MAPPINGS=NONE CLIENT_PRIVILEGED=false",
                        f"CAN_OCCUPY_BEFORE=YES capacity={result['before']['capacity']} activeSessions=0",
                        f"SESSION_PROBE activeSessions={result['busy']['activeSessions']} capacity={result['busy']['capacity']} PLATFORM_CAN_OCCUPY=NO",
                        f"CAN_OCCUPY_AFTER_PROBE=YES activeSessions={result['afterProbe']['activeSessions']} "
                        f"available={int(result['endpointAfterProbe']['status'].get('available') or 0)} claims=0",
                        info["numerical"], f"CLIENT_EXIT_CODE={result['clientExitCode']} MAX_KERNEL_SESSIONS={result['maximumSessions']}",
                        f"CAN_OCCUPY_AFTER_TEST=YES activeSessions={result['afterKernel']['activeSessions']} claims=0",
                        "RESULT=PASS"])

def load_suite():
    path = ROOT / "examples/remote-real-smoke/k3s_suite.py"
    spec = importlib.util.spec_from_file_location("presentation_k3s_suite", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def platform_experiment(args, folder):
    k3s = load_suite()
    # Reuse the acceptance harness's manifests, Pod isolation, image digest
    # checks and numerical/cleanup verifier.
    suite = k3s.Suite(folder / "k3s", args.bundle)
    driver = args.driver
    suite.templates = {driver: suite.templates[driver]}
    endpoint_name = driver + "-remote-server"

    def claims():
        return [c for c in json.loads(k3s.kubectl("get", "leases", "-A", "-l",
                "accelerator.qcrs.io/claim-type=remote-endpoint", "-o", "json"))["items"]
                if c["metadata"].get("annotations", {}).get("accelerator.qcrs.io/endpoint") == endpoint_name]

    def snapshot(label):
        endpoint = k3s.get("acceleratorendpoint/" + endpoint_name)
        held = claims()
        status = endpoint.get("status", {})
        available = k3s.observed_idle(endpoint) and status.get("available", 0) > 0 and not held
        state = {"stage": label, "endpoint": endpoint, "claims": held, "canAllocate": available}
        write(folder / (label + ".json"), state)
        print(f"{label.upper()} CAN_ALLOCATE={'YES' if available else 'NO'} "
              f"health={status.get('health', 'Unknown')} confidence={status.get('confidence', 'Unknown')} "
              f"sessions={status.get('activeSessions', 'Unknown')} reserved={status.get('reserved', 0)} "
              f"available={status.get('available', 0)} claims={len(held)}", flush=True)
        return state

    namespace_created = False
    succeeded = False
    try:
        print("\n[1/6] 检查集群、本地资源、镜像和 Endpoint 空闲状态", flush=True)
        suite.preflight()
        print("KUBE_CONTEXT=" + run(["kubectl", "config", "current-context"]).stdout.strip())
        print("LOCAL_ADVERTISED_ACCELERATORS=0 PLACEMENT=Auto ORDER=Local,Remote")
        before = snapshot("before")
        if not before["canAllocate"]:
            raise ValueError("Endpoint is not available for this experiment")
        objects = k3s.get("acceleratorendpoints")["items"]
        if len([o for o in objects if o["spec"]["runtime"]["driver"] == driver + "-remote"]) != 1:
            raise ValueError("demonstration requires exactly one Endpoint for this driver")
        k3s.kubectl("create", "namespace", suite.namespace)
        namespace_created = True
        print("NAMESPACE=" + suite.namespace)

        print("\n[2/6] 提交 A，观察 Auto 选择 Remote 和 RuntimePlan 注入", flush=True)
        first = suite.create(driver, "demo-a", hold=20, iterations=8)
        running = suite.running(first)
        workload_status = running["status"]
        print(f"WORKLOAD_A={first} selectedMode={workload_status['selectedMode']} phase={workload_status['phase']} "
              f"lease={workload_status['allocationRef']} pod={workload_status['podRef']['name']}")
        print("DECISION=" + json.dumps(workload_status.get("decision"), ensure_ascii=False))
        pod = k3s.get("pod/" + workload_status["podRef"]["name"], suite.namespace)
        suite.verify_image_ids(pod)
        write(folder / "pod-running.json", pod)
        image_lines = []
        for container in pod["spec"].get("initContainers", []) + pod["spec"]["containers"]:
            container_status = next((item for item in pod.get("status", {}).get("initContainerStatuses", []) +
                                     pod.get("status", {}).get("containerStatuses", []) if item["name"] == container["name"]), {})
            print(f"POD_IMAGE container={container['name']} image={container['image']}")
            print(f"POD_IMAGE_DIGEST container={container['name']} config={container_status.get('imageID', 'pending')}")
            image_lines.append(f"IMAGE_{container['name']}={container['image']}")
            image_lines.append(f"IMAGE_DIGEST_{container['name']}={container_status.get('imageID', 'pending')}")
            for env in container.get("env", []):
                if env["name"] in {"COREX_REMOTE_HOST", "COREX_REMOTE_PORT", "MLU_REMOTE_HOST", "MLU_REMOTE_PORT", "LD_PRELOAD", "LD_LIBRARY_PATH"}:
                    print(f"INJECTED {env['name']}={env.get('value', '')}")
        for system_pod in k3s.get("pods", k3s.SYSTEM)["items"]:
            if system_pod["metadata"].get("labels", {}).get("app.kubernetes.io/name") in {"accelerator-control-plane", endpoint_name}:
                for container in system_pod["spec"]["containers"]:
                    print(f"SYSTEM_IMAGE {system_pod['metadata']['name']} {container['image']}")
                    image_lines.append(f"IMAGE_{container['name']}={container['image']}")

        print("\n[3/6] 检查独占 Claim，提交 B 并观察等待", flush=True)
        def occupied():
            endpoint = k3s.get("acceleratorendpoint/" + endpoint_name)
            held = claims()
            return endpoint if endpoint.get("status", {}).get("reserved") == 1 and len(held) == 1 else None
        wait("A never acquired its exclusive Endpoint", occupied, 40, 1)
        busy = snapshot("occupied")
        if busy["canAllocate"] or busy["claims"][0]["metadata"]["annotations"].get("accelerator.qcrs.io/lease-name") != workload_status["allocationRef"]:
            raise ValueError("Endpoint claim does not belong to A")
        second = suite.create(driver, "demo-b")
        trace = []
        for _ in range(3):
            a, b = suite.workload(first), suite.workload(second)
            bs = b.get("status", {})
            if a.get("status", {}).get("phase") not in {"Starting", "Running"}:
                raise ValueError("A completed before the waiting demonstration was captured")
            if bs.get("phase") not in {None, "Pending", "Reserving"} or bs.get("podRef"):
                raise ValueError("B created a Pod while A held the Endpoint")
            trace.append({"a": a, "b": b, "claims": claims()})
            print(f"WORKLOAD_B={second} phase={bs.get('phase', 'Pending')} pod=NONE WAITING_FOR_ENDPOINT=YES")
            time.sleep(2)
        write(folder / "competition.json", trace)

        print("\n[4/6] A 结束释放后，B 自动获得资源并执行", flush=True)
        suite.terminal(first)
        suite.terminal(second)
        print("\n[5/6] 校验两次真实数值结果、Pod 退出码和镜像摘要", flush=True)
        for name in (first, second):
            suite.verify(name)
            evidence = suite.folder / name
            text = (evidence / "client.stdout").read_text()
            numerical_check(text, driver, 0)
            print(f"WORKLOAD={name} phase=Succeeded selectedMode=Remote {DRIVERS[driver]['numerical']} lease=Released")
        pods = [json.loads((suite.folder / name / "pod.json").read_text()) for name in (first, second)]
        windows = [next(c for c in p["status"]["containerStatuses"] if c["name"] == "worker")["state"]["terminated"] for p in pods]
        if windows[1]["startedAt"] < windows[0]["finishedAt"]:
            raise ValueError("exclusive task execution windows overlap")
        print(f"A_FINISHED={windows[0]['finishedAt']} B_STARTED={windows[1]['startedAt']} OVERLAP=NONE")

        print("\n[6/6] 核对 Lease、Claim 和远端 Session 回收", flush=True)
        suite.idle(driver)
        after = snapshot("released")
        if not after["canAllocate"]:
            raise ValueError("Endpoint has not returned to allocatable state")
        write(folder / "final-workloads.json", k3s.get("acceleratorworkloads", suite.namespace))
        write(folder / "final-leases.json", k3s.get("acceleratorleases", suite.namespace))
        write(folder / "events.json", k3s.get("events", suite.namespace))
        write(folder / "result.json", {"result": "PASS", "driver": driver, "namespace": suite.namespace,
              "workloads": [first, second], "sawQueuedCompetitor": True, "executionWindows": windows,
              "before": before, "occupied": busy, "released": after})
        succeeded = True
        screenshot(folder, ["EXPERIMENT=Platform Auto -> Remote -> Claim -> Pod -> Release",
                            f"DRIVER={driver} NAMESPACE={suite.namespace}",
                            *dict.fromkeys(image_lines),
                            "LOCAL_ADVERTISED_ACCELERATORS=0 CLIENT_LOCAL_DEVICES=NONE",
                            "BEFORE CAN_ALLOCATE=YES sessions=0 reserved=0 claims=0",
                            f"A selectedMode=Remote {DRIVERS[driver]['numerical']}",
                            "OCCUPIED CAN_ALLOCATE=NO reserved=1 claims=1",
                            "B WAITING_FOR_ENDPOINT=YES pod=NONE",
                            f"B selectedMode=Remote {DRIVERS[driver]['numerical']}",
                            "WORKER_EXIT_CODES=0,0 IMAGE_DIGESTS=MATCH OVERLAP=NONE",
                            "AFTER CAN_ALLOCATE=YES sessions=0 reserved=0 claims=0 LEASES=Released",
                            "RESULT=PASS"])
    finally:
        if namespace_created and not succeeded:
            errors = []
            for name in suite.names:
                try:
                    suite.collect(name)
                except Exception as error:
                    (folder / (name + "-collection-error.txt")).write_text(str(error))
                try:
                    k3s.kubectl("delete", "acceleratorworkload/" + name, "-n", suite.namespace,
                                 "--ignore-not-found", "--wait=true", "--timeout=90s", timeout=100)
                except Exception as error:
                    errors.append(str(error))
            write(folder / "failure-cleanup.json", {"errors": errors})
            if errors:
                print("CLEANUP_ERRORS=" + repr(errors), file=sys.stderr)


class Tee:
    def __init__(self, terminal, log):
        self.terminal, self.log = terminal, log

    def write(self, value):
        self.terminal.write(value)
        self.log.write(value)
        self.flush()

    def flush(self):
        self.terminal.flush()
        self.log.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="experiment", required=True)
    runtime = subparsers.add_parser("runtime", help="standalone Docker client -> TCP -> real server")
    runtime.add_argument("--driver", required=True, choices=DRIVERS)
    runtime.add_argument("--bundle", type=Path, default=Path(os.environ.get("K3S_BUNDLE", DEFAULT_BUNDLE)))
    runtime.add_argument("--server-image")
    runtime.add_argument("--client-image")
    runtime.add_argument("--workload-image")
    runtime.add_argument("--mlu-runtime-root", type=Path,
                         default=Path(os.environ.get("MLU_REMOTE_RUNTIME_ROOT", "/home/lvtong/mlu-remote-runtime")))
    platform = subparsers.add_parser("platform", help="K3s Auto selection, competing tasks and release")
    platform.add_argument("--driver", choices=DRIVERS, default="corex")
    platform.add_argument("--bundle", type=Path, default=Path(os.environ.get("K3S_BUNDLE", DEFAULT_BUNDLE)))
    for subparser in (runtime, platform):
        subparser.add_argument("--evidence", type=Path, help="new output directory; existing paths are rejected")
    args = parser.parse_args()
    folder = (args.evidence or ROOT / "dist/three-real-experiments" /
              (args.experiment + "-" + args.driver + "-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / "console.log").open("w") as log:
        sys.stdout = Tee(sys.stdout, log)
        sys.stderr = Tee(sys.stderr, log)
        print("START=" + dt.datetime.now(dt.timezone.utc).isoformat())
        print("COMMAND=" + shlex.join(sys.argv))
        commit = run(["git", "-C", ROOT, "rev-parse", "HEAD"], check=False).stdout.strip()
        environment = {"startedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "commit": commit,
                       "gitStatus": run(["git", "-C", ROOT, "status", "--short"], check=False).stdout,
                       "arguments": {k: str(v) for k, v in vars(args).items()}}
        write(folder / "environment.json", environment)
        print("PLATFORM_GIT_COMMIT=" + commit)
        try:
            if args.experiment == "runtime":
                runtime_experiment(args, folder)
            else:
                platform_experiment(args, folder)
        except (Exception, KeyboardInterrupt) as error:
            write(folder / "failure.json", {"result": "FAIL", "error": str(error), "type": type(error).__name__})
            print(f"RESULT=FAIL ERROR={error}\nEVIDENCE_DIR={folder}", file=sys.stderr)
            return 1
        finally:
            sys.stdout, sys.stderr = sys.stdout.terminal, sys.stderr.terminal
    return 0


if __name__ == "__main__":
    sys.exit(main())
