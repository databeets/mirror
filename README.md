# mirror

`mirror` keeps a read-only local copy of remote content, so that you can search it with your own tools. Each kind of content is a **source**. Today the only source is `github`: local clones of the repositories of your GitHub organisations, plus one JSON metadata **snapshot** per repository. A daemon, `mirror serve`, runs the syncs on a schedule and serves a read-only JSON API on `127.0.0.1:4280`. More sources (Confluence, Jira, Google Docs) are planned.

## What it is and is not

- It is a **cache**. Do not edit, commit or push in the mirrored clones.
- It only reads from GitHub. It runs `gh api` reads, `git clone` and `git fetch`.
- It never deletes a clone. A clone that leaves your configured scope is **retired**: moved to `_retired/`. You delete it yourself.
- It does not reset, clean or merge over your changes. A clone with local changes (**dirty**) or local commits that cannot fast-forward (**diverged**) is reported and its files are left alone.
- It is safe to run unattended. Git never prompts for input, a lock prevents two runs at once, and a guard holds back large batches of retirements.

[`docs/requirements.md`](docs/requirements.md) has the exact behaviour of everything below.

## Requirements and install

You need:

- macOS or another Unix. The LaunchAgent commands are for macOS.
- Python 3.11 or later, and [uv](https://docs.astral.sh/uv/).
- `git`.
- [`gh`](https://cli.github.com/), authenticated (`gh auth login`). The token needs the `repo` and `read:org` scopes, and SSO authorisation for each organisation that requires it.
- For the default `ssh` transport: an SSH key that works without a prompt (no passphrase, or loaded in an agent).

Install from a checkout of this repository, or run it there without installing:

```bash
uv tool install .       # puts `mirror` on your PATH
uv run mirror --help    # or: run from the checkout
```

## Quick start

```bash
mkdir -p ~/.config/databeets
cp mirror-github.example.toml ~/.config/databeets/mirror-github.toml
```

Edit the copy. Set `root` to the folder that will hold the mirror, for example `root = "~/mirror"`, and replace the `[orgs.*]` tables with your own organisations. Then:

```bash
mirror github plan      # shows what a sync would do; writes nothing
mirror github sync
mirror github status
```

## Configuration

### Which file is read

The first of these that applies:

1. The path given with `--config`. Only that path is tried.
2. `./mirror-github.toml` in the current folder.
3. `~/.config/databeets/mirror-github.toml`.

Unknown sections, unknown keys and wrong types are errors. `mirror github config` prints the effective settings and every file that was read.

### Full example

```toml
[mirror]
root = "~/mirror"             # required
workers = 8                   # parallel git operations
clone = "blobless"            # blobless | shallow | full
size_cap_mb = 1024            # skip larger repositories
schedule = ["06:15", "18:15"] # local times; one "HH:MM" string also works
rate_sleep_seconds = 0        # minimum gap between git operation starts
transport = "ssh"             # ssh | https

[orgs.acme]                   # "acme" is the alias: the folder name under the root
github = "acme"               # GitHub organisation or user login
mode = "all-non-archived"
include = ["old-api"]         # also mirror this archived repository
exclude = ["sandbox"]
allow_large = ["web"]         # mirror even when over size_cap_mb
include_forks = false

[orgs.tools]
github = "acme-tools"
mode = "explicit"             # only what include names
include = ["api", "web"]

[roster]
path = ""                     # reserved; ignored

[metadata]
enabled = true                # sync ends by refreshing due snapshots
tier = "core"                 # core | full
max_age_days = 7
budget = 1500                 # GitHub requests one run may spend on metadata
workers = 4
```

### Keys

| Key | Default | Meaning |
| --- | --- | --- |
| `[mirror] root` | required | Folder that holds the mirror: an absolute path, a `~` path, or a path using `$MIRROR_ROOT` |
| `[mirror] workers` | `8` | Git operations at once (1 to 32) |
| `[mirror] clone` | `"blobless"` | `blobless` (history without file contents, fetched on demand), `shallow` (latest commit of each branch only) or `full` |
| `[mirror] size_cap_mb` | `1024` | Repositories GitHub reports as larger (in MiB) are skipped unless in `allow_large` |
| `[mirror] schedule` | `"06:15"` | One `HH:MM` or a list, in local time. `[]` means never |
| `[mirror] rate_sleep_seconds` | `0` | Minimum seconds between the starts of two git operations |
| `[mirror] transport` | `"ssh"` | `ssh` or `https` |
| `[orgs.<alias>] github` | required | Organisation or user login |
| `[orgs.<alias>] mode` | required | `all-non-archived` or `explicit` |
| `[orgs.<alias>] include` | `[]` | Repository names added to the scope |
| `[orgs.<alias>] exclude` | `[]` | Repository names removed from the scope |
| `[orgs.<alias>] allow_large` | `[]` | Names exempt from the size cap |
| `[orgs.<alias>] include_forks` | `true` | `false` leaves forks out, except those in `include` |
| `[roster] path` | `""` | Reserved. A non-empty value only causes a warning |
| `[metadata] enabled` | `true` | `false`: only `mirror github metadata` refreshes snapshots |
| `[metadata] tier` | `"core"` | `core` or `full` |
| `[metadata] max_age_days` | `7` | Older snapshots are due for refresh |
| `[metadata] budget` | `1500` | Maximum GitHub requests per run for metadata |
| `[metadata] workers` | `4` | Repositories read at once (1 to 16) |

At least one org is required.

### Scope rules

The **scope** is the set of repositories to mirror.

- `all-non-archived` starts with every non-archived repository of the org. `explicit` starts with nothing.
- `include` adds names. It is the only way to mirror an archived repository.
- `exclude` removes names. A name cannot be in both lists.
- `allow_large` does not add anything to the scope. It only lifts the size cap.
- Names in `include` that GitHub does not have are listed by `plan` as `not on GitHub`.
- An org can also be a user account. For your own account (the one `gh` is logged in to) private repositories are listed too. For another user's account only public ones are visible, and `plan` says so.

### Root override and transport

To share one config between machines, write `root = "$MIRROR_ROOT"` and set that variable in the environment. Or put `MIRROR_ROOT=~/mirror` (or `ROOT=...`) in `~/.config/databeets/mirror.env`; that file accepts only this key, and when it sets the root it wins over the config and the environment.

With `transport = "ssh"`, git runs `ssh -o BatchMode=yes` unless you set `GIT_SSH_COMMAND`, so a key that needs a passphrase fails instead of waiting. With `"https"`, git needs a credential helper; `gh auth setup-git` configures one. Changing `transport` or `clone` affects new clones only.

## Layout on disk

```text
<root>/
  README.md                        written once by the tool
  <alias>/<name>/                  one clone per repository
  _retired/<alias>/<name>/         clones that left the scope
  .github/                         state of the github source
    manifest.json                  one entry per known repository
    runs/<UTC stamp>.json          one record per sync
    runs/metadata-<UTC stamp>.json one record per metadata run
    metadata/<alias>/<name>.json   snapshots
    metadata/index.json            short summary of all snapshots
    sync.lock
    progress.json                  only while a run is in progress
    tmp/                           clones in progress
```

A clone appears under `<alias>/` only when it is complete.

## Commands

| Command | Does | Flags |
| --- | --- | --- |
| `mirror --version` | Print the version | |
| `mirror sources` | List the sources | |
| `mirror status` | Status of every source | `--json`, `--config SOURCE=PATH` |
| `mirror serve` | Run the daemon | `--port N`, `--no-schedule`, `--config SOURCE=PATH` |
| `mirror launchagent` | Print the daemon's LaunchAgent | `--port N`, `--config SOURCE=PATH` |
| `mirror github plan` | Show what a sync would do | `--org ALIAS`, `--verbose` |
| `mirror github sync` | Make the clones match the config | `--org ALIAS`, `--only NAME`, `--limit N`, `--dry-run`, `--force-retire`, `--no-metadata`, `--quiet` or `--verbose` |
| `mirror github metadata` | Refresh due snapshots | `--org ALIAS`, `--only NAME`, `--limit N`, `--tier core\|full`, `--max-age DAYS`, `--budget N`, `--force`, `--diff`, `--quiet` or `--verbose` |
| `mirror github status` | Status of the mirror | `--org ALIAS`, `--json` |
| `mirror github config` | Effective settings | `--json` |
| `mirror github launchagent` | Print a LaunchAgent that syncs on schedule | |

Every `mirror github` command also takes `--config PATH`. `--only` takes `name` or `alias/name`.

| Exit code | Meaning |
| --- | --- |
| `0` | Done. Dirty, diverged and held-back retirements do not change this |
| `1` | Ran, but something failed: a repository, an org listing, an invalid repository name from GitHub, a metadata read, a rate limit, or an interruption |
| `2` | Could not run: usage or config error, `gh` or `git` missing, not authenticated, lock held, unreadable manifest, port in use |

## What a sync does

`mirror github sync` lists each org, compares the result with its **manifest** (the record of known repositories), retires, then clones and fetches, then refreshes metadata.

| Case | What happens |
| --- | --- |
| New in scope | Cloned. If the folder already holds a clone of the same GitHub repository, it is adopted and fetched |
| Pushed since the last fetch, default branch changed, or last attempt failed | `git fetch --prune` of all branches, then a fast-forward of the default branch (checked out if needed) |
| Otherwise | Up to date. No git command runs |
| Left the scope (excluded, archived, gone from GitHub, org removed, grown past the size cap) | Retired to `_retired/<alias>/<name>`; a time stamp is added if that exists |
| Over `size_cap_mb` and never cloned | Not cloned; recorded as `skipped_large` |
| Local changes, untracked files or ignored files (build output, `.env`) | `dirty`: nothing is fetched or changed |
| Only untracked or ignored `.DS_Store` files, in any folder | Not dirty: the files are left as they are and the clone is fetched as usual |
| Default branch cannot fast-forward | `diverged`: fetched, but the working tree is left as it is |
| Git command fails | `failed`; tried again next sync |

Local changes are only noticed when a repository is due for a fetch.

**Mass-retirement guard.** A short listing from GitHub (an expired SSO authorisation, for example) could look like many repositories disappearing. If one org would retire more than 20 repositories, or more than 10% of its entries, none of its retirements are done. In a small org, one of five is enough. Check `mirror github plan`, then use `--force-retire` if the retirements are intended.

If an org cannot be listed at all, nothing in it is changed.

### Starting from a folder that already holds clones

Point `root` at the folder and run `mirror github plan`, which writes nothing. Nothing is cloned again:

- A folder at `<root>/<alias>/<name>` whose `origin` names the same GitHub repository is adopted: it is
  fetched in place and recorded as `cloned`, with its clone mode detected. Its `origin` URL is kept as it
  is, whatever `transport` says.
- Without a `<root>/.github/manifest.json`, `plan` lists every repository under "to clone"; the sync then
  adopts the ones already on disk and clones only the missing ones.
- With a manifest that `mirror` can read, the entries are used as they are and only repositories with new
  pushes are fetched.
- A folder with local changes, untracked files or ignored files is reported `dirty` and left alone
  (`.DS_Store` files that Finder leaves behind do not count); a
  folder that is not a clone of that repository is reported `failed` and left alone.
- Folders under the root that match no repository in scope are never touched; only repositories recorded
  in the manifest can be retired.

If another tool wrote state files into `<root>/.github/` and `plan` reports that it cannot read them, move
that folder aside (for example to `<root>/.github.old`) and run `plan` again: the clones are adopted and
the manifest and metadata snapshots are rebuilt. Stop any other scheduled job that syncs the same folder
first.

## Repository metadata

A snapshot is stored at `<root>/.github/metadata/<alias>/<name>.json`. The **tier** sets how much is read.

| Section | Tier | Holds |
| --- | --- | --- |
| `repository` | core | Description, visibility, default branch, topics, merge settings and similar |
| `protection` | core | Classic branch protection of the default branch |
| `rules` | core | Ruleset rules that apply to the default branch |
| `teams` | core | Team slugs and permissions |
| `clone` | core | From the local clone: CODEOWNERS, workflow files, common catalog files |
| `summary` | core | `protected`, `required_reviews`, `enforce_admins`, `admin_teams`, `maintain_teams`, `push_teams`, `has_codeowners`, `workflow_count`, `topics`, `archived` |
| `actions`, `environments`, `collaborators`, `webhooks`, `codeowners_errors`, `custom_properties` | full | Actions settings and variable names, environment names, direct collaborators, webhooks, CODEOWNERS problems, custom properties if the org defines any |
| `snapshot` | both | When it was taken, tier, request count, and `errors` per section |

A `null` in `summary` means unknown. A section that cannot be read keeps its previous value and is noted in `snapshot.errors`.

**Budget and rate limit.** A repository costs about 4 requests in `core` and 11 in `full`. A run spends at most `budget` requests, and leaves at least 600 of your GitHub rate limit for other tools. Missing snapshots go first, then the oldest; the rest wait for a later run. A rate-limit answer stops the run.

**Secrets.** The tool stores and reads no token. Actions variables are read by name only, secrets are never read, webhook URLs are redacted, `gh api` output is never printed, and credentials inside remote URLs are redacted in messages and `--verbose` output. The snapshots still describe private repositories, so protect the root accordingly.

Example queries (set `ROOT` to your mirror root):

```bash
cd "$ROOT/.github/metadata"

# Default branch not protected
jq -r '.repositories | to_entries[] | select(.value.protected == false) | .key' index.json

# No CODEOWNERS file
jq -r '.repositories | to_entries[] | select(.value.has_codeowners == false) | .key' index.json

# Repositories a team administers
jq -r '.repositories | to_entries[] | select(.value.admin_teams // [] | index("platform")) | .key' index.json

# Protected, but no review required (reads the snapshot files)
jq -r 'select(.summary.protected and .summary.required_reviews == 0) | .repository.full_name' */*.json
```

`index.json` lists only repositories that are not retired. A `*/*.json` glob also reads the snapshots of retired ones.

## The daemon

```bash
mirror serve
```

It runs in the foreground until Ctrl-C or SIGTERM. It serves the API and, unless `--no-schedule` is given, starts each scheduled sync as a child process (`mirror github sync --config <path>`).

- Times in `schedule` are local. The daemon checks at least every 30 seconds.
- After sleep, one run starts for all the slots that were missed.
- At start-up it runs one catch-up sync if the latest slot of the past 24 hours has no sync since.
- A slot is skipped while the daemon's previous sync is still running.
- Config changes take effect without a restart.

The port is `--port`, else `[server] port` in `~/.config/databeets/mirror.toml`, else `4280`:

```toml
[server]
port = 4280
```

### LaunchAgent (macOS)

```bash
mkdir -p ~/Library/Logs/databeets ~/Library/LaunchAgents
mirror launchagent > ~/Library/LaunchAgents/xyz.databeets.mirror.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/xyz.databeets.mirror.plist
launchctl print gui/$(id -u)/xyz.databeets.mirror      # status
launchctl bootout gui/$(id -u)/xyz.databeets.mirror    # stop and unload
```

The plist records the paths of the `mirror` command and the config file, so use an installed `mirror` and generate it again if either path changes. The job gets its own `PATH` and, if your root came from the environment, `MIRROR_ROOT`. Other shell variables, such as `GH_TOKEN`, are not passed on. Logs are `mirror.out.log` and `mirror.err.log` in `~/Library/Logs/databeets/`.

**Without a daemon**, `mirror github launchagent` prints a job that only runs the sync at the scheduled times, with no API. Install it the same way under the name `xyz.databeets.mirror.github`; its logs are `mirror-github.out.log` and `mirror-github.err.log`.

## Status API

The API is read-only and listens on `127.0.0.1` only. It accepts `GET` and `HEAD`, has no authentication and sends no CORS headers, so a web page from another origin cannot read it. The `Host` header must be `127.0.0.1:<port>` or `localhost:<port>`. It is cheap enough to poll every 2 seconds.

| Endpoint | Returns |
| --- | --- |
| `/api/v1/health` | Daemon liveness and version |
| `/api/v1/sources` | The sources and whether they are configured |
| `/api/v1/status` | Status of every source |
| `/api/v1/sources/github/status` | Status of one source, including a run in progress |
| `/api/v1/sources/github/runs?limit=N&kind=sync\|metadata` | Run records, newest first (`limit` 1 to 200, default 20) |
| `/api/v1/sources/github/runs/<id>` | One run record |
| `/api/v1/sources/github/repositories?org=ALIAS&status=S` | Manifest entries. `status`: comma-separated list of `cloned`, `fetched`, `up_to_date`, `dirty`, `diverged`, `failed`, `skipped_large`, `retired`, `pending` |

Shortened responses (`...` marks omitted fields):

```bash
curl -s http://127.0.0.1:4280/api/v1/health
```

```jsonc
// GET /api/v1/health
{"ok": true, "version": "0.1.0", "pid": 27884, "started": "2026-12-30T14:49:17Z",
 "uptime_seconds": 2.0, "scheduler": true}

// GET /api/v1/sources
{"sources": [{"name": "github", "title": "GitHub repositories", "configured": true,
  "config_path": "/Users/me/.config/databeets/mirror-github.toml",
  "config_error": null, "status_url": "/api/v1/sources/github/status"}]}

// GET /api/v1/status
{"generated_at": "2026-12-30T14:49:20Z", "version": "0.1.0",
 "sources": {"github": {"source": "github", "...": "..."}}}

// GET /api/v1/sources/github/status
{"source": "github", "configured": true, "config_error": null,
 "root": "/Users/me/mirror", "next_run": "2026-12-30T23:15:00Z",
 "repositories": {"in_scope": 3, "cloned": 2, "fresh": 2, "stale": 0, "failed": 0, "...": 0},
 "last_run": {"id": "20261230T144917Z", "exit_status": 0, "...": "..."},
 "run": {"in_progress": false}, "...": "..."}

// GET /api/v1/sources/github/runs?limit=1&kind=sync
{"source": "github", "count": 1, "runs": [
  {"id": "20261230T144917Z", "kind": "sync", "exit_status": 0, "failures": [], "...": "..."}]}

// GET /api/v1/sources/github/runs/20261230T144917Z   (the record, without a wrapper)
{"id": "20261230T144917Z", "kind": "sync", "exit_status": 0, "...": "..."}

// GET /api/v1/sources/github/repositories?status=skipped_large
{"source": "github", "count": 1, "repositories": [
  {"key": "acme/big", "name": "big", "last_status": "skipped_large", "...": "..."}]}
```

`fresh` clones have been fetched since the last push GitHub reported; `stale` ones have not. `disk` is `null` until the daemon has measured it in the background. During a run, `run` has `in_progress: true` with `kind`, `phase`, `done`, `total`, `failed`, `current` and `elapsed_seconds`.

Errors have one shape:

```json
{"error": {"code": "not_found", "message": "unknown path: /api/v1/nope"}}
```

The codes are `bad_request` (400), `forbidden_host` (403), `not_found` (404), `method_not_allowed` (405), `not_configured` (409, for runs and repositories) and `internal_error` (500).

Without a daemon, `mirror status --json` prints the same object as `/api/v1/status`, and `mirror github status --json` the same as the source status.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| `gh is not authenticated` | Run `gh auth status` and `gh auth login`. Check scopes and SSO authorisation |
| Every clone fails over SSH | Load your key (`ssh-add`), test with `ssh -T git@github.com`, or use `transport = "https"` |
| `dirty` | Run `git status --ignored` in the clone. Move the files elsewhere or discard them. The next sync fetches the clone |
| `manifest entry skipped` | The manifest holds a key that is not `<alias>/<name>`. The next sync drops it |
| `diverged` | Move the folder out of the way (into `_retired/`, say). The next sync clones it again |
| `failed` | `mirror github status` shows the message. `mirror github sync --only <name> --verbose` shows the git output |
| `retirement skipped` | Run `mirror github plan` to see why, then `mirror github sync --force-retire` if intended. For an org you removed from the config, leave out `--org` |
| `another mirror github sync is running (pid N)` | Wait for it, or check that process. The lock is released when the process ends |
| Metadata stopped by a rate limit or budget | The remaining snapshots are refreshed by later runs. `status` shows why it stopped |
| `not scheduled:` in the daemon log | The config has an error. The message says which key |

## Adding a new source

A source implements the `Source` protocol in [`src/mirror/core/source.py`](src/mirror/core/source.py): its `name`, `title` and `item_kinds`; its command line (`main`); config discovery and schedule (`find_config`, `schedule`, `sync_args`, `launch_env`); and status and data access (`status`, `render_status`, `list_runs`, `get_run`, `list_items`). Put it in `src/mirror/sources/<name>/` and add it to [`src/mirror/core/registry.py`](src/mirror/core/registry.py). The CLI, daemon and API pick it up from there. See [`docs/architecture.md`](docs/architecture.md).

## Development

```bash
uv sync
uv run pytest
```

The tests run offline and do not touch your mirror or home folder.
