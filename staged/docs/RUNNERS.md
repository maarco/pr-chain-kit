# Stage runners

Stage agents run on the controller by default. Add one `[runner]` section to `pr-chain.toml` to opt into a local
container or an SSH host pool. Runner execution is synchronous per stage; the chain's existing parallel PR work
can use separate hosts up to each configured host's cap.

## Local container

The image contains the agent CLI and tools listed in `tools`. The stage worktree is mounted at `/workspace` and
its edits are copied directly back through that mount. `size` is a Docker CPU count and `network` is the Docker
network name. The container gets a temporary home; without an egress profile, provide model API credentials
through `[agent].env` or the image's own setup. It does not mount the controller's home directory.
The `[agent].env` setting must be a TOML table, such as `env = { KEY = "value" }`; other types are rejected during configuration.

```toml
[runner]
type = "container"
image = "ghcr.io/example/pr-chain-runner:latest"
size = "2"
tools = ["git", "pytest"]
network = "bridge"
runtime = "docker"
```

### Container egress profiles

Opt in per stage by setting `egress_allowlist` in a named `[agent.sandbox_profiles]` profile and assigning it in
`[agent.stage_profiles]`. This requires `[runner].type = "container"`. An omitted field keeps the existing
container networking; `egress_allowlist = []` denies every destination. Entries are exact public DNS names, with no
wildcard support. IP address entries are accepted, but a TLS client sends no server name for an IP address, so
those tunnels are denied. HTTPS CONNECT on port 443 is allowed only to listed names. The
proxy resolves each name itself and refuses the connection if any returned address is private, reserved,
loopback, link-local, or otherwise non-public. The proxy matches the TLS server name (SNI) to the listed name and never reads the HTTP Host header inside the tunnel, so an allowlisted name on a shared CDN address can front another site on that CDN.

The runner puts each stage on a private Docker bridge with isolated IPv4 and IPv6 gateways. Only its temporary
proxy sidecar has an outbound Docker network. External DNS lookups from the worker go to its own loopback, where
no resolver listens; Docker's embedded resolver can still resolve the proxy alias. The sidecar uses the configured runner image, so that image must
contain `python3`. This isolation requires Docker Engine 28 or later; unsupported network options stop the stage
before the agent starts. Docker added isolated gateway mode for internal bridge networks in Engine 28 ([release notes](https://docs.docker.com/engine/release-notes/28/)). The runner's `network` setting selects the sidecar's outbound network. Read-only stage
workspaces are mounted read-only by Docker; egress profiles cannot add writable host paths. Set
`permission_mode = "read-write"` for build stages that need to edit their worktree.

Proxy-denied connections are written to the stage error log; direct socket attempts fail at the Docker network
layer and are not individually logged. Egress profiles remove environment variables with
credential-like suffixes such as `_TOKEN`, `_KEY`, `_SECRET`, `_PASSWORD`, `_PASS`, and `_CREDENTIAL`; model
provider authentication is not forwarded. Egress profiles are for command stages only; an agent stage whose model needs a credential refuses to start under one. This slice does not mint task-scoped credentials or inspect encrypted
HTTPS contents. Do not bake long-lived credentials into the runner image. An allowlisted host can still receive
data the agent sends to it.

```toml
[agent.sandbox_profiles.build-egress]
egress_allowlist = ["api.example.com", "packages.example.org"]
env_allowlist = ["PATH", "LANG", "TERM"]
permission_mode = "read-write"

[agent.stage_profiles]
build = "build-egress"
```

## SSH host pool

Hosts are entries in the controller's SSH config or names resolvable by SSH. pr-chain copies the stage worktree
to a temporary directory, runs the agent command there, copies the resulting worktree back, and removes the
temporary remote directory. The remote user's home and CLI setup are used; the controller's home path and cloud
credentials are not forwarded. Set `per_host_limit` to cap concurrent stages on each host.

```toml
[runner]
type = "ssh"
hosts = ["worker-a", "worker-b"]
per_host_limit = 1
```

## Provider interface and lifecycle

`chain/runners.py` defines the shared `RunnerTemplate`, the `CloudProvider` interface, and `ManagedCloudRunner`.
An adapter keeps its account credentials in the controller process and implements create, health check, stage
execution (including staging the worktree and copying its results back), tagged listing, and permanent delete.
The manager creates VMs on demand, reuses healthy VMs, enforces
instance, maximum lifetime, and reserved spend limits, and deletes VMs after the idle timeout. `cleanup_leftovers()`
deletes instances matching the configured ownership tags after a controller restart. The provider contract has
no stop or power-off operation. No provider SDK or real cloud adapter is included in this slice; its lifecycle
contract is exercised with a fake provider.

Cloud credential environment variables (`AWS_*`, `AZURE_*`, `ARM_*`, `LINODE_*`, `LKE_*`, `CLOUD_*`, and
DigitalOcean tokens) are removed before a stage environment reaches an SSH host, container, or provider. Configure
agent-side credentials on the runner image or host when the model CLI requires them. The controller's GitHub CLI
config path is never forwarded: SSH and container runners use a separate empty config directory, and cloud
providers must provide the same isolation.

The template's `image`, `size`, `tools`, and `network` fields are shared by local container and cloud execution.
The meaning of `size` is provider-specific for cloud adapters and a CPU count for Docker.
