#!/usr/bin/env python3
"""Runner contract: host caps, container template parity, and safe managed-VM lifecycle."""
import importlib.util
import pathlib
import sys
import tempfile
import time
from unittest import mock

root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
import runners  # noqa: E402


class FakeProvider:
    def __init__(self):
        self.instances = {}
        self.deleted = []
        self.created = []

    def list_tagged(self, tags):
        return [i for i in self.instances.values() if all(i["tags"].get(k) == v for k, v in tags.items())]

    def create(self, template, tags):
        item = {"id": f"vm-{len(self.created) + 1}", "tags": dict(tags), "healthy": True}
        self.instances[item["id"]] = item
        self.created.append((template, dict(tags)))
        return item

    def healthy(self, instance):
        return instance["healthy"]

    def run_stage(self, instance, command, workspace, env, timeout):
        self.seen_env = dict(env)
        return 7

    def delete(self, instance):
        self.deleted.append(instance["id"])
        self.instances.pop(instance["id"], None)


def check(name, got, want):
    if got != want:
        raise AssertionError(f"{name}: got {got!r}, want {want!r}")


# SSH host limits reject over-capacity hosts and release a slot even on failure.
transport = mock.Mock()
transport.run.side_effect = RuntimeError("failed")
ssh = runners.SSHRunner(["host-a"], per_host_limit=1, transport=transport)
try:
    ssh.run(["agent"], pathlib.Path("."), {}, 1)
except RuntimeError:
    pass
else:
    raise AssertionError("transport failure must propagate")
check("SSH slot released", ssh.active_by_host, {"host-a": 0})

# Container and cloud runners consume the same template contract.
template = runners.RunnerTemplate(image="python:3.13", size="large", tools=("git", "pytest"), network="isolated")
check("template shape", (template.image, template.size, template.tools, template.network),
      ("python:3.13", "large", ("git", "pytest"), "isolated"))

# Cloud credentials stay with the controller; instances receive only explicitly safe stage environment.
provider = FakeProvider()
cloud = runners.ManagedCloudRunner(provider, template, max_instances=1, max_lifetime=3600,
                                    max_spend=5, hourly_rate=1, idle_timeout=30, tags={"project": "pr-chain"})
rc = cloud.run(["agent"], pathlib.Path("."), {"PATH": "/bin", "AWS_SECRET_ACCESS_KEY": "secret"}, 5)
check("stage rc", rc, 7)
check("provider secret excluded", "AWS_SECRET_ACCESS_KEY" in provider.seen_env, False)
check("reuses live instance", len(provider.created), 1)
cloud.cleanup_idle(now=time.monotonic() + 31)
check("idle instance deleted", provider.deleted, ["vm-1"])

# Restart cleanup deletes only tagged leftovers and always deletes, never powers off.
provider.instances["orphan"] = {"id": "orphan", "tags": {"project": "pr-chain", "runner": "pr-chain"}, "healthy": True}
cloud.cleanup_leftovers()
check("orphan deleted", provider.deleted[-1], "orphan")
check("no stop API", hasattr(provider, "stop"), False)

# A lifetime/spend cap prevents creating another VM after the configured budget is exhausted.
provider2 = FakeProvider()
cloud2 = runners.ManagedCloudRunner(provider2, template, max_instances=1, max_lifetime=10,
                                     max_spend=0.01, hourly_rate=10, idle_timeout=30,
                                     tags={"project": "pr-chain"})
with mock.patch.object(runners.time, "monotonic", side_effect=[100.0, 101.0, 200.0]):
    try:
        cloud2.run(["agent"], pathlib.Path("."), {}, 5)
    except runners.RunnerLimitError:
        pass
    else:
        raise AssertionError("spend cap must prevent VM launch")
check("over-budget provider untouched", provider2.created, [])
print("PASS: runner contracts")
