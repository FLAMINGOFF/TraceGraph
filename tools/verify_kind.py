"""Run only on an ephemeral GitHub-hosted Linux runner with a prebuilt local image."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "tracegraph:6.0.0"


def check(condition):
    if not condition:
        raise RuntimeError("CHECK_FAILED")


class Drill:
    def __init__(self, work):
        self.work = work
        self.kube = work/"kubeconfig"
        self.cluster = "tg-"+secrets.token_hex(6)
        self.context = "kind-"+self.cluster
        self.stage = "preflight"
        # No user contexts, credentials, inherited cluster addresses or Docker overrides.
        self.env = dict(HOME=str(work), KUBECONFIG=str(self.kube), PATH=os.environ["PATH"],
                        KIND_EXPERIMENTAL_PROVIDER="docker", LANG="C.UTF-8")
        self.cases = work/"cases"

    def run(self, *args, data=None, timeout=120):
        return subprocess.run(list(map(str, args)), env=self.env, input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, check=True).stdout

    def command(self, *args):
        return ["kubectl", "--kubeconfig", str(self.kube), "--context", self.context,
                "--namespace", "default", *args]

    def kubectl(self, *args, **kwargs):
        return self.run(*self.command(*args), **kwargs)

    def ownership(self, uid, gid):
        # Only the freshly created, non-symlink case directory is ever privileged.
        check(self.cases.parent == self.work and not self.cases.is_symlink() and self.cases.is_dir())
        self.run("sudo", "-n", "/usr/bin/chown", "-hR", f"{uid}:{gid}", "--", self.cases)

    def create(self, stack):
        self.run("docker", "image", "inspect", IMAGE)
        check(not self.kube.exists())
        check(self.cluster not in self.run("kind", "get", "clusters").decode().splitlines())
        self.cases.mkdir(mode=0o700)
        stack.callback(self.ownership, os.getuid(), os.getgid())
        mount = dict(hostPath=str(self.cases), containerPath="/tg-cases")
        config = dict(kind="Cluster", apiVersion="kind.x-k8s.io/v1alpha4",
                      networking=dict(apiServerAddress="127.0.0.1"),
                      nodes=[dict(role="control-plane"),
                             *[dict(role="worker", extraMounts=[mount]) for _ in range(2)]])
        cluster_file = self.work/"kind.json"
        cluster_file.write_text(json.dumps(config))
        self.stage = "create"
        stack.callback(self.run, "kind", "delete", "cluster", "--name", self.cluster)
        self.run("kind", "create", "cluster", "--name", self.cluster, "--config", cluster_file,
                 "--kubeconfig", self.kube, "--wait", "150s", timeout=300)
        check(self.kube.is_file() and not self.kube.is_symlink())
        view = json.loads(self.kubectl("config", "view", "--minify", "-o", "json"))
        check(view["current-context"] == self.context and len(view["clusters"]) == 1)
        check(re.fullmatch(r"https://127\.0\.0\.1:\d+", view["clusters"][0]["cluster"]["server"]))
        self.stage = "image"
        self.run("kind", "load", "docker-image", IMAGE, "--name", self.cluster, timeout=180)

    def provision(self):
        # The gateway receives the server material and policy only. Reader keys,
        # CA private key and the in-memory synthetic password stay on the runner.
        from tools.verify_console import setup
        self.stage = "fixture"
        _, password = setup(self.work)
        (self.work/"providers.json").write_text("{}")
        (self.work/"tenants").rename(self.cases/"tenants")
        self.ownership(10001, 10001)
        files = ("policy.json", "providers.json", "ca.pem", "server.pem", "server.key")
        self.kubectl("create", "secret", "generic", "tracegraph-runtime",
                     *[f"--from-file={name}={self.work/name}" for name in files])
        self.stage = "volume"
        volume = dict(apiVersion="v1", kind="PersistentVolume", metadata=dict(name="tg-shared"),
                      spec=dict(capacity=dict(storage="1Gi"), accessModes=["ReadWriteMany"],
                                persistentVolumeReclaimPolicy="Retain", storageClassName="",
                                hostPath=dict(path="/tg-cases", type="Directory")))
        claim = dict(apiVersion="v1", kind="PersistentVolumeClaim",
                     metadata=dict(name="tracegraph-cases"),
                     spec=dict(storageClassName="", accessModes=["ReadWriteMany"],
                               volumeName="tg-shared", resources=dict(requests=dict(storage="1Gi"))))
        for resource in (volume, claim):
            self.kubectl("create", "-f", "-", data=json.dumps(resource).encode())
        self.stage = "deploy"
        manifest = self.run("helm", "template", "tg", ROOT/"deploy/chart",
                            "--set", "replicas=2,allowSharedPosixLocks=true,namespaceOnlyIngress=true")
        self.kubectl("apply", "-f", "-", data=manifest)
        self.kubectl("get", "pdb/tg-gateway", "networkpolicy/tg-gateway")
        return password

    def ready(self, rollout=False):
        if rollout:
            self.kubectl("rollout", "status", "deployment/tg-gateway", "--timeout=180s", timeout=195)
        pods = json.loads(self.kubectl("get", "pods", "-l", "app=tg-gateway", "-o", "json"))
        return {p["metadata"]["name"]: p["spec"]["nodeName"] for p in pods["items"]
                if not p["metadata"].get("deletionTimestamp") and any(
                    c["type"] == "Ready" and c["status"] == "True"
                    for c in p.get("status", {}).get("conditions", []))}

    def forward(self, stack, pod):
        proc = subprocess.Popen(self.command("port-forward", "--address", "127.0.0.1",
                                             f"pod/{pod}", ":8443"),
                                env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            proc.stdout.close()

        stack.callback(stop)
        check(select.select([proc.stdout], [], [], 30)[0])
        found = re.fullmatch(rb"Forwarding from 127\.0\.0\.1:(\d+) -> 8443",
                             proc.stdout.readline(256).strip())
        check(found)
        return int(found.group(1)), stop

    def query(self, port, password, standby=None):
        from tracegraph.gateway import SDK
        client = SDK("127.0.0.1", port, self.work/"ca.pem", self.work/"reader.pem",
                     self.work/"reader.key", timeout=30,
                     standby=("127.0.0.1", standby) if standby else None)
        check(client.call("search", password)["total"] == 5)

    def exercise(self):
        with ExitStack() as stack:
            self.create(stack)
            password = self.provision()
            self.stage = "two_ready"
            original = self.ready(rollout=True)
            check(len(original) == 2 and set(original.values()) ==
                  {self.cluster+"-worker", self.cluster+"-worker2"})
            first, second = sorted(original)
            self.stage = "authenticated_queries"
            a, stop = self.forward(stack, first)
            b, _ = self.forward(stack, second)
            self.query(a, password)
            self.query(b, password)
            # Prevent an immediate replacement masking a failed survivor.
            self.stage = "disruption"
            self.kubectl("cordon", original[first])
            self.kubectl("delete", "pod", first, "--grace-period=10", "--wait=true", "--timeout=60s")
            stop()
            check(self.ready() == {second: original[second]})
            self.stage = "survivor"
            self.query(b, password)
            self.query(a, password, standby=b)
            self.stage = "replacement"
            self.kubectl("uncordon", original[first])
            restored = self.ready(rollout=True)
            check(len(restored) == 2 and second in restored and first not in restored
                  and set(restored.values()) == set(original.values()))
            replacement = next(p for p in restored if p != second)
            c, _ = self.forward(stack, replacement)
            self.query(c, password)
            self.stage = "cleanup"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--github-hosted", action="store_true", required=True)
    parser.parse_args()
    if not (sys.platform == "linux" and os.getuid() != 0
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("RUNNER_OS") == "Linux"
            and os.environ.get("GITHUB_REPOSITORY") == "FLAMINGOFF/TraceGraph"):
        parser.error("Only for disposable Linux GitHub-hosted runners on FLAMINGOFF/TraceGraph")
    for tool in ("kind", "helm", "kubectl", "docker", "sudo", "openssl"):
        if not shutil.which(tool):
            parser.error(f"Missing {tool}")
    sys.path.insert(0, str(ROOT))
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="tg-kind-", dir="/tmp") as tmp:
        test = Drill(Path(tmp))
        try:
            test.exercise()
        except Exception:
            raise SystemExit(f"KIND_CHECK_FAILED at {test.stage}") from None
    print(json.dumps(dict(workers=2, authenticated_searches=5, sdk_failover=True,
                          restored=True, cluster_deleted=True)))


if __name__ == "__main__":
    main()
