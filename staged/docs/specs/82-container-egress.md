# Container egress profiles (#82)

Issue: #82
Status: Implemented
Owner: pr-chain maintainers

## Problem

An agent running in a container can execute packages and commands without permission prompts. A normal bridge
network gives those processes broad outbound access, and the runner can pass model credentials in its environment.

## Goal and non-goals

Provide opt-in, per-stage HTTPS egress filtering for the Docker container runner. A selected profile names the
public hosts the stage may reach; all other network destinations remain unreachable from the worker. Keep stages
without this setting on their existing network path.

This slice does not provide credential vending, private package mirrors, company VPN or proxy integration,
custom certificate authority setup, or a board-specific connection viewer. It does not inspect encrypted HTTPS
traffic or prevent data from being sent to an allowlisted host.

## What people see

Operators add `egress_allowlist` to a named `[agent.sandbox_profiles]` table and select the profile for stages in
`[agent.stage_profiles]`. This setting works only with `[runner].type = "container"`. An omitted field keeps the
existing network behavior; an empty list denies all egress.

## Contract

- The allowlist contains exact DNS names or public IP addresses. Wildcards, paths, ports, private IPs, reserved
  addresses, and single-label names are rejected during configuration.
- The worker uses a per-stage internal Docker bridge whose IPv4 and IPv6 gateway modes are `isolated`. Docker
  Engine 28 or newer is required for this host-gateway isolation ([Docker release notes](https://docs.docker.com/engine/release-notes/28/)); network creation failure stops the stage.
- The worker's configured DNS upstream is its own loopback address, where no resolver listens. Docker's embedded
  resolver can still answer the proxy alias, while arbitrary external lookups fail instead of going to the host's
  DNS server ([Docker DNS behavior](https://docs.docker.com/engine/network/#dns-services)). The sidecar resolves
  allowed destination names on its outbound network.
- A temporary proxy sidecar is attached to the internal network and, when the allowlist is nonempty, the
  configured outbound Docker network. The worker has no route to that outbound network and reaches external
  destinations only through the sidecar.
- The proxy accepts HTTPS CONNECT requests on port 443. It matches the requested host exactly, resolves it once,
  and refuses the request if any resolved address is non-public. It connects to the checked address directly so
  DNS is not repeated between validation and connection. Plain HTTP requests are denied.
- The sidecar uses the configured runner image and requires `python3`. An absent image, unsupported Docker
  network option, or unavailable proxy stops the stage before the agent starts.
- Egress-profile stage environments drop credential-like variables whose names end in `_TOKEN`, `_KEY`,
  `_SECRET`, `_PASSWORD`, `_PASS`, or `_CREDENTIAL`, as well as known GitHub token formats. No model credentials
  are forwarded. This feature does not mint or inject short-lived credentials.
- Docker mounts the workspace read-only for reviewer roles and for profiles with `permission_mode = "read-only"`.
  An egress profile with additional `writable` host paths fails before the stage starts.
- Proxy-denied requests are written to the stage error output with the host, port, and denial reason. Request
  paths and query strings are not logged. Direct socket attempts fail at the Docker network layer and are not
  individually logged in this slice.
- The profile's `egress_allowlist` controls container egress even when the older `network` field is false; the
  empty list is the way to select the proxy path while allowing no destinations.

## Scenarios

- If a stage has no selected profile or its profile omits `egress_allowlist`, then its container keeps the
  existing network behavior.
- If a profile lists a public host, then the container can make HTTPS CONNECT requests to that exact host through
  the proxy.
- If an allowlisted host resolves to a private, loopback, link-local, reserved, or metadata address, then the
  proxy denies and logs the request.
- If a worker tries an unlisted host, a non-443 port, or plain HTTP through the proxy, then the request is denied
  and logged; direct egress is blocked by the internal Docker network.
- If the allowlist is empty, then the worker has no allowed external destination.
- If the Docker engine or runner image cannot provide the required isolation or proxy runtime, then the stage
  stops before agent execution.

## Failure modes

- Unknown profile fields, malformed hostnames, or private/reserved IPs fail configuration validation.
- Docker network, sidecar, or readiness errors are returned as runner errors. Cleanup removes the sidecar and
  per-stage network on normal exit, timeout, or controller shutdown.
- Environment variables with unmarked names may still contain secrets. Workspace contents and credentials baked
  into an operator-managed image remain outside this environment filter.

## Decisions

- Profiles are opt-in to preserve current runner behavior.
- Only HTTPS CONNECT on port 443 is supported so the proxy can filter by the TLS destination host without
  decrypting request contents.
- Docker's isolated gateway mode is required because an internal bridge by itself can still expose host services
  through its gateway address.
- The slice removes long-lived credentials from the host-provided environment instead of creating a credential
  broker. Model authentication through the container environment therefore requires a later short-lived-token
  or proxy-credential design.

## Test plan

`chain/tests/test_issue_82_container_egress.py` uses a fake Docker CLI and local proxy requests. It checks profile
validation, the private network and isolated gateways, credential removal, allowlist enforcement, private and
metadata resolution rejection, and blocked-request logging. No Docker daemon, model provider, or cloud service is
needed.
