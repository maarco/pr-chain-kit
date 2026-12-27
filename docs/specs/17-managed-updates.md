# Stable release updates for managed installations

## Ownership and supported installs

Updates are supported only after the operator runs `pr-chain updates install <directory>`. The resulting root contains immutable `releases/vX.Y.Z/` trees, an atomically replaced `current` symlink, an update lock and status under `state/`, and a stable `bin/pr-chain` wrapper. `current` owns runtime code only. Configuration, prompt edits, work, logs, credentials, service definitions and user-managed files remain in their existing locations. The installer refuses an existing destination and publishes a new install with one directory rename after staging and validation.

Existing editable checkouts, `uvx`, `uv tool`, `pipx`, and arbitrary virtual environments are unsupported for automatic replacement. They remain usable without updates. The operator can explicitly create a separate managed install and point their service or PATH at its `bin` directory.

## Trusted release identity

The updater contacts only `https://api.github.com/repos/maarco/pr-chain-kit/releases/latest` and the corresponding canonical GitHub source archive endpoint over HTTPS. GitHub's latest-release endpoint excludes drafts and prereleases; tags must match `vMAJOR.MINOR.PATCH` and the archive's `pr_chain_kit.__version__` must match the tag. This trusts GitHub's release/tag and TLS control; it does not claim maintainer-signed artifact verification. No arbitrary URL, PR, branch, or moving `main` is accepted.

## Staging, validation and activation

The source archive is size-bounded and extracted into a private temporary directory after rejecting links, special files and path traversal. Before activation the updater checks the version, compiles the tree, verifies command/loop/board entrypoints and board assets, and runs the staged `pr-chain path` probe. A complete release is renamed into its immutable version directory. Activation creates a sibling symlink and atomically replaces `current`. The activated tree is checked again; a failure atomically restores the prior target. An `activating` status record lets a later status call detect an interrupted switch, validate and recover a fully selected release, or report that the old version stayed selected. A later check retries.

## Coordinated drain-and-upgrade across loops and boards

All loops for an installation serialize check, stage, drain, and activation with one OS file lock (`state/update.lock`). Every running launcher resolves its script path to the selected immutable release directory before it starts; child chain commands use that same resolved tree. A pointer switch cannot change code under an active chain or loop.

Each managed `pr-chain-loop` writes a heartbeat under `state/loops/<pid>.json` recording its repo slug, release, active chain count, and drain flag (dead PIDs are pruned automatically). When an upgrade is requested — either automatically by a loop when `[updates] enabled = true` for a non-breaking release, from the board's **OK, Drain & Upgrade** dialog, or via `pr-chain updates upgrade` — `state/upgrade-request.json` is written with `state = "draining"` and the requesting repo slug.

