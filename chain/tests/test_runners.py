"""Runner contract: host caps, container template parity, and safe managed-VM lifecycle."""
import importlib
import pathlib
import sys
import time
from unittest import mock

root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
config = importlib.import_module("config")
runners = importlib.import_module("runners")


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

    def run_stage(self, instance, command, workspace, env, timeout, **kwargs):
        self.seen_env = dict(env)
        self.seen_timeout = timeout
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
check("default runner remains local", config.CFG.runner.get("type", "local"), "local")

# Container and cloud runners consume the same template contract.
template = runners.RunnerTemplate(image="python:3.13", size="2", tools=("git", "pytest"), network="isolated")
check("template shape", (template.image, template.size, template.tools, template.network),
      ("python:3.13", "2", ("git", "pytest"), "isolated"))
check("controller GH config path is not forwarded", "GH_CONFIG_DIR" in runners.stage_environment(
    {"GH_CONFIG_DIR": "/controller/no-gh"}), False)
with mock.patch.object(runners.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
    container = runners.ContainerRunner(template)
    container.run(["pytest", "-q"], pathlib.Path("."), {"PATH": "/bin", "AZURE_CLIENT_SECRET": "secret",
                                                          "GH_CONFIG_DIR": "/controller/no-gh"}, 10)
    args = run.call_args.args[0]
    check("container uses template image", args[args.index("python:3.13")], "python:3.13")
    check("container applies template network", args[args.index("--network") + 1], "isolated")
    check("container strips cloud credentials", "AZURE_CLIENT_SECRET=secret" in args, False)
    check("container sets isolated GH config", "GH_CONFIG_DIR=/tmp/pr-chain-no-gh" in args, True)

# Cloud credentials stay with the controller; instances receive only explicitly safe stage environment.
provider = FakeProvider()
cloud = runners.ManagedCloudRunner(provider, template, max_instances=1, max_lifetime=3600,
                                    max_spend=5, hourly_rate=1, idle_timeout=30, tags={"project": "pr-chain"})
rc = cloud.run(["agent"], pathlib.Path("."), {"PATH": "/bin", "AWS_SECRET_ACCESS_KEY": "secret"}, 5)
check("stage rc", rc, 7)
check("provider secret excluded", "AWS_SECRET_ACCESS_KEY" in provider.seen_env, False)
cloud.run(["agent"], pathlib.Path("."), {"PATH": "/bin"}, 5)
check("reuses live instance", len(provider.created), 1)
cloud._instances["vm-1"]["busy"] = True
try:
    cloud.run(["agent"], pathlib.Path("."), {}, 5)
except runners.RunnerLimitError:
    pass
else:
    raise AssertionError("instance cap must refuse a second concurrent VM")
cloud._instances["vm-1"]["busy"] = False
cloud.cleanup_idle(now=time.monotonic() + 31)
check("idle instance deleted", provider.deleted, ["vm-1"])

# Restart cleanup deletes only tagged leftovers and always deletes, never powers off.
provider.instances["orphan"] = {"id": "orphan", "tags": {"project": "pr-chain", "runner": "pr-chain"}, "healthy": True}
cloud.cleanup_leftovers()
check("orphan deleted", provider.deleted[-1], "orphan")
check("no stop API", hasattr(provider, "stop"), False)

# Idle teardown is scheduled without requiring a later stage or controller restart.
provider3 = FakeProvider()
cloud3 = runners.ManagedCloudRunner(provider3, template, max_instances=1, max_lifetime=60,
                                     max_spend=1, hourly_rate=1, idle_timeout=0.01,
                                     tags={"project": "pr-chain"})
cloud3.run(["agent"], pathlib.Path("."), {}, 5)
deadline = time.monotonic() + 120  # a slow CI runner can fire the 0.01s timer late
while not provider3.deleted and time.monotonic() < deadline:
    time.sleep(0.01)
check("idle timer deletes instance", provider3.deleted, ["vm-1"])

# An affordable VM is deleted when its lifetime expires, and a stage gets only its remaining lifetime.
provider_lifetime = FakeProvider()
cloud_lifetime = runners.ManagedCloudRunner(provider_lifetime, template, max_instances=1, max_lifetime=60,
                                             max_spend=1, hourly_rate=0.01, idle_timeout=120,
                                             tags={"project": "pr-chain"})
cloud_lifetime.run(["agent"], pathlib.Path("."), {}, 120)
check("stage timeout bounded by lifetime", provider_lifetime.seen_timeout <= 60, True)
started = cloud_lifetime._instances["vm-1"]["started"]
cloud_lifetime.cleanup_idle(now=started + 60)
check("lifetime expiration deletes instance", provider_lifetime.deleted, ["vm-1"])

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