An upgrade that a loop asked for by itself has no config change and waits for nothing: that loop activates it in the same lap, while jobs still run. Each job uses the immutable directory of the release it began with, and claims are shared between computers with different releases anyway (#949).

While a `draining` that a person asked for is active:
- Loops for the requesting repo stop launching new PR runs and issue builds. Loops for other repos sharing the managed root continue their normal work.
- The requesting repo's `resume` pass and `batch-step` turn keep running so approved PRs can land during the drain. A `resume` pass that sees the drain ends between two PRs. After `[updates] drain_resume_minutes` (default 20) no new pass starts: two passes overlap, so without that limit one would always run.
- The operator may cancel the drain before activation begins (`POST /api/updates/cancel` or `pr-chain updates cancel`).
- Once every live loop for the requesting repo reaches `active_chains == 0` (or immediately when that repo has no active loops), `complete_upgrade_if_drained()` re-probes the config against the staged release, atomically replaces `current`, runs post-activation validation (rolling back on error), and marks the request `done`.
- Every loop `os.execv`s itself onto the new `current` release within one lap, busy or not. It hands its running jobs over (slot, pid, log and position); they stay its children, so it still sees them end. Managed `pr-chain-board` processes watch `current` in the background, cleanly close their listening socket once the new version is active, and `os.execv` onto the new release with the same port arguments.
- The board drain banner identifies the requesting repo's active-chain count and elapsed drain time.

Old release directories are retained for manual rollback and are never garbage-collected automatically.

## Breaking changes and declarative config migrations

Each release may include `chain/migrations.json` (`schema_version: 1`, `releases: [...]`) declaring per-version summaries, release notes, optional `features`, and breaking or non-breaking `changes` (`rename`, `remove`, `required`, `type_change`, `default_change`, with optional `when_present`, `options`, and `default`). Older release archives without `chain/migrations.json` default to non-breaking.

When evaluating an upgrade from `installed` to `target`, `pr_chain_kit/migrations.py` collects all manifest entries in `(installed, target]` in ascending semver order and treats the upgrade as **breaking** (`status = "needs-migration"`) if any of the following hold:
1. Any manifest release or applicable change in range is marked `breaking: true`.
2. The target version bumps the semver major number (`target.major > installed.major`).
3. An isolated read-only subprocess probe running the staged release's `chain/config.py` against the operator's `pr-chain.toml` fails.

Breaking releases **never** auto-activate even when `[updates] enabled = true`, and `request_upgrade()` refuses them unless config migration has been validated and applied. Existing configuration stays completely untouched on non-breaking upgrades.

On the board, `chain/board/upgrade.js` (loaded on every screen via `repo.js`) renders a status banner and an accessible native `<dialog>` modal:
- For non-breaking releases (`available`), clicking **Upgrade** opens a confirmation dialog showing release notes and **OK, Drain & Upgrade** (`POST /api/updates/upgrade`).
- For breaking releases (`needs-migration`), the board automatically opens the **Config Migration Wizard** once per browser session (and always re-openably from the banner or `/config`). The wizard lets the operator review breaking changes and optional new features, preview a unified diff and staged config validation (`POST /api/updates/preview`), and submit (`POST /api/updates/migrate`), which writes a timestamped `pr-chain.toml.bak.<timestamp>` backup (preserving permissions), atomically updates `pr-chain.toml` while preserving comments and untouched settings, and initiates drain-and-upgrade.

## Operator controls and failure behavior

Updates default off (`[updates] enabled = false`, `[updates] check_interval_hours = 6`). `pr-chain updates enable` adds/updates `[updates].enabled` in the configured user TOML while preserving other text; `disable` turns it off. Managed loops and boards check for new stable releases at most once per `check_interval_hours` even when auto-updates are disabled, staging releases non-destructively so the board can notify the operator. `pr-chain updates status` shows installed and available versions, status, breaking flag, drain progress, timestamp, and error. `pr-chain updates check` performs an immediate check and stage without activating. `pr-chain updates upgrade` starts a drain-and-upgrade for a non-breaking staged release, and `pr-chain updates cancel` cancels an in-progress drain. No release is an idle status. Network, API, archive, validation, migration, and activation errors leave the previous selected version usable and are recorded for inspection. Board write endpoints (`/api/updates/check`, `/api/updates/settings`, `/api/updates/upgrade`, `/api/updates/cancel`, `/api/updates/preview`, `/api/updates/migrate`) enforce same-origin JSON requests.

Manual recovery: run `pr-chain updates status`; if needed, select a retained `<root>/releases/vX.Y.Z` directory by creating a unique temporary symlink beside `current` and replacing `current` with `os.replace` (for example, with a short Python script using `Path.symlink_to("releases/vX.Y.Z")` and `os.replace`). Then run `<root>/bin/pr-chain updates status`. Do not edit a release directory in place. The repository's tested automatic manager currently targets POSIX systems with symlinks and `fcntl.flock`; Windows and non-POSIX filesystems are unsupported.

## Validation coverage

Isolated fixtures cover initial managed installation, default-off behavior, check-only staging, no release, successful non-breaking drain-and-upgrade, repo-scoped multi-loop drain tracking and dead-PID pruning, resume during a drain, drain cancellation, breaking-change detection (manifest, multi-hop, major bump, and staged `config.py` probe), comment-preserving TOML diff preview and backup-backed migration, failed release verification and rollback, network failure, interrupted pointer replacement, simultaneous updater processes, board `/api/updates*` same-origin endpoints and restart hooks, and `<dialog>` / banner UI behavior. No production service or installation is modified by the feature tests.
