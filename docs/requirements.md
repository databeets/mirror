# mirror: requirements

This document is the functional specification of `mirror`, a databeets tool. It states what the
tool does, in numbered requirements. The companion document `architecture.md` states how the code
is divided into modules and which Python signatures cross module boundaries. Together the two
documents are complete: an implementer needs nothing else.

Requirement identifiers have the form `AREA-N`. "Must" marks a requirement; examples are
illustrations of the requirement next to them and are normative for formats.

## 1. Purpose and terms

`mirror` keeps read-only local copies of remote content so that people, scripts and coding agents
can search it locally (for example with `rg` and `jq`) without calling the remote service.

| Term | Meaning |
| --- | --- |
| source | A kind of mirror, named by a short lowercase word. Only `github` is specified here. Others (`confluence`, `google-docs`, `jira`) will be added later through the same interface |
| root | The folder that holds everything a source mirrors, plus its state folder |
| state folder | The folder `<root>/.<source>`; for the github source `<root>/.github`. It holds the manifest, run records, metadata snapshots, the lock, the progress file and temporary clones |
| org | A GitHub organisation or user account whose repositories are mirrored |
| alias | The short name of an org in the config. It is the name of the org's folder under the root |
| key | `<alias>/<name>`: identifies one repository in the manifest, the output and the API |
| scope | The set of repositories that the config says must be mirrored |
| clone | A local git clone of one repository at `<root>/<alias>/<name>` |
| manifest | `manifest.json`: one entry per repository the tool knows about |
| plan | The comparison of the scope with the manifest: what a sync would do |
| sync | One run that makes the clones match the scope: retire, clone, fetch, then the metadata step |
| retire | Move a clone that left the scope into `<root>/_retired/`. Nothing is deleted |
| metadata snapshot | A JSON file with one repository's settings as GitHub reports them |
| tier | How much a snapshot holds: `core` or `full` |
| run record | A JSON file written at the end of each sync and each metadata run |
| daemon | The long-running process started by `mirror serve`: scheduler plus HTTP API |
| slot | One `HH:MM` local time of a schedule, on one day |
| GitHub request | One `gh api` invocation. Each page of a paged list is one request |

## 2. General requirements

- GEN-1. The command is `mirror`. The Python package is `mirror`, in a `uv` project with a
  `src/mirror/` layout, built with hatchling, licensed MIT, version `0.1.0`. `python -m mirror`
  behaves like `mirror`.
- GEN-2. The tool must run on Python 3.11 or newer and use only the standard library at runtime.
  `pytest` is the only development dependency.
- GEN-3. The tool starts three external programs and no others: `git`, `gh` and `du`. Every read
  from GitHub's REST API goes through `gh api`. The tool never calls GitHub over HTTP itself.
- GEN-4. Supported platforms are macOS and Linux. Windows is out of scope.
- GEN-5. The tool only reads from GitHub. It must never change anything on GitHub.
- GEN-6. Inside the root the tool must never delete mirrored content. A clone that leaves the
  scope is moved (RET requirements). The only things the tool removes are its own scratch items:
  leftovers under `<root>/.github/tmp/` and the file `progress.json`.
- GEN-7. The tool must never edit, commit or push in a clone. A clone is a cache for reading; the
  only changes the tool makes in it are its fetch refspec (SYNC-19), `git fetch`, a checkout of the
  default branch (creating the local branch when it is missing) and a fast-forward merge.
- GEN-8. Every timestamp the tool writes (files, API, output) is UTC in the form
  `YYYY-MM-DDTHH:MM:SSZ` (seconds precision), called "UTC time" below. In file names the compact
  form `YYYYMMDDTHHMMSSZ` is used, called "UTC stamp". Schedule times are the only local times.
- GEN-9. Every JSON file the tool writes uses UTF-8, two-space indent, sorted keys, a trailing
  newline, and is written atomically: write a temporary file in the same folder, flush it to disk
  (`fsync`), rename it over the target, then flush the folder where the platform allows it. The lock file (LOCK-2) is the one exception: it is written in place.
- GEN-10. Error messages go to stderr in the form `mirror: error: <message>`. Warnings go to
  stderr in the form `warning: <message>`. Normal output goes to stdout.
- GEN-11. Sizes shown to people are formatted from kibibytes: 1,048,576 KiB or more as `X.Y GiB`,
  1,024 KiB or more as `X.Y MiB`, less as `N KiB` (one decimal, rounded half up).
- GEN-12. Durations in progress lines are `M:SS` below one hour and `H:MM:SS` from one hour.
  Durations in summary lines and JSON are seconds with one decimal (`131.0`).

## 3. Command line

### 3.1 Shape

- CLI-1. The shape is `mirror <top-level command>` or `mirror <source> <command>`. A word is
  treated as a source when it is a registered source name.
- CLI-2. Top-level commands:

  | Command | Does |
  | --- | --- |
  | `mirror --version` | Prints `mirror <version>` and exits 0 |
  | `mirror sources` | Prints one line per registered source: `<name>  <title>`, sorted by name |
  | `mirror status [--json] [--config SOURCE=PATH]...` | Status of every registered source (STAT) |
  | `mirror serve [--port N] [--no-schedule] [--config SOURCE=PATH]...` | Runs the daemon (DMN, API) |
  | `mirror launchagent [--port N] [--config SOURCE=PATH]...` | Prints the daemon's LaunchAgent plist (LA) |

- CLI-3. Commands of the github source:

  | Command | Does |
  | --- | --- |
  | `mirror github plan [--org ALIAS] [--verbose]` | Prints the plan; writes nothing (PLAN) |
  | `mirror github sync [--org ALIAS] [--limit N] [--only NAME] [--dry-run] [--force-retire] [--no-metadata] [--quiet \| --verbose]` | Performs the plan (SYNC) |
  | `mirror github metadata [--org ALIAS] [--only NAME] [--limit N] [--tier core\|full] [--max-age DAYS] [--budget N] [--force] [--diff] [--quiet \| --verbose]` | Refreshes due metadata snapshots (META) |
  | `mirror github status [--org ALIAS] [--json]` | Prints the source status (STAT) |
  | `mirror github config [--json]` | Prints the effective settings and the files read (CFG-30) |
  | `mirror github launchagent` | Prints the no-daemon LaunchAgent plist (LA) |

- CLI-4. Every github command accepts `--config PATH`. Top-level commands accept
  `--config SOURCE=PATH` any number of times, at most once per source; an unknown source name or a
  value without `=` is a usage error.
- CLI-5. `--quiet` and `--verbose` cannot be combined; giving both is a usage error.
- CLI-6. `--limit N` requires an integer of 1 or more. `--budget N` requires an integer of 1 or
  more. `--max-age DAYS` requires a number of 0 or more. `--port N` requires an integer from 1024
  to 65535. `--org ALIAS` must name an alias of the config; otherwise the command stops with exit
  code 2 and the message `unknown org alias: <ALIAS>`.
- CLI-7. `--only NAME` accepts `name` or `alias/name`, compared case-insensitively. A bare `name`
  selects that repository in every alias that has it. When nothing in the plan (for `sync`) or in
  the manifest (for `metadata`) matches, the command stops with exit code 2 and the message
  `no repository matches --only <NAME>`.
- CLI-8. `mirror` with no arguments, or `mirror github` with no command, prints the usage text
  to stderr and exits 2.

### 3.2 Exit codes

- EXIT-1. Exit code 0: the command did what was asked.
- EXIT-2. Exit code 1: the command ran, and at least one of these happened: a repository ended
  with status `failed`; an org could not be read from GitHub; GitHub's answer held an invalid
  repository name (GH-8); the metadata of a repository could
  not be read (metadata `failed`); a rate limit stopped a metadata run; the rate limit could not
  be read (BUD-3); the run was interrupted (SYNC-40).
- EXIT-3. Exit code 2: the command could not run: usage error, config error, `gh` or `git` missing,
  `gh` not authenticated, another run holding the lock, unreadable manifest, port in use.
- EXIT-4. These outcomes alone never cause exit code 1: repositories reported `dirty` or
  `diverged`; a metadata run that stopped because the budget or `--limit` was used up; held-back
  retirements (RET-6); names reported "not on GitHub".

## 4. Configuration

### 4.1 Files

- CFG-1. Each source has one config file named `mirror-<source>.toml`. For github it is
  `mirror-github.toml`.
- CFG-2. The config file is the first of these that applies: the path given with `--config`; then
  `mirror-github.toml` in the current working folder; then
  `~/.config/databeets/mirror-github.toml`. When `--config` is given, only that path is tried.
  When none exists the error is `no config file found; tried: <path>, <path>`.
- CFG-3. The file must be valid TOML. Unknown sections and unknown keys are config errors that
  name the file and the dotted key, for example
  `mirror-github.toml: unknown key [mirror] colne`. A value of the wrong type is a config error
  naming the key and the expected type. A TOML boolean is not accepted where an integer or number
  is expected.
- CFG-4. Three optional machine files live in `~/.config/databeets/`: `mirror-<source>.toml`
  (CFG-2), `mirror.env` (CFG-20) and `mirror.toml` (CFG-25).

### 4.2 The github config schema

- CFG-5. The file has these sections and keys and no others:

  ```toml
  [mirror]
  root = "$MIRROR_ROOT"        # required
  workers = 8
  clone = "blobless"           # blobless | shallow | full
  size_cap_mb = 1024
  schedule = "06:15"           # one "HH:MM" string, or a list: ["06:15", "18:15"]
  rate_sleep_seconds = 0
  transport = "ssh"            # ssh | https

  [orgs.acme]                  # the table name is the alias
  github = "acme"              # required
  mode = "all-non-archived"    # required: explicit | all-non-archived
  include = []
  exclude = []
  allow_large = ["big-assets"]
  include_forks = true

  [orgs.beets]
  github = "databeets"
  mode = "explicit"
  include = ["api", "web"]

  [roster]
  path = ""

  [metadata]
  enabled = true
  tier = "core"                # core | full
  max_age_days = 7
  budget = 1500
  workers = 4
  ```

- CFG-6. Keys of `[mirror]`:

  | Key | Type and range | Default | Meaning |
  | --- | --- | --- | --- |
  | `root` | string, required | none | The mirror root (CFG-15) |
  | `workers` | integer 1 to 32 | 8 | Threads running git operations at once |
  | `clone` | `blobless`, `shallow` or `full` | `blobless` | How new clones are made (SYNC-12). Clones already on disk keep their mode |
  | `size_cap_mb` | integer, 1 or more | 1024 | A repository whose GitHub `size` is larger than this many mebibytes is not cloned unless it is in `allow_large` |
  | `schedule` | one `HH:MM` string or a list of them | `"06:15"` | Local times of the scheduled syncs (CFG-10) |
  | `rate_sleep_seconds` | number, 0 or more | 0 | Minimum gap between the starts of two git operations, across all workers |
  | `transport` | `ssh` or `https` | `ssh` | Which clone URL new clones use: GitHub's `ssh_url` or `clone_url` |

- CFG-7. Keys of `[orgs.<alias>]`:

  | Key | Type | Default | Meaning |
  | --- | --- | --- | --- |
  | `github` | non-empty string, required | none | The GitHub organisation or user login |
  | `mode` | `explicit` or `all-non-archived`, required | none | `all-non-archived`: every non-archived repository of the org. `explicit`: only the `include` list |
  | `include` | list of strings | `[]` | Repository names added on top of the mode. The only way an archived repository is mirrored |
  | `exclude` | list of strings | `[]` | Repository names removed from the scope |
  | `allow_large` | list of strings | `[]` | Repository names mirrored even when over the size cap |
  | `include_forks` | boolean | `true` | `false` leaves forks out of the mode. A fork named in `include` is still mirrored |

- CFG-8. Rules for `[orgs]`:
  1. At least one org must be configured.
  2. An alias must match `^[A-Za-z0-9][A-Za-z0-9._-]*$`. Aliases must be unique when compared
     case-insensitively.
  3. Two aliases must not name the same `github` value (compared case-insensitively).
  4. A repository name in `include`, `exclude` or `allow_large` must be non-empty and must not
     contain `/` or whitespace.
  5. A name that appears in both `include` and `exclude` of one org (compared case-insensitively)
     is a config error.
  6. Repeating a name inside one list is allowed and has no effect.
  7. `mode = "explicit"` with an empty `include` is allowed and gives an empty scope.
- CFG-9. `[roster] path` is a reserved key. It must be a string (default `""`). It is parsed and
  otherwise ignored. When it is not empty, `plan` and `sync` print
  `warning: [roster] path is set but rosters are not supported yet; ignored`. This warning is
  shown even with `--quiet`.
- CFG-10. `schedule` rules: each time is exactly `HH:MM`, two digits each, `00:00` to `23:59`.
  A single string is treated as a list of one. The effective schedule is the list with duplicates
  removed, sorted ascending. An empty list is allowed and means "never scheduled".
- CFG-11. Keys of `[metadata]`:

  | Key | Type and range | Default | Meaning |
  | --- | --- | --- | --- |
  | `enabled` | boolean | `true` | `true`: every sync ends with the metadata step. `false`: only `mirror github metadata` refreshes snapshots |
  | `tier` | `core` or `full` | `core` | What a snapshot holds (SNAP-2) |
  | `max_age_days` | number, 0 or more | 7 | A snapshot older than this is due |
  | `budget` | integer, 1 or more | 1500 | GitHub requests one run may spend on metadata (BUD) |
  | `workers` | integer 1 to 16 | 4 | Threads reading metadata at once |

- CFG-12. All sections except `[mirror]` and at least one `[orgs.<alias>]` are optional. A file
  that holds only the keys listed in CFG-5, without `transport` and with `schedule` as one string,
  must load.

### 4.3 Root resolution

- CFG-15. The value of `root` may be an absolute path, a path starting with `~`, or a path that
  contains `$MIRROR_ROOT` or `${MIRROR_ROOT}`.
- CFG-16. The root is resolved in this order:
  1. When the override file (CFG-20) exists and sets the root, that value is the root. The
     config's `root` and the process environment are not consulted.
  2. Otherwise every `$MIRROR_ROOT` and `${MIRROR_ROOT}` in `root` is replaced by the value of
     the process environment variable `MIRROR_ROOT`. When `root` refers to the variable and the
     variable is unset or empty, that is the config error
     `[mirror] root uses $MIRROR_ROOT, which is not set (set it in the environment or in ~/.config/databeets/mirror.env)`.
  3. A leading `~` or `~/` is replaced by the home folder.
  4. Any `$` left in the value is a config error (no other variable is expanded). The result must
     be an absolute path; otherwise it is a config error.
- CFG-17. The resolved root is recorded together with where it came from: `override file`,
  `environment` or `config`.
- CFG-18. Loading the config never creates the root. `sync` and `metadata` create the root and the
  state folder when missing (including parents). `plan`, `status` and `config` never create them.

### 4.4 Override file and daemon settings

- CFG-20. The override file `~/.config/databeets/mirror.env` is optional. Format: one `KEY=VALUE`
  per line; blank lines and lines whose first non-blank character is `#` are ignored; whitespace
  around the key and the value is removed; one pair of matching single or double quotes around
  the value is removed; a leading `~` in the value is expanded to the home folder. The prefix
  `MIRROR_` on the key is optional, so the only accepted key may be written `ROOT` or
  `MIRROR_ROOT`.
- CFG-21. Any other key, a line without `=`, an empty value, a repeated key, or a value that is
  not an absolute path after `~` expansion is a config error naming the file and the line number,
  for example `/Users/me/.config/databeets/mirror.env:3: unknown key FOO`.
- CFG-22. The override file applies to every source: all sources share one root, each with its
  own state folder.
- CFG-25. The daemon settings file `~/.config/databeets/mirror.toml` is optional. Its only
  content is `[server] port = <integer 1024 to 65535>` (default 4280). Unknown sections or keys
  are config errors.

### 4.5 The `config` command

- CFG-30. `mirror github config` prints the config path, every file read, the root with where it
  came from, and every effective setting including defaults. With `--json` it prints this object:

  ```json
  {
    "source": "github",
    "config_path": "/Users/me/.config/databeets/mirror-github.toml",
    "files_read": ["/Users/me/.config/databeets/mirror-github.toml", "/Users/me/.config/databeets/mirror.env"],
    "root": "/Users/me/data/mirror",
    "root_from": "override file",
    "mirror": {"workers": 8, "clone": "blobless", "size_cap_mb": 1024, "schedule": ["06:15"],
               "rate_sleep_seconds": 0, "transport": "ssh"},
    "orgs": {"acme": {"github": "acme", "mode": "all-non-archived", "include": [], "exclude": [],
                      "allow_large": ["big-assets"], "include_forks": true}},
    "roster": {"path": ""},
    "metadata": {"enabled": true, "tier": "core", "max_age_days": 7, "budget": 1500, "workers": 4}
  }
  ```

  The text form prints the same facts as `key = value` lines grouped under the section names; its
  exact layout is not normative. The command reads no GitHub data and needs neither `gh` nor `git`.

## 5. Layout on disk

- LAY-1. Layout under the root:

  ```text
  <root>/
    README.md                      written once by the tool
    <alias>/<name>/                one clone per repository
    _retired/<alias>/<name>/       clones that left the scope
    .github/                       state folder of the github source
      manifest.json
      runs/<UTC stamp>.json            one record per sync
      runs/metadata-<UTC stamp>.json   one record per metadata run
      metadata/<alias>/<name>.json     metadata snapshots
      metadata/index.json
      sync.lock
      progress.json                present only while a run is in progress
      tmp/<alias>/<name>/          clones in the making
  ```

- LAY-2. Because aliases start with a letter or digit (CFG-8), an alias folder can never collide
  with `_retired` or with a state folder. The aliases `README.md` and `index.json` (any letter
  case) are rejected as a config error: they would collide with `<root>/README.md` and
  `metadata/index.json`.
- LAY-3. Clone folders and snapshot files use GitHub's spelling of the repository name as it was
  when the manifest entry was created.
- LAY-4. When `<root>/README.md` does not exist, `sync` and `metadata` write it with this text and
  never rewrite it:

  ```text
  # Mirror

  This folder is maintained by the `mirror` tool. It is a read-only cache for searching.

  - `<alias>/<name>/` are clones of remote repositories. Do not edit, commit or push here.
  - `_retired/` holds clones that left the configured scope. Delete them by hand to free space.
  - `.github/` holds the tool's state: manifest, run records and metadata snapshots.
  ```

- LAY-5. A run record file name that already exists gets a numeric suffix: `<stamp>-2.json`,
  `<stamp>-3.json`, and so on. The file name without `.json` is the record's `id`.
- LAY-6. A path is built only from an alias that matches the pattern of CFG-8 and a repository name
  that is valid by GH-8. Anything else is refused as an internal error, so that no path can leave
  its folder.

## 6. Reading GitHub

- GH-1. Before any GitHub read, `plan`, `sync` (also with `--dry-run`) and `metadata` run
  `gh auth status`. When `gh` cannot be started the command stops with exit code 2 and
  `gh not found on PATH`. When it exits non-zero the command stops with exit code 2 and
  `gh is not authenticated: run "gh auth status" and "gh auth login"`. This check is not counted
  as a GitHub request. `sync` also stops with exit code 2 and `git not found on PATH` when
  `git --version` cannot be started.
- GH-2. A GitHub read is the command `gh api <path>` or `gh api <path> --jq <expression>`, where
  `<path>` has no leading slash. Each invocation counts as one GitHub request, whatever its
  outcome. The run's request counter is the number of invocations.
- GH-3. A read succeeded when `gh` exits 0 and stdout parses as JSON. Otherwise it failed; the
  HTTP status and message are taken from the last stderr line of the form
  `gh: <message> (HTTP <status>)`. Without such a line the status is unknown and the message is
  the first non-empty stderr line.
- GH-4. A failed read is a "rate-limit answer" when its status is 403 or 429 and its message
  contains `rate limit` (case-insensitive).
- GH-5. Paged lists are read with `per_page=100&page=N`, starting at page 1, one request per
  page, until a page holds fewer than 100 items. `actions/variables`, where GitHub returns at most
  30 items per page, is read with `per_page=30` until a page holds fewer than 30.
- GH-6. A `gh api` invocation that runs longer than 60 seconds is ended and counts as a failed
  read with the message `timed out after 60 s`.
- GH-7. The "error note" for a failed read is: `not permitted (403)` for status 403,
  `not found (404)` for status 404, `<message> (HTTP <status>)` for any other status, and
  `<message>` when the status is unknown.
- GH-8. A repository name from GitHub is valid when it matches `^[A-Za-z0-9._-]+$` and is not `.`
  or `..`; an `owner.login` is valid when it matches `^[A-Za-z0-9_-]+$`. A repository with an
  invalid name or owner, in a listing or in a lookup, is skipped: it gets no action, and neither
  does a manifest entry of the name it was listed or asked for under. The rest of the org is
  handled as usual. It is reported as
  `failed org <alias>: repository skipped: invalid name in GitHub's answer: "<name>"` (or
  `invalid owner`), the value written as a JSON string of at most 120 characters, and leads to exit
  code 1.

## 7. Scope

- SCOPE-1. An org listing reads `orgs/{org}/repos?type=all&per_page=100&page=N` (GH-5). When
  page 1 answers 404, `{org}` is a user account, and the tool reads `user`, the authenticated
  account (one request, at most once per run):
  1. When its `login` equals `{org}` case-insensitively, the listing is read from
     `user/repos?affiliation=owner&visibility=all&per_page=100&page=N`, which includes private
     repositories.
  2. Otherwise, also when `user` answers 403 or 404 (a token without a user) and that is not a
     rate-limit answer, it is read from `users/{org}/repos?type=all&per_page=100&page=N`, which
     holds public repositories only. `plan` says so (PLAN-6).
  3. Any other failure of `user` makes the org unreadable (SCOPE-8): the public listing would make
     private repositories look deleted.

  In both listings only repositories whose `owner.login` equals `{org}` case-insensitively are kept.
- SCOPE-2. From each repository object the tool uses: `name`, `full_name`, `owner.login`,
  `ssh_url`, `clone_url`, `default_branch`, `pushed_at`, `size` (KiB), `archived`, `fork`.
- SCOPE-3. An individual lookup reads `repos/{org}/{name}` (one request). Status 404 means the
  name is "not on GitHub". An answer whose `owner.login` differs from `{org}` (compared
  case-insensitively) also counts as "not on GitHub", with the note `moved to <full_name>`.
- SCOPE-4. When an answer's `name` differs from the name asked for, the tool reports a rename:
  `<asked> -> <answered>`. The repository is mirrored under the answered name. This covers both a
  different spelling (letter case) and a real rename.
- SCOPE-5. All repository names are compared case-insensitively.
- SCOPE-6. Scope of one org, in order:
  1. Base set. `all-non-archived`: read the listing; take every repository that is not archived
     and, when `include_forks` is `false`, not a fork. `explicit`: the base set is empty and no
     listing is read.
  2. Add `include`. `all-non-archived`: a name found in the listing is added even when archived
     or a fork; a name missing from the listing is looked up individually (SCOPE-3). `explicit`:
     every name is looked up individually.
  3. Remove every name in `exclude`.
  4. Mark as "large" every remaining repository whose `size` is greater than
     `size_cap_mb × 1024` and whose name is not in `allow_large`.
- SCOPE-7. The scope of an org therefore has two parts: repositories to mirror, and large
  repositories that are set aside.
- SCOPE-8. An org is "unreadable" when its listing fails (any failure other than the 404 fallback
  of SCOPE-1, or a 404 from the fallback too) or when any individual lookup fails with something
  other than 404. For an unreadable org no operation of any kind is planned: no clone, no fetch,
  no retirement, no manifest change. The failure is reported as `failed org <alias>: <error note>`
  and leads to exit code 1.
- SCOPE-9. For each repository in the manifest that is outside the scope, the tool determines
  one reason, the first that applies:

  | Reason | Applies when |
  | --- | --- |
  | `org removed from config` | The entry's alias is not in the config |
  | `excluded` | The name is in `exclude` |
  | `not in include list` | Mode `explicit` and the name is not in `include` |
  | `not on GitHub` | The name is not in the listing, or its lookup said so |
  | `archived` | The listing shows it archived |
  | `fork (include_forks = false)` | The listing shows it is a fork and forks are left out |
  | `over size cap` | It is large (SCOPE-6 step 4) and has a clone |

  A large repository is in scope but set aside, so `over size cap` is its only possible reason,
  also when it is archived or a fork and named in `include`.

- SCOPE-10. With `--org ALIAS` only that org is resolved, and only manifest entries of that alias
  are considered. Without `--org`, manifest entries whose alias is no longer in the config are
  considered too (reason `org removed from config`).

## 8. Plan

- PLAN-1. The plan assigns one action to every repository in scope and to every manifest entry
  of the orgs considered. "Has a clone" means: the manifest entry has `cloned_at` set, its
  `last_status` is not `retired`, and the folder `<root>/<alias>/<name>` exists.

  | Action | Applies when |
  | --- | --- |
  | `clone` | To mirror, and it does not have a clone |
  | `fetch` | To mirror, has a clone, and FETCH-1 says a fetch is needed |
  | `up_to_date` | To mirror, has a clone, no fetch needed |
  | `skip_large` | Large and without a clone |
  | `retire` | Has a clone and is outside the part of the scope to mirror (SCOPE-9 gives the reason) |
  | `drop` | A manifest entry outside the scope that is not `retired` and does not have a clone |

- PLAN-2. A manifest entry with `last_status` `retired` that is still outside the scope gets no
  action and stays as it is. When its repository is back in scope it gets `clone` (or
  `skip_large`).
- PLAN-3. A manifest entry is matched to a scope repository by key, case-insensitively. When
  GitHub now spells the name with different letter case, the entry keeps its key, its `name` and
  its folder.
- FETCH-1. A fetch is needed when any of these holds: `last_fetch` is empty; GitHub's `pushed_at`
  is later than `last_fetch`; GitHub's `default_branch` differs from the entry's; the entry's
  `last_status` is `failed`, `dirty` or `diverged`. A missing `pushed_at` is never "later".
- PLAN-4. "Operations" are the actions `retire`, `clone` and `fetch`, ordered by alias, then by
  name, both compared case-insensitively.
- PLAN-5. `mirror github plan` resolves the scope, builds the plan and prints it. It writes
  nothing, takes no lock and creates no folder. Its exit code is 1 when an org is unreadable
  or an invalid repository was skipped (GH-8), otherwise 0.
- PLAN-6. Plan output, per org in alias order, then totals:

  ```text
  acme (github acme, all-non-archived): 536 in scope
    to clone: 3 (1.2 GiB)
    to fetch: 12
    up to date: 519
    skipped_large: 2
      big-assets 2.3 GiB
      media 1.4 GiB
    to retire: 1
      old-api (archived)
    not on GitHub: 1
      ghost
    renamed: 1
      Old-Name -> new-name
  beets (github databeets, explicit): 2 in scope
    to clone: 0
    to fetch: 1
    up to date: 1
  Totals: to clone 3 (1.2 GiB), to fetch 13, up to date 520, skipped_large 2, to retire 1
  GitHub requests: 9
  Metadata (core tier, max age 7 days, budget 1500 requests): 538 of 538 snapshots due (538 missing, 0 stale, 0 fresh); a run would refresh 374 with about 1497 GitHub requests, and 164 in later runs
  ```

  1. "in scope" counts repositories to mirror plus large ones.
  2. The size after "to clone" is the sum of the GitHub sizes of the repositories to clone.
  3. The lines `to clone`, `to fetch` and `up to date` are always printed. The blocks
     `skipped_large`, `to retire`, `to drop`, `not on GitHub` and `renamed` are printed only when
     not empty, always with their names. A "not on GitHub" name with a note prints as
     `ghost (moved to other/ghost)`. `to drop` names print without a reason.
  4. With `--verbose` the names under `to clone` (each with its size), `to fetch` and
     `up to date` are listed too, indented like the other names.
  5. An unreadable org prints `acme (github acme, all-non-archived): unreadable: <error note>`
     and no blocks.
  6. An org whose retirements trip the guard (RET-5) prints, under `to retire`:
     `    mass-retirement guard: 30 retirements would be held back (limit: 20, or 10% of 120 entries); sync --force-retire performs them`.
  7. An alias no longer in the config prints as `<alias> (removed from config)` with its
     `to retire` and `to drop` blocks.
  8. An org read from the public listing of SCOPE-1 prints, below its first line,
     `  note: <github> is another user's account; only its public repositories are visible`.
  9. Skipped repositories (GH-8) are listed in a last block `failed`, printed only when not empty,
     each as `repository skipped: ...`.
- PLAN-7. The last line describes the metadata step, computed from the snapshots on disk without
  GitHub reads (BUD-9). When `[metadata] enabled` is `false` the line is
  `Metadata: not part of sync ([metadata] enabled = false)`.

## 9. Sync

### 9.1 Order of a run

- SYNC-1. `mirror github sync` performs these steps in order:
  1. Load the config. Check `gh` and `git` (GH-1).
  2. Create the root and state folder if missing; write `README.md` if missing (LAY-4).
  3. Take the lock (LOCK). Start the progress file (PROG) in phase `scope`.
  4. Load the manifest. An unreadable manifest stops the run with exit code 2 (MAN-3).
  5. Resolve the scope and build the plan. Print the roster warning if it applies.
  6. Refresh the GitHub facts of every in-scope manifest entry (MAN-6), create entries for new
     repositories, record `skip_large` repositories, remove `drop` entries, and save the manifest.
  7. Select the operations (SYNC-3).
  8. Retire phase: perform the selected retirements one at a time, in order.
  9. Git phase: perform the selected clones and fetches with `workers` threads.
  10. Metadata step (SYNC-30).
  11. Write the run record, print the summary line, remove the progress file, release the lock.
- SYNC-2. Steps 6 to 9 apply only to readable orgs (SCOPE-8).
- SYNC-3. Selection of operations: start from the plan's operations in order (PLAN-4); remove the
  retirements of orgs held back by the guard (RET-5); with `--only`, keep only matching
  repositories; with `--limit N`, keep the first N. Clones and fetches that were not selected are
  counted as `pending` in the run record. Unselected retirements are not counted.
- SYNC-4. `--dry-run` performs steps 1, 5 and 7, prints one line per selected operation in the
  form `would <action> <key>` (retirements as `would retire <key> (<reason>)`), prints the guard
  warning if it applies, then prints `dry run: <N> operations; GitHub requests <M>`. It takes no
  lock, creates no folder and writes no file. The metadata step does not run.
- SYNC-5. `--org` and `--only` narrow the metadata step too. `--limit` does not; the metadata
  budget limits that step.

### 9.2 Git environment

- SYNC-8. Every `git` command runs with `GIT_TERMINAL_PROMPT=0`. When the environment has no
  `GIT_SSH_COMMAND`, git runs with `GIT_SSH_COMMAND=ssh -o BatchMode=yes`. A `GIT_SSH_COMMAND`
  that is already set is passed through unchanged. This makes a missing credential fail at once
  instead of waiting for input. The variables that point git at another repository (`GIT_DIR`,
  `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`,
  `GIT_COMMON_DIR`, `GIT_NAMESPACE`) are removed from the environment of every `git` command.
- SYNC-9. `git clone`, `git fetch`, `git checkout` and `git merge` are ended after 3600 seconds and
  then count as failed with the message `timed out after 3600 s`. (In a blobless clone the last two
  download file contents.) Other git commands are ended after 120 seconds.
- SYNC-10. When `rate_sleep_seconds` is greater than 0, the start of each clone or fetch
  operation waits until at least that long has passed since the start of the previous one, across
  all workers.

### 9.3 Clone

- SYNC-12. Clone commands, where `<url>` is `ssh_url` for transport `ssh` and `clone_url` for
  `https`, and `<tmp>` is `<root>/.github/tmp/<alias>/<name>`:

  | `clone` setting | Command |
  | --- | --- |
  | `blobless` | `git clone --filter=blob:none <url> <tmp>` |
  | `shallow` | `git clone --depth 1 --no-single-branch <url> <tmp>` |
  | `full` | `git clone <url> <tmp>` |

- SYNC-13. Before cloning, a leftover `<tmp>` from an interrupted run is removed. After a
  successful clone `<tmp>` is renamed to `<root>/<alias>/<name>`. After a failed clone `<tmp>` is
  removed. A clone therefore appears in its final place complete or not at all. Before removing
  `<tmp>` the tool checks that it lies, with links resolved, strictly inside `<root>/.github/tmp/`;
  otherwise nothing is removed and the operation fails with `refusing to remove <tmp>: ...`.
- SYNC-14. On success the entry gets `clone_mode` from the config, `cloned_at` and `last_fetch`
  set to the UTC time the operation started, `last_status` `cloned`, and an empty `last_error`.
  An empty repository clones successfully.
- SYNC-15. Adoption. When `<root>/<alias>/<name>` already exists at clone time, the tool runs
  `git -C <path> remote get-url origin`. The folder is adopted when the URL names the same
  `owner/name` as the repository, compared case-insensitively, in any of these forms, each with
  or without a trailing `.git` or `/`: `git@github.com:owner/name`, `ssh://git@github.com/owner/name`,
  `https://github.com/owner/name`.
- SYNC-16. An adopted folder gets its `clone_mode` detected: `shallow` when
  `git -C <path> rev-parse --is-shallow-repository` prints `true`; otherwise `blobless` when
  `git -C <path> config --get remote.origin.partialclonefilter` prints `blob:none`; otherwise
  `full`. It is then fetched as in SYNC-20. `cloned_at` is the adoption time. An adoption prints
  `adopt <key>` and counts as `cloned` when the fetch succeeds; when the fetch ends `dirty`,
  `diverged` or `failed` it counts as that, with `cloned_at` still set. After a successful
  adoption `last_status` is `cloned`.
- SYNC-17. Anything else in the way (a file, a folder that is not a git clone, a clone of another
  repository) makes the operation fail with
  `path exists and is not a clone of <owner>/<name>`. The path is left untouched.
- SYNC-18. Changing `transport` or `clone` in the config does not change clones already on disk.
- SYNC-19. After every clone, before the rename, and before every `git fetch`, the tool reads
  `git config --get-all remote.origin.fetch`. When `+refs/heads/*:refs/remotes/origin/*` is not
  among the values, it is set with `git config --replace-all`. Without it a clone made for a single
  branch, or from an empty repository, would never see a new default branch. Failure means `failed`.

### 9.4 Fetch

- SYNC-20. A fetch of the clone at `<path>` with GitHub default branch `<D>` runs these steps
  (every git command as `git -C <path> ...`):
  1. `git status --porcelain=v1 -z --ignored=matching --untracked-files=all`. The output is a
     list of entries ended by NUL, each `XY <path>` with the path unquoted; an entry whose `XY`
     holds `R` or `C` is followed by one more NUL-ended field, its old path, which is not an
     entry. An entry is *noise* when its `XY` is `??` (untracked) or `!!` (ignored), its path does
     not end with `/`, and the part of the path after the last `/` is exactly `.DS_Store`: the
     file macOS Finder leaves in any folder that is looked at, at the root of the clone or in any
     folder below it. Names that only contain it (`x.DS_Store`, `.DS_Store.bak`, `.ds_store`), a
     folder of that name, and a tracked `.DS_Store` that is modified, deleted or staged are not
     noise. When any entry is not noise the clone is `dirty`: nothing else runs, and `last_error`
     is `<N> changed, untracked or ignored paths` where N is the number of entries that are not
     noise. Ignored files count because a fast-forward would overwrite them. The last option
     overrides a `status.showUntrackedFiles = no` in the user's git config. A clone whose only
     entries are noise is not dirty: the steps below run as for a clean clone, the noise files
     are never deleted, changed or cleaned, and a successful fetch gives `fetched` as usual.
  2. The refspec check of SYNC-19, then `git fetch --prune origin`, for every clone mode. Failure
     means `failed`.
  3. `git rev-parse --verify --quiet refs/remotes/origin/<D>`. On a non-zero exit,
     `git for-each-ref --count=1 refs/remotes/origin/` tells whether origin has any branch. No
     output means the repository is empty: the fetch is complete and successful. Otherwise it is
     `failed` with `origin has no branch <D>, which GitHub names as the default branch`.
     When step 1 found noise files, `git ls-tree -r -z --name-only refs/remotes/origin/<D> --
     <noise paths>` (at most 200 paths a command) then tells whether origin's default branch
     holds a file at one of those very paths, which a checkout or fast-forward could write over.
     If it does, the clone is `dirty`, nothing else runs, and `last_error` is
     `origin/<D> has a file where a local <path> lies` (`<path> and <K> more` for several).
  4. `git symbolic-ref --short -q HEAD`. When the output differs from `<D>` (or the command
     fails), the default branch is checked out: `git checkout <D> --` when
     `git rev-parse --verify --quiet refs/heads/<D>` succeeds, otherwise
     `git checkout -b <D> --track origin/<D> --`. This works also when a tracked path has the same
     name as the branch. Failure means `failed`.
  5. `git rev-parse --verify --quiet HEAD`. When HEAD does not resolve (a clone made while the
     repository was empty), go to step 7.
  6. `git merge-base --is-ancestor HEAD refs/remotes/origin/<D>`. Exit 1 means `diverged`:
     nothing else runs, `last_error` is `<D> cannot fast-forward to origin/<D>`. Any other
     non-zero exit means `failed`.
  7. `git merge --ff-only refs/remotes/origin/<D>`. Failure means `failed`.
  A clone folder without a `.git` entry is `failed` with `the folder is not a git clone` before
  step 1: git would otherwise act on a repository that the root happens to lie in (GEN-7).
- SYNC-21. On success the entry gets `last_fetch` set to the UTC time the operation started,
  `last_status` `fetched`, the new `default_branch`, and an empty `last_error`.
- SYNC-22. `dirty` and `diverged` leave the clone exactly as found (apart from step 2 having
  fetched, in the `diverged` case). They are not merged, reset or cleaned. The fetch is tried
  again on every later sync (FETCH-1).
- SYNC-23. A failed git command gives `last_status` `failed` and `last_error` set to the last
  line of the command's stderr that starts with `fatal:` or `error:` (the last non-empty line
  when there is none), at most 300 characters, or `git exited <code>` when
  stderr is empty. Credentials in URLs are redacted first (SEC-6).
- SYNC-24. A repository with action `up_to_date` runs no git command. Its entry gets
  `last_status` `up_to_date` and an empty `last_error` in step 6 of SYNC-1.

### 9.5 Skip-large

- SYNC-26. A repository with action `skip_large` is recorded in the manifest with `last_status`
  `skipped_large` and nothing is cloned. A line `skip-large <key> <size>` is printed. When the
  manifest already holds a `retired` entry for it, that entry is kept unchanged.
- SYNC-27. A repository that grows past the cap after it was cloned is retired with reason
  `over size cap`, unless it is in `allow_large`.

### 9.6 Retire

- RET-1. Retiring renames `<root>/<alias>/<name>` to `<root>/_retired/<alias>/<name>`, creating
  parent folders as needed. When the target already exists, the target is
  `<root>/_retired/<alias>/<name>.<UTC stamp>` instead.
- RET-2. The entry gets `last_status` `retired`, `retired_at`, `path` set to the new location
  relative to the root, and `last_error` empty. A retirement prints `retire <key> (<reason>)`.
- RET-3. When the rename fails the entry gets `last_status` `failed` with the system's message,
  and the line `failed retire <key>: <message>` is printed.
- RET-4. A `drop` action removes the manifest entry and touches nothing on disk. With `--verbose`
  it prints `drop <key> (no clone; left the scope)`.
- RET-5. Mass-retirement guard. For each org, let R be the number of `retire` actions in its
  whole plan (before `--only` and `--limit`), and E the number of its manifest entries whose
  `last_status` is not `retired`. The guard trips for that org when `R > 20` or `R > 0.10 × E`.
  Examples: 2 of 14 trips (14.3%); 1 of 14 does not; 1 of 5 trips; 21 of 1000 trips.
- RET-6. When the guard trips and `--force-retire` is not given, none of that org's retirements
  are performed. Sync prints
  `warning: <alias>: <R> retirements held back by the mass-retirement guard (limit: 20, or 10% of <E> entries). A short GitHub listing is the usual cause: check "gh auth status" and the token's SSO authorisation. Run "mirror github plan --org <alias>" to see them and "mirror github sync --force-retire" if they are intended.`
  For an alias that is no longer in the config, ` --org <alias>` is left out: it would be refused
  (CLI-6).
  It records `{"<alias>": R}` under `retirement_skipped` in the run record and carries on with
  everything else. This warning is shown even with `--quiet`.
- RET-7. With `--force-retire` the guard is not applied.
- RET-8. A retired repository's metadata snapshot file stays on disk and leaves `index.json`
  (IDX-3).

### 9.7 Metadata step

- SYNC-30. After the git phase, still under the lock, sync runs the metadata step: the same
  refresh as `mirror github metadata` with the config's `tier`, `max_age_days`, `budget` and
  `workers`, narrowed by `--org` and `--only`, with trigger `sync`.
- SYNC-31. The metadata step is skipped when `--no-metadata` is given, when `[metadata] enabled`
  is `false`, with `--dry-run`, and after an interrupted sync. When skipped, the run record's
  `metadata` is null.

### 9.8 Interruption

- SYNC-40. On SIGINT or SIGTERM a sync starts no new operation, waits for the operations in
  flight, skips the metadata step, writes the run record with `"interrupted": true`, prints the
  summary line, removes the progress file, releases the lock and exits 1. A metadata run behaves
  the same way and records `"stopped": "interrupted"`.
- SYNC-41. Because the manifest is saved after every operation (MAN-5), a run that is killed
  outright loses at most the operations in flight. The next run repeats them.

### 9.9 Output of sync

- OUT-1. Sync prints one line when each operation ends:

  | Outcome | Line |
  | --- | --- |
  | cloned | `clone <key>` |
  | adopted | `adopt <key>` |
  | fetched | `fetch <key>` |
  | retired | `retire <key> (<reason>)` |
  | large | `skip-large <key> <size>` |
  | dirty | `dirty <key>: <last_error>; left untouched` |
  | diverged | `diverged <key>: <last_error>; left untouched` |
  | failed | `failed <action> <key>: <last_error>` with action `clone`, `fetch` or `retire` |
  | unreadable org | `failed org <alias>: <error note>` |
  | skipped repository (GH-8) | `failed org <alias>: repository skipped: ...` |

  Repositories that are up to date print nothing.
- OUT-2. Progress line of sync: `sync <done>/<total> (<percent>%), failed <F>, elapsed <time>, <action> <key>`,
  for example `sync 212/535 (39%), failed 1, elapsed 6:41, clone acme/api`. `total` is the number
  of selected operations, `done` those ended, `percent` is `done × 100 / total` rounded down, and
  the last part names the operation most recently started.
- OUT-3. Progress line of a metadata run or step:
  `metadata <done>/<total>, requests <spent>/<limit>, elapsed <time>, current: <key>`, for example
  `metadata 120/536, requests 480/1500, elapsed 0:40, current: acme/api`. `total` is the number of
  due snapshots, `limit` the run's request limit (BUD-2).
- OUT-4. When stdout is a terminal, the progress line stays on the last line and is rewritten in
  place (carriage return, the text, erase to end of line) on every start and end of an operation
  and at least once a second. Per-repository lines are printed above it. The summary line
  replaces it at the end.
- OUT-5. When stdout is not a terminal, a progress line is printed as an ordinary line after
  every 25 ended operations or every 15 seconds, whichever comes first, counted from the last
  progress line. No control characters are written.
- OUT-6. `--quiet` prints only the summary line on stdout. Warnings still go to stderr.
- OUT-7. `--verbose` of sync adds, for each git command of the retire and git phases, the line
  `$ <command>` (arguments shell-quoted), its stdout and stderr lines indented by four spaces,
  and `exit <code>`. For `gh` commands it adds only `$ <command>` and `exit <code>`. Credentials
  in URLs are redacted (SEC-6).
- OUT-8. Summary line of sync:
  `sync done in <seconds> s: <counts>; GitHub requests <N> (metadata <M>); metadata: <metadata counts>; run record <path>`.
  `<counts>` lists the non-zero counts as `<status> <n>` joined by `, ` in this order: `cloned`,
  `fetched`, `up_to_date`, `dirty`, `diverged`, `failed`, `skipped_large`, `retired`, `pending`;
  when all are zero it is `nothing to do`. `<metadata counts>` lists the non-zero metadata counts
  in the order `refreshed`, `skipped_fresh`, `skipped_budget`, `failed`. When the metadata step
  did not run, the parts ` (metadata <M>)` and `; metadata: ...` are left out. An interrupted run
  starts with `sync interrupted after` instead of `sync done in`. Example:
  `sync done in 131.0 s: fetched 12, up_to_date 523; GitHub requests 335 (metadata 309); metadata: refreshed 77, skipped_fresh 459; run record /Users/me/data/mirror/.github/runs/20261025T131500Z.json`

## 10. Manifest

- MAN-1. `<root>/.github/manifest.json` has this shape:

  ```json
  {
    "schema_version": 1,
    "updated_at": "2026-10-25T13:17:11Z",
    "repositories": {
      "acme/api": {
        "alias": "acme",
        "org": "acme",
        "name": "api",
        "ssh_url": "git@github.com:acme/api.git",
        "clone_url": "https://github.com/acme/api.git",
        "default_branch": "main",
        "github_pushed_at": "2026-10-24T22:03:51Z",
        "github_size_kb": 48211,
        "archived": false,
        "fork": false,
        "clone_mode": "blobless",
        "path": "acme/api",
        "cloned_at": "2026-10-01T13:15:02Z",
        "last_fetch": "2026-10-25T13:15:04Z",
        "last_status": "fetched",
        "last_error": "",
        "retired_at": null
      }
    }
  }
  ```

- MAN-2. Fields:

  | Field | Meaning |
  | --- | --- |
  | `alias`, `org`, `name` | Config alias, the GitHub login from the config, GitHub's spelling of the name |
  | `ssh_url`, `clone_url`, `default_branch` | From GitHub, refreshed every sync |
  | `github_pushed_at`, `github_size_kb`, `archived`, `fork` | From GitHub at the last sync; `github_pushed_at` may be null |
  | `clone_mode` | `blobless`, `shallow` or `full`, as cloned or detected; null before the first clone |
  | `path` | Relative to the root: `acme/api`, or `_retired/acme/api` once retired |
  | `cloned_at` | UTC time of the clone or adoption; null when never cloned |
  | `last_fetch` | UTC time the last successful clone or fetch started; null when never |
  | `last_status` | `cloned`, `fetched`, `up_to_date`, `dirty`, `diverged`, `failed`, `skipped_large`, `retired`, or `""` for a repository not attempted yet |
  | `last_error` | The reason for `dirty`, `diverged` or `failed`; otherwise `""` |
  | `retired_at` | UTC time of the move into `_retired/`; otherwise null |

- MAN-3. A missing manifest is an empty manifest. A manifest that is not valid JSON, has a
  `schema_version` other than 1, or lacks `repositories` is "unreadable": `plan`, `sync` and
  `metadata` stop with exit code 2 and `unreadable manifest: <path>: <reason>`. `status` reports
  the same message in `config_error` style (STAT-4) and exits 2.
- MAN-4. Keys are `<alias>/<name>` and are looked up case-insensitively. Two keys that differ
  only in letter case must never coexist.
- MAN-5. The manifest is saved (GEN-9) after every ended operation of the retire and git phases,
  so the file is always complete.
- MAN-6. In step 6 of SYNC-1 every entry of a repository in scope gets `ssh_url`, `clone_url`,
  `github_pushed_at`, `github_size_kb`, `archived` and `fork` from GitHub. `default_branch` is
  updated at that point for every entry except those whose action is `fetch`, where it is updated
  when the fetch succeeds (so a fetch that failed or was not selected is still seen as needed).
  An entry that becomes `skipped_large` gets `cloned_at` null: it has no clone.
- MAN-7. A new repository gets an entry with `last_status` `""` before its clone starts. After a
  failed clone the entry has `last_status` `failed` and `cloned_at` null, so the next plan gives
  it `clone` again.
- MAN-8. An entry whose key is not `<alias>/<name>` with an alias valid by CFG-8 and a name valid by
  GH-8 is skipped when the manifest is loaded, and is gone after the next save. `plan`, `sync`,
  `metadata` and `mirror github status` print
  `warning: manifest entry skipped: not an <alias>/<name> key: "<key>"`; the daemon and
  `mirror status` skip it silently.

## 11. Run records

- RUN-1. Every sync that is not a dry run writes `<root>/.github/runs/<UTC stamp>.json`, where the
  stamp is the run's start time:

  ```json
  {
    "schema_version": 1,
    "id": "20261025T131500Z",
    "kind": "sync",
    "started": "2026-10-25T13:15:00Z",
    "finished": "2026-10-25T13:17:11Z",
    "duration_seconds": 131.0,
    "exit_status": 1,
    "interrupted": false,
    "counts": {"cloned": 0, "fetched": 12, "up_to_date": 523, "dirty": 0, "diverged": 0,
               "failed": 1, "skipped_large": 2, "retired": 0, "pending": 0},
    "github_requests": 335,
    "failures": [
      {"name": "acme/web", "message": "fetch: fatal: unable to access remote"},
      {"name": "beets", "message": "Server Error (HTTP 502)"},
      {"name": "acme/api", "message": "metadata: not found (404)"}
    ],
    "retirement_skipped": {"acme": 30},
    "metadata": {"refreshed": 77, "skipped_fresh": 459, "skipped_budget": 0, "failed": 1,
                 "github_requests": 309},
    "options": {"org": null, "only": null, "limit": null, "force_retire": false,
                "no_metadata": false, "quiet": false, "verbose": false,
                "config_path": "/Users/me/.config/databeets/mirror-github.toml",
                "clone": "blobless", "transport": "ssh", "workers": 8}
  }
  ```

- RUN-2. `counts` always has the nine keys shown. Each repository in scope of a readable org is
  counted once, by the outcome of this run; `retired` counts retirements performed; `pending`
  counts clones and fetches not selected (SYNC-3) or, in an interrupted run, not started. A run
  interrupted while it reads the scope has no plan; all its counts are 0.
- RUN-3. `github_requests` counts every request of the run, the metadata step's included.
- RUN-4. `failures` lists, in this order: repositories that ended `failed` (message
  `<action>: <last_error>`), unreadable orgs and repositories skipped for an invalid name (GH-8)
  under the org's alias, and repositories whose metadata
  failed (message starting `metadata: `). When a rate limit stopped the metadata step, one more
  entry `{"name": "metadata", "message": "rate limit: <message>"}` is added.
- RUN-5. `exit_status` is the exit code of the run (0 or 1).
- RUN-6. Every metadata run, started by the command or by the sync step, writes
  `<root>/.github/runs/metadata-<UTC stamp>.json`, the stamp being the metadata run's start:

  ```json
  {
    "schema_version": 1,
    "id": "metadata-20261025T131640Z",
    "kind": "metadata",
    "trigger": "sync",
    "started": "2026-10-25T13:16:40Z",
    "finished": "2026-10-25T13:17:10Z",
    "duration_seconds": 30.2,
    "exit_status": 1,
    "counts": {"refreshed": 77, "skipped_fresh": 459, "skipped_budget": 0, "failed": 1,
               "not_cloned": 2},
    "github_requests": 309,
    "request_limit": 1500,
    "rate_limit_remaining": 4712,
    "failures": [{"name": "acme/api", "message": "not found (404)"}],
    "changes": [{"name": "acme/web", "items": ["topic added: payments", "protection removed"]}],
    "changes_omitted": 0,
    "stopped": null,
    "options": {"org": null, "only": null, "limit": null, "tier": "core", "max_age_days": 7,
                "budget": 1500, "workers": 4, "force": false, "diff": false}
  }
  ```

- RUN-7. Metadata `counts`: `refreshed`: snapshots written; `skipped_fresh`: selected but not
  due; `skipped_budget`: due but left for a later run by the budget, the rate limit, `--limit` or
  an interruption; `failed`: the repository object could not be read, no snapshot written;
  `not_cloned`: of the refreshed, those without a clone to read.
- RUN-8. `trigger` is `command` or `sync`. `request_limit` is the limit of BUD-2.
  `rate_limit_remaining` is the value read at the start. Both are null when nothing was due or
  the value could not be read.
  `changes` holds at most 200 repositories; `changes_omitted` counts the rest.
- RUN-9. `stopped` is null when every due snapshot was handled, otherwise one of `"budget"`,
  `"limit"`, `"interrupted"`, `"rate limit: <message>"`,
  `"rate limit could not be read: <error note>"`. A run with due snapshots that receives SIGINT
  or SIGTERM records `"interrupted"` also when the snapshots in flight were the last ones.
- RUN-10. Run records are never removed by the tool.

## 12. Lock

- LOCK-1. `sync` (not a dry run) and `metadata` hold `<root>/.github/sync.lock` from before they
  read the manifest until they end. The metadata step of a sync runs under the sync's lock.
- LOCK-2. The lock is an exclusive, non-blocking advisory lock (`flock`) on that file, so it is
  released by the system when the process dies. While held, the file contains
  `{"kind": "sync" | "metadata", "pid": <pid>, "started": "<UTC time>"}`. The file is left in
  place, emptied, after release.
- LOCK-3. When the lock is held by another process the command stops at once with exit code 2 and
  `another mirror github sync is running (pid <pid>)` or
  `another mirror github metadata run is running (pid <pid>)`, according to the `kind` in the
  file; when the file content cannot be read, `another mirror github run is running`.
- LOCK-4. `plan`, `status`, `config`, the dry run and the HTTP API never take the lock.

## 13. Live progress

- PROG-1. While a sync or a metadata command is in progress it keeps
  `<root>/.github/progress.json` up to date:

  ```json
  {
    "schema_version": 1,
    "kind": "sync",
    "pid": 4711,
    "started": "2026-10-25T13:15:00Z",
    "updated": "2026-10-25T13:21:41Z",
    "phase": "git",
    "done": 212,
    "total": 535,
    "failed": 1,
    "current": "acme/api",
    "github_requests": 26
  }
  ```

- PROG-2. `kind` is `sync` or `metadata`. `phase` is `scope`, `retire`, `git` or `metadata`. A
  sync goes through all four in that order (`metadata` only when the metadata step runs). It is in
  phase `scope`, with `done` 0 and `total` 0, from taking the lock until the operations are
  selected (steps 3 to 7 of SYNC-1). A metadata command only has phase `metadata`.
- PROG-3. `done`, `total` and `failed` describe the current phase and start again at 0 when the
  phase changes. In the `retire` and `git` phases `total` is the number of selected operations of
  that phase. In the `metadata` phase `total` is the number of due snapshots, and `failed` the
  number of metadata failures. `current` is the key most recently started, or null.
  `github_requests` is the run's request counter so far.
- PROG-4. The file is written (GEN-9) when the run takes the lock and on every phase change.
  Between those it is written at most once a second, and only when something changed.
- PROG-5. The file is removed when the run ends, also after an error or an interruption.
- PROG-6. A reader treats the file as "no run in progress" when it is missing, is not valid JSON,
  or names a `pid` that is not a running process. A run that takes the lock overwrites any such
  stale file.
- PROG-7. A dry run writes no progress file.

## 14. Metadata

### 14.1 Selection and due snapshots

- META-1. The candidates of a metadata run are the manifest entries whose `last_status` is not
  `retired` and whose alias is in the config, narrowed by `--org` and `--only`. The scope is not
  resolved from GitHub; a metadata run spends requests only on the rate limit, the snapshots and
  the org property schema (SNAP-14).
- META-2. A candidate's snapshot is one of: `missing` (no snapshot file, or one that cannot be
  parsed); `stale` (its `snapshot.taken` is more than `max_age_days` days before now, or its tier
  is `core` while the run's tier is `full`); `fresh` otherwise. A `full` snapshot is fresh for a
  `core` run when its age allows.
- META-3. A snapshot is "due" when missing or stale. With `--force` every candidate is due.
- META-4. Due snapshots are ordered: missing ones first, by key; then by `snapshot.taken`,
  oldest first, ties by key. They are started in that order.
- META-5. `mirror github metadata` runs whether or not `[metadata] enabled` is set. `--tier`,
  `--max-age` and `--budget` replace the config's values for that run. `--limit N` refreshes at
  most N snapshots; the remaining due ones count as `skipped_budget` and `stopped` is `"limit"`.
- META-6. Order of a metadata command: load the config; check `gh` (GH-1); create the root and
  state folder if missing; take the lock with kind `metadata`; start the progress file; load the
  manifest; run the refresh; write the metadata run record; print the summary; remove the
  progress file; release the lock.
- META-7. Snapshots are read by `[metadata] workers` threads. Each snapshot is written (GEN-9) as
  soon as it is complete, followed by `index.json`.
- META-8. Output: one line per refreshed snapshot,
  `metadata <key>: <N> requests` followed, when `snapshot.errors` is not empty, by `; ` and the
  entries as `<section> <note>` joined by `, `. Example:
  `metadata acme/web: 4 requests; protection not protected (404)`. A failed repository prints
  `failed metadata <key>: <error note>`.
- META-9. `--diff` prints one `changed` line (CHG-1) per repository whose snapshot changed, also
  with `--quiet`.
- META-10. `--verbose` of a metadata run prints, for each `gh` and `git` command, `$ <command>`
  and `exit <code>`, and never any command output.
- META-11. Summary line of the metadata command:
  `metadata done in <seconds> s: <counts>; GitHub requests <N> of <limit>; run record <path>`,
  with the non-zero counts in the order `refreshed`, `skipped_fresh`, `skipped_budget`, `failed`,
  `not_cloned` (or `nothing to do`), and `; stopped: <stopped>` inserted before `; run record`
  when `stopped` is not null. When nothing was due, `of <limit>` is left out.
- META-12. A refresh writes only the sections of its tier. Refreshing a `full` snapshot in a
  `core` run drops the full-only sections and records tier `core`.

### 14.2 Snapshot content

- SNAP-1. `<root>/.github/metadata/<alias>/<name>.json` has these top-level keys:
  `schema_version` (1), `snapshot`, `repository`, `protection`, `rules`, `teams`, `summary`, in
  full tier also `actions`, `environments`, `collaborators`, `webhooks`, `codeowners_errors` and,
  when the org defines custom properties, `custom_properties`; and `clone` when the repository
  has a clone.
- SNAP-2. Sections, their tier, and the request that fills them (`R` stands for
  `repos/{org}/{name}`, `B` for the default branch, percent-encoded as one path segment):

  | Key | Tier | Request | Holds |
  | --- | --- | --- | --- |
  | `snapshot` | both | none | `taken` (UTC time the refresh of this repository started), `tier`, `requests` (requests this snapshot cost), `errors` (object: section name to note) |
  | `repository` | core | `R` | SNAP-3 |
  | `protection` | core | `R/branches/B/protection` | SNAP-5 |
  | `rules` | core | `R/rules/branches/B` (paged) | SNAP-6 |
  | `teams` | core | `R/teams` (paged) | SNAP-7 |
  | `actions` | full | `R/actions/permissions` and `R/actions/variables` (paged) | SNAP-9 |
  | `environments` | full | `R/environments` (paged) | Environment names, sorted |
  | `collaborators` | full | `R/collaborators?affiliation=direct` (paged) | `[{"login", "role_name"}]` sorted by login |
  | `webhooks` | full | `R/hooks` (paged) | SNAP-10 |
  | `custom_properties` | full | `R/properties/values` | SNAP-14 |
  | `codeowners_errors` | full | `R/codeowners/errors` | SNAP-11 |
  | `clone` | both | the local clone | SNAP-12 |
  | `summary` | both | derived | SUM-1 |

  A repository with one page per list costs 4 requests in core tier and 11 in full tier.
- SNAP-3. `repository` holds exactly these fields of the repository object: `full_name`,
  `description`, `visibility`, `private`, `archived`, `disabled`, `fork`, `is_template`,
  `default_branch`, `topics`, `language`, `created_at`, `updated_at`, `pushed_at`, `size`,
  `forks_count`, `stargazers_count`, `open_issues_count`, `has_issues`, `has_wiki`, `has_pages`,
  `has_discussions`, `has_projects`, `allow_merge_commit`, `allow_squash_merge`,
  `allow_rebase_merge`, `allow_auto_merge`, `delete_branch_on_merge`, `allow_update_branch`,
  `squash_merge_commit_title`, `squash_merge_commit_message`, `merge_commit_title`,
  `merge_commit_message`, `web_commit_signoff_required`, `security_and_analysis`; plus `license`
  (the licence's `spdx_id`, or null), `parent` and `template_repository` (each the other
  repository's `full_name` as a string, or null). A field GitHub does not return is stored as
  null. `topics` is stored sorted. Nothing else of the object is kept; in particular
  `temp_clone_token` and API links are not.
- SNAP-4. The default branch used for `protection` and `rules` is `repository.default_branch` of
  the same refresh; the manifest's `default_branch` is used when that is missing. When neither
  exists, both sections are skipped with the note `no default branch`: no request is made, they
  keep their previous value (ERR-1) and both states of SUM-2 are `unknown`.
- SNAP-5. `protection`: the classic branch protection object with every key named `url` or
  ending in `_url` removed at every depth. See ERR-3 for the 404 answers.
- SNAP-6. `rules`: the list of ruleset rules that apply to the default branch, each with its
  `_links` key removed. Often `[]`.
- SNAP-7. `teams`: `[{"slug", "name", "permission"}]` sorted by slug. `permission` is the team's
  `role_name` when GitHub gives one, otherwise its `permission`.
- SNAP-8. The level of a team, used by the summary, comes from the `permissions` flags of the
  team object: `admin` when `permissions.admin` is true; else `maintain` when
  `permissions.maintain` is true; else `push` when `permissions.push` is true; else none. A custom
  role therefore counts at the level its flags give it.
- SNAP-9. `actions` is `{"permissions": <object>, "variables": [<names>]}`. `permissions` is the
  answer of `R/actions/permissions` with `url` and `*_url` keys removed. `variables` holds the
  variable names, sorted; they are read with
  `gh api R/actions/variables?per_page=30&page=N --jq '[.variables[].name]'`, so that variable
  values never reach the tool (SEC-2). The two requests fail independently; their notes are
  recorded under `actions.permissions` and `actions.variables`.
- SNAP-10. `webhooks`: `[{"id", "name", "active", "events", "url"}]` sorted by id, `events`
  sorted, `url` being the hook's `config.url` after redaction (SEC-3).
- SNAP-11. `codeowners_errors`: `{"count": N, "errors": [{"path", "line", "kind", "message"}]}`
  from the `errors` list of the answer. A 404 means the repository has no CODEOWNERS file (ERR-3).
- SNAP-12. `clone` is built from the local clone without GitHub requests:
  1. `git -C <path> ls-tree -r --name-only HEAD` lists the files.
  2. `codeowners`: the first of `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS` that is
     listed, read with `git -C <path> show HEAD:<file>`; the value is
     `{"path", "lines", "owners"}`, or null when none is listed. `lines` is the number of rule
     lines (lines that, after trimming, are neither empty nor start with `#`). `owners` is the
     sorted list of distinct owner tokens: in each rule line, drop everything from the first
     ` #` on, split on whitespace, skip the first token (the pattern), and keep tokens that start
     with `@` or contain `@`.
  3. `workflows`: sorted names of files directly inside `.github/workflows/` ending in `.yml` or
     `.yaml`.
  4. `catalog_files`: an object with `true` or `false` for each of `catalog-info.yaml`,
     `catalog-info.yml`, `.github/dependabot.yml`, `renovate.json`, `CODE_OF_CONDUCT.md`,
     `SECURITY.md`, `README.md`; a path matches when it equals the name case-insensitively.
  In a blobless clone `git show` may fetch the one missing blob from the remote; that is allowed.
- SNAP-13. A repository without a clone (PLAN-1) gets a snapshot without the `clone` key and the
  note `"clone": "not cloned"`; it counts under `not_cloned`. When step 1 of SNAP-12 fails (for
  example an empty repository), the `clone` section keeps its previous value (ERR-1) with the
  note `"clone": "unreadable: <last stderr line>"`. The same applies when the `git show` of step 2
  fails.
- SNAP-14. Custom properties. In a full-tier run, `orgs/{org}/properties/schema` is read once per
  org, at the first repository of that org. When the answer is an empty list or the read fails,
  the org "defines no custom properties": `R/properties/values` is not read for its repositories
  and their snapshots have no `custom_properties` key. Otherwise `custom_properties` is the
  answer of `R/properties/values` as GitHub lists it. The schema request counts against the
  budget but belongs to no snapshot's `requests`.

  Example snapshot (core tier):

  ```json
  {
    "schema_version": 1,
    "snapshot": {"taken": "2026-10-25T13:16:41Z", "tier": "core", "requests": 4,
                 "errors": {"protection": "not protected (404)"}},
    "repository": {"full_name": "acme/web", "default_branch": "main", "archived": false,
                   "topics": ["frontend", "payments"], "visibility": "private", "license": null,
                   "parent": null, "template_repository": null},
    "protection": null,
    "rules": [],
    "teams": [{"slug": "web", "name": "Web", "permission": "admin"},
              {"slug": "qa", "name": "QA", "permission": "triage"}],
    "clone": {"codeowners": {"path": ".github/CODEOWNERS", "lines": 3, "owners": ["@acme/web"]},
              "workflows": ["ci.yml"],
              "catalog_files": {"catalog-info.yaml": false, "catalog-info.yml": false,
                                ".github/dependabot.yml": true, "renovate.json": false,
                                "CODE_OF_CONDUCT.md": false, "SECURITY.md": false,
                                "README.md": true}},
    "summary": {"protected": false, "required_reviews": 0, "enforce_admins": false,
                "admin_teams": ["web"], "maintain_teams": [], "push_teams": [],
                "has_codeowners": true, "workflow_count": 1,
                "topics": ["frontend", "payments"], "archived": false}
  }
  ```

  (The `repository` object is shortened here; a real one holds every field of SNAP-3.)

### 14.3 Summary

- SUM-1. `summary` fields:

  | Field | Value |
  | --- | --- |
  | `protected` | SUM-2 |
  | `required_reviews` | SUM-3 |
  | `enforce_admins` | `protection.enforce_admins.enabled`; `false` when the branch is known to be unprotected; null when the protection state is unknown |
  | `admin_teams`, `maintain_teams`, `push_teams` | Sorted team slugs at each level (SNAP-8); all three null when `teams` could not be read in this refresh |
  | `has_codeowners` | Whether `clone.codeowners` is not null; null when the snapshot has no `clone` section |
  | `workflow_count` | Length of `clone.workflows`; null when the snapshot has no `clone` section |
  | `topics`, `archived` | Copies from `repository` |

- SUM-2. The protection state of a refresh is `yes` when the protection read succeeded, `no` when
  GitHub answered one of the two facts of ERR-3, and `unknown` otherwise. The rules state is
  `yes` when the rules read succeeded with at least one rule, `no` when it succeeded with none,
  and `unknown` when it failed. `protected` is `true` when either state is `yes`; `false` when
  both are `no`; null otherwise.
- SUM-3. `required_reviews` is null when either state is `unknown`. Otherwise it is the higher of
  `protection.required_pull_request_reviews.required_approving_review_count` (0 when absent) and
  the highest `parameters.required_approving_review_count` among rules of type `pull_request`
  (0 when there is none).

### 14.4 Errors and facts

- ERR-1. When the read of a section fails, the section keeps its value from the previous snapshot
  (null when there is none) and `snapshot.errors[<section>]` records the error note (GH-7), for
  example `"webhooks": "not permitted (403)"` or `"teams": "Server Error (HTTP 502)"`. An answer
  that does not have the expected shape is a failed read with the note `unexpected answer`.
- ERR-2. A failed section does not make the repository `failed` and does not affect the exit
  code.
- ERR-3. These answers are facts, not failures. They set the section to null and are still noted
  in `snapshot.errors`:

  | Section | Answer | Note |
  | --- | --- | --- |
  | `protection` | 404 with message `Branch not protected` | `not protected (404)` |
  | `protection` | 404 with message `Branch not found` | `branch not found (404)` |
  | `codeowners_errors` | any 404 | `no CODEOWNERS file (404)` |

- ERR-4. A 404 on the protection with any other message (GitHub gives `Not Found` when the token
  may not see the protection) is a failure with the note `not found (404)`: the section keeps its
  previous value and the protection state is `unknown`.
- ERR-5. When the repository object itself cannot be read, the repository counts as `failed`, no
  other request is made for it, its snapshot file is left as it was, and the failure is listed in
  `failures` with the error note.
- ERR-6. A rate-limit answer on any request is handled by BUD-7, not by ERR-1 or ERR-5.

### 14.5 Changes

- CHG-1. Each refreshed snapshot is compared with the snapshot it replaces. A first snapshot is
  not compared. A repository with at least one change item gives the line
  `changed <key>: <item>; <item>; ...`, for example
  `changed acme/api: topic added: payments; protection removed; required reviews: 1 -> 0; team added: qa (triage); team permission: web push -> admin; CODEOWNERS removed`.
- CHG-2. Change items, in this output order:

  | Item | Compares |
  | --- | --- |
  | `topic added: <t>`, `topic removed: <t>` | `repository.topics`; one item per topic, sorted |
  | `protection added`, `protection removed` | `summary.protected` going false to true, or true to false |
  | `required reviews: <A> -> <B>` | `summary.required_reviews` |
  | `team added: <slug> (<permission>)`, `team removed: <slug>`, `team permission: <slug> <A> -> <B>` | `teams`, by slug, sorted by slug |
  | `archived: <a> -> <b>` | `repository.archived`, printed as `true` or `false` |
  | `default branch: <A> -> <B>` | `repository.default_branch` |
  | `CODEOWNERS added`, `CODEOWNERS removed` | `summary.has_codeowners` |

- CHG-3. A value that is null on either side is not compared. `teams` is compared only when it
  was read without error in both snapshots (no `teams` entry in either `snapshot.errors`).
- CHG-4. Every metadata run record keeps the change list (RUN-6), whether or not `--diff` is given.

### 14.6 Index

- IDX-1. `<root>/.github/metadata/index.json`:

  ```json
  {
    "schema_version": 1,
    "updated_at": "2026-10-25T13:17:10Z",
    "repositories": {
      "acme/web": {"taken": "2026-10-25T13:16:41Z", "tier": "core", "requests": 4,
                   "error_count": 1, "protected": false, "has_codeowners": true,
                   "admin_teams": ["web"]}
    }
  }
  ```

- IDX-2. `error_count` is the number of entries in `snapshot.errors`. `protected`,
  `has_codeowners` and `admin_teams` are copies from `summary`.
- IDX-3. The index is rewritten after every snapshot. It holds one entry per snapshot file whose
  key is in the manifest and not `retired`; entries of other keys are dropped at each rewrite.
  A metadata run also rewrites it at its start when it does not match the manifest and the
  snapshot files, so a retired repository leaves the index even when nothing is due.

### 14.7 Budget and rate limit

- BUD-1. When no snapshot is due, the run makes no GitHub request, writes its run record and
  exits 0.
- BUD-2. Otherwise the run first reads `gh api rate_limit` once and takes
  `resources.core.remaining`. The run's request limit is the smaller of the budget and
  `remaining − 600`. The floor of 600 leaves room for other tools using the same token.
- BUD-3. When the rate-limit read fails, the run stops: nothing is refreshed, every due snapshot
  counts as `skipped_budget`, `stopped` is `rate limit could not be read: <error note>`, and the
  exit code is 1. When the failure is itself a rate-limit answer (GH-4), BUD-7 applies instead.
- BUD-4. Every `gh api` invocation of the run counts one request against the limit: the
  `rate_limit` read itself, each page of each list, and each org schema read (SNAP-14).
- BUD-5. The estimate for one repository is 4 requests in core tier and 11 in full tier. A
  repository is started only when `committed + estimate <= request limit`, where `committed` is
  the requests already spent by ended work (including the `rate_limit` read and schema reads)
  plus, for each repository in flight, the larger of its estimate and the requests it has made
  so far. Example: budget 1500, core tier, nothing else running: 1 + 374 × 4 = 1497 fits and a
  375th repository (1501) does not. The schema read of SNAP-14 is not part of the estimate; it
  counts as spent as soon as the first repository of its org is started.
- BUD-6. When a due repository does not fit, no further repository is started. The rest count as
  `skipped_budget` and `stopped` is `"budget"`. This is normal and gives exit code 0. Being the
  oldest, they come first in the next run. A repository that needs more requests than its
  estimate (several pages) may take the run slightly over the limit; that is accepted.
- BUD-7. A rate-limit answer (GH-4) on any request stops the run at once: no further repository
  is started; repositories in flight make no further request and write no snapshot; they and the
  rest count as `skipped_budget`; `stopped` is `rate limit: <message>`; `failures` gets the entry
  `{"name": "rate limit", "message": "<message>"}`; the exit code is 1.
- BUD-8. When the request limit of BUD-2 does not allow even one repository, the run ends with
  `stopped` `"budget"` and exit code 0.
- BUD-9. The plan's metadata line (PLAN-7) is computed without GitHub reads. The candidates are
  the repositories in scope of the plan (to mirror and large). `due`, `missing`, `stale` and
  `fresh` follow META-2 with the config's tier and `max_age_days`. A run would refresh
  `n = min(due, floor((budget − 1) / estimate))` snapshots with about `1 + n × estimate` requests
  (0 requests when `n` is 0), and `due − n` in later runs. Format:
  `Metadata (<tier> tier, max age <days> days, budget <budget> requests): <due> of <candidates> snapshots due (<missing> missing, <stale> stale, <fresh> fresh); a run would refresh <n> with about <requests> GitHub requests, and <later> in later runs`.
  The part `, and <later> in later runs` is left out when `later` is 0.

### 14.8 Secrets

- SEC-1. Nothing secret is stored, printed or served by the API.
- SEC-2. Repository variables are read by name only: the `--jq` projection of SNAP-9 drops their
  values inside `gh`, before the tool sees them. Secrets of repositories and environments are
  never read.
- SEC-3. Webhook URL redaction: parse the URL; remove the query string, the fragment and any
  `user:password@` part; keep scheme, host and port; replace every path segment that has 16 or
  more characters, or has 6 or more characters and contains a digit, with `<redacted>`. Example:
  `https://hooks.example.com/services/T024BE7LD/B08N3JU1X/Xy7aQpL0mN3bV5cX9zK2jH4g?x=1` becomes
  `https://hooks.example.com/services/<redacted>/<redacted>/<redacted>`. A missing or unparsable
  URL is stored as `""`.
- SEC-4. The output of `gh api` commands is never printed, in any mode. `--verbose` shows only
  commands and exit codes for `gh` (OUT-7, META-10), and no command output at all during
  metadata runs.
- SEC-5. The tool stores no token and reads none. Authentication is entirely `gh`'s and `git`'s.
- SEC-6. A remote URL can hold credentials (`https://user:token@host/...`). In every command and
  every line of command output that `--verbose` prints, and in every error message taken from
  `git`, the part between `://` and `@` of each URL is replaced with `<redacted>`.

## 15. Status

- STAT-1. Status is computed from the config, the manifest, the newest run records,
  `index.json`, `progress.json` and `du`. It makes no GitHub request and needs neither `gh` nor
  `git`.
- STAT-2. One function produces the "source status object". `mirror github status --json` prints
  it; `GET /api/v1/sources/github/status` returns it; `mirror status --json` and
  `GET /api/v1/status` wrap one such object per source (API-10).
- STAT-3. The source status object:

  ```json
  {
    "source": "github",
    "title": "GitHub repositories",
    "configured": true,
    "config_path": "/Users/me/.config/databeets/mirror-github.toml",
    "config_error": null,
    "root": "/Users/me/data/mirror",
    "root_exists": true,
    "schedule": ["06:15", "18:15"],
    "next_run": "2026-10-26T01:15:00Z",
    "disk": {
      "bytes": 23622320128,
      "measured_at": "2026-10-25T13:20:00Z",
      "orgs": {"acme": 22011707392, "beets": 1395864371},
      "retired_bytes": 209715200,
      "state_bytes": 5033165
    },
    "repositories": {"in_scope": 550, "cloned": 548, "pending": 0, "fresh": 534, "stale": 14,
                     "dirty": 1, "diverged": 0, "failed": 1, "skipped_large": 2, "retired": 3},
    "orgs": {
      "acme": {"github": "acme", "in_scope": 536, "cloned": 534, "pending": 0, "fresh": 520,
               "stale": 14, "dirty": 1, "diverged": 0, "failed": 1, "skipped_large": 2,
               "retired": 3, "disk_bytes": 22011707392},
      "beets": {"github": "databeets", "in_scope": 14, "cloned": 14, "pending": 0, "fresh": 14,
                "stale": 0, "dirty": 0, "diverged": 0, "failed": 0, "skipped_large": 0,
                "retired": 0, "disk_bytes": 1395864371}
    },
    "oldest_fetch": {"name": "acme/api", "last_fetch": "2026-10-01T13:15:02Z"},
    "last_run": {
      "id": "20261025T131500Z",
      "started": "2026-10-25T13:15:00Z",
      "finished": "2026-10-25T13:17:11Z",
      "duration_seconds": 131.0,
      "exit_status": 1,
      "interrupted": false,
      "counts": {"cloned": 0, "fetched": 12, "up_to_date": 523, "dirty": 0, "diverged": 0,
                 "failed": 1, "skipped_large": 2, "retired": 0, "pending": 0},
      "github_requests": 335,
      "failures": [{"name": "acme/web", "message": "fetch: fatal: unable to access remote"}],
      "retirement_skipped": {}
    },
    "last_metadata_run": {
      "id": "metadata-20261025T131640Z",
      "trigger": "sync",
      "started": "2026-10-25T13:16:40Z",
      "finished": "2026-10-25T13:17:10Z",
      "duration_seconds": 30.2,
      "exit_status": 0,
      "counts": {"refreshed": 77, "skipped_fresh": 459, "skipped_budget": 0, "failed": 0,
                 "not_cloned": 2},
      "github_requests": 309,
      "request_limit": 1500,
      "stopped": null,
      "failures": []
    },
    "metadata": {"snapshots": 536, "missing": 14,
                 "oldest": {"name": "acme/web", "taken": "2026-10-18T13:16:10Z"},
                 "unprotected": 41, "without_codeowners": 120},
    "run": {"in_progress": true, "kind": "sync", "pid": 4711,
            "started": "2026-10-25T13:15:00Z", "phase": "git", "done": 212, "total": 535,
            "failed": 1, "current": "acme/api", "github_requests": 26, "elapsed_seconds": 401.0}
  }
  ```

- STAT-4. Field rules:
  1. `configured` is `false` when no config file is found (CFG-2). Then `config_path` is null,
     and every field after `config_error` is null except `run`, which is
     `{"in_progress": false}`.
  2. When the config file is found but invalid, or the manifest is unreadable, `configured` is
     `true`, `config_error` holds the message, and the fields after it are as in rule 1.
  3. `root_exists` is whether the root folder exists. When it does not, the counts are all 0,
     `disk` is null and the last-run fields are null.
  4. `next_run` is the first slot of `schedule` after now, converted from local time to UTC;
     null when the schedule is empty. It says when a scheduled run is due; a run only happens
     when the daemon or a LaunchAgent is installed.
  5. `disk` is null when usage has not been measured (STAT-7). `disk.bytes` is the sum of the
     other disk figures. Per-org `disk_bytes` repeats `disk.orgs` and is null when `disk` is null.
  6. `last_run` is taken from the newest sync run record, `last_metadata_run` from the newest
     metadata run record (by `started`); null when there is none. Only the fields shown are
     copied.
  7. `run` is `{"in_progress": false}` unless a live progress file exists (PROG-6); then it holds
     the fields shown, with `elapsed_seconds` being now minus `started`.
  8. `oldest_fetch` is the cloned, non-retired entry with the earliest `last_fetch`; null when
     there is none.
- STAT-5. Repository counts, per org and in total, from the manifest:

  | Count | Entries counted |
  | --- | --- |
  | `in_scope` | `last_status` is not `retired` |
  | `cloned` | Not retired and `cloned_at` set |
  | `pending` | Not retired, `cloned_at` null, and `last_status` is not `skipped_large` |
  | `fresh` | Cloned and `last_fetch >= github_pushed_at` (also when `github_pushed_at` is null) |
  | `stale` | Cloned and not fresh |
  | `dirty`, `diverged`, `failed`, `skipped_large`, `retired` | `last_status` has that value |

  `orgs` lists every alias of the config plus every alias that still has manifest entries; for
  an alias not in the config `github` is null.
- STAT-6. The `metadata` block comes from `index.json`: `snapshots` is the number of index
  entries; `missing` the number of non-retired manifest entries without an index entry; `oldest`
  the entry with the earliest `taken`; `unprotected` the entries with `protected` equal to
  `false`; `without_codeowners` the entries with `has_codeowners` equal to `false`.
- STAT-7. Disk usage is measured with one command,
  `du -sk <root>/<alias>... <root>/_retired <root>/.github`, naming only the paths that exist.
  Each output line is `<kibibytes><tab><path>`; bytes are kibibytes × 1024. Lines that can be
  parsed are used even when `du` exits non-zero. `du` is ended after 600 seconds. The `status`
  commands measure every time they run. The daemon caches measurements (API-20).
- STAT-8. `mirror github status --org ALIAS` keeps only that org in `orgs`, computes
  `repositories`, `oldest_fetch`, `metadata` and `disk` from that org alone, and leaves the run
  fields as they are. Only `<root>/<alias>` is measured; `retired_bytes` and `state_bytes` are 0.
- STAT-9. Text output of `mirror github status` (column widths are not normative; scripts must
  use `--json`):

  ```text
  github mirror at /Users/me/data/mirror (22.0 GiB)
  org    in_scope cloned pending fresh stale dirty diverged failed skipped_large retired     disk
  acme        536    534       0   520    14     1        0      1             2       3 20.5 GiB
  beets        14     14       0    14     0     0        0      0             0       0  1.3 GiB
  total       550    548       0   534    14     1        0      1             2       3 22.0 GiB
  last run: 2026-10-25T13:15:00Z, 131.0 s, exit 1: fetched 12, up_to_date 523, failed 1, skipped_large 2
    failed acme/web: fetch: fatal: unable to access remote
    retirement skipped: acme 30
  oldest fetch: acme/api 2026-10-01T13:15:02Z
  metadata: 536 snapshots, 14 missing, oldest acme/web 2026-10-18T13:16:10Z, 41 unprotected default branches, 120 without CODEOWNERS
  last metadata run: 2026-10-25T13:16:40Z (sync), 30.2 s, 309 of 1500 requests: refreshed 77, skipped_fresh 459
  schedule: 06:15, 18:15 (next 2026-10-26T01:15:00Z)
  run in progress: sync, phase git, 212/535, failed 1, current acme/api, elapsed 6:41
  ```

  Lines without data are left out (`last run`, failures, `retirement skipped`, `oldest fetch`,
  `last metadata run`, `run in progress`). A stopped metadata run appends `; stopped: <stopped>`
  to its line, and its failures follow as `  failed metadata <name>: <message>`.
- STAT-10. `mirror github status` exits 2 when no config is found or `config_error` is set (the
  JSON object is still printed with `--json`), otherwise 0.
- STAT-11. `mirror status` prints, for each source in name order, the text of STAT-9, or
  `<source>: not configured`, or `<source>: config error: <message>`. With `--json` it prints
  the object of API-10. It always exits 0 unless its own arguments are wrong.

## 16. Daemon

- DMN-1. `mirror serve` runs in the foreground until it receives SIGINT or SIGTERM. It does two
  things: it starts scheduled syncs (DMN-4) and it serves the HTTP API (API). `--no-schedule`
  turns the first off.
- DMN-2. For each registered source the daemon uses the config path given with
  `--config SOURCE=PATH`, or else the source's search order (CFG-2). A source without a config
  file is "not configured": it is shown as such in the API and never scheduled.
- DMN-3. The daemon reads each source's config again every time it needs it (each scheduler
  tick and each status request), so a changed schedule or root takes effect without a restart.
  A config error is shown in the status (`config_error`) and that source is not scheduled while
  it lasts.
- DMN-4. Scheduling. A slot is an `HH:MM` of the source's schedule on a given local date,
  interpreted in the machine's local time zone. The scheduler wakes at least every 30 seconds
  ("tick"). At each tick, for each configured source, it looks for slots later than the previous
  tick's time and not later than now. When there is at least one, it starts one sync for that
  source, however many slots fell in the interval. The log lines name the latest of them.
  A wall clock that is set back does not fire a slot a second time.
- DMN-5. Consequences of DMN-4 that must hold:
  1. A schedule with several times gives several runs a day.
  2. When the machine sleeps through one or more slots, exactly one run starts at the first tick
     after waking.
  3. Slots that passed before the daemon started are not run, except for the one catch-up run of
     DMN-13.
  4. A schedule change is picked up at the next tick.
- DMN-6. A scheduled sync is the child process
  `<mirror executable> <source> sync --config <absolute config path>`, where the executable is
  the absolute path of the running `mirror` command. The daemon never runs a sync inside its own
  process. When that path cannot be determined, `mirror serve` without `--no-schedule` exits 2.
- DMN-7. No overlap. While the daemon's own child for a source is running, a due slot of that
  source is skipped and logged. Overlap with a sync started by hand is prevented by the lock: the
  child exits 2 (LOCK-3), and the daemon logs it and does not retry that slot.
- DMN-8. `mirror github sync` and `mirror github metadata` work the same with or without a
  running daemon.
- DMN-9. The daemon logs to stdout, one line per event, each starting with the UTC time:
  `<time> serving on http://127.0.0.1:<port>`, `<time> <source>: starting scheduled sync (slot <HH:MM>)`,
  `<time> <source>: sync finished with exit <code> in <seconds> s`,
  `<time> <source>: slot <HH:MM> skipped, a sync is still running`,
  `<time> <source>: not scheduled: <config error>` (once per distinct error). When the child
  ends, its captured stdout and stderr are written to the daemon's stdout and stderr.
- DMN-10. When the port cannot be bound, `mirror serve` exits 2 with
  `cannot listen on 127.0.0.1:<port>: <reason>`.
- DMN-11. On SIGINT or SIGTERM the daemon stops the scheduler and the HTTP server and exits 0.
  It does not signal a child sync; a child that outlives the daemon ends on its own.
- DMN-12. The port is the first of: `--port`, `[server] port` of `mirror.toml` (CFG-25), 4280.

- DMN-13. Catch-up at start-up. At its first tick the scheduler checks each configured source
  once: it takes the source's most recent slot within the last 24 hours (later than now minus 24
  hours, not later than now). When that slot is later than `started` of the source's newest sync
  run record, or when there is no sync run record, the slot was missed while the daemon was not
  running, and one sync is started for it as in DMN-6 and logged as in DMN-9. Metadata run records
  do not count. At most one run is started per source, however many slots were missed. A source
  without a usable config at the first tick is not caught up later. With `--no-schedule` there is
  no catch-up.

## 17. HTTP API

### 17.1 Rules

- API-1. The server binds `127.0.0.1` only, never another address.
- API-2. A request is rejected with status 403 and error code `forbidden_host` unless its `Host`
  header equals `127.0.0.1:<port>` or `localhost:<port>` (letter case ignored), `<port>` being
  the listening port. A missing `Host` header is rejected the same way. This check comes first.
- API-3. Only `GET` and `HEAD` are answered. Any other method gets status 405, the header
  `Allow: GET, HEAD` and error code `method_not_allowed`. `HEAD` returns the headers of the
  matching `GET` without a body.
- API-4. The API is read-only: no request starts, stops or changes anything, on disk or on
  GitHub. It makes no GitHub request and starts no `gh` or `git` process.
- API-5. There is no authentication and the server sends no CORS headers
  (`Access-Control-*`). `OPTIONS` is answered with 405 like any other method.
- API-6. Every response has `Content-Type: application/json; charset=utf-8`,
  `Cache-Control: no-store` and a `Content-Length`. Bodies are JSON objects followed by a newline.
- API-7. Errors have the body `{"error": {"code": "<code>", "message": "<text>"}}` with these
  codes: `forbidden_host` (403), `method_not_allowed` (405), `not_found` (404; unknown path,
  unknown source, unknown run id), `bad_request` (400; invalid query value),
  `not_configured` (409; the source has no usable config, for the runs and repositories
  endpoints), `internal_error` (500). An unreadable manifest is
  `internal_error` with its message. A request that is not well-formed HTTP gets `bad_request`
  with the status of the HTTP library (for example 505).
- API-8. Paths are matched exactly, without a trailing slash. Unknown query parameters are
  ignored.
- API-9. Responses never contain secrets: they are built only from the files described in this
  document (which hold none, SEC-1), the config (which holds none) and `du`.
- API-20. Disk usage in the daemon: requests never wait for `du`. The daemon measures in the
  background. `disk` is null until the first measurement of a source has ended. A measurement is
  reused for 300 seconds; a status request that finds it older starts a new background
  measurement and returns the old value. A new measurement also starts when a scheduled sync
  ends. At most one `du` runs per source at a time.

### 17.2 Endpoints

- API-10. `GET /api/v1/status`: every registered source.

  ```json
  {
    "generated_at": "2026-10-25T13:21:41Z",
    "version": "0.1.0",
    "sources": {"github": { "...": "the source status object of STAT-3" }}
  }
  ```

  `mirror status --json` prints the same object.
- API-11. `GET /api/v1/health`:

  ```json
  {"ok": true, "version": "0.1.0", "pid": 512, "started": "2026-10-25T08:00:00Z",
   "uptime_seconds": 19301.0, "scheduler": true}
  ```

  `scheduler` is `false` with `--no-schedule`.
- API-12. `GET /api/v1/sources`:

  ```json
  {"sources": [{"name": "github", "title": "GitHub repositories", "configured": true,
                "config_path": "/Users/me/.config/databeets/mirror-github.toml",
                "config_error": null,
                "status_url": "/api/v1/sources/github/status"}]}
  ```

  Sources are listed in name order.
- API-13. `GET /api/v1/sources/<source>/status`: the source status object (STAT-3). Returned
  with status 200 also when the source is not configured or has a config error.
- API-14. `GET /api/v1/sources/<source>/runs?limit=N&kind=K`: run records, newest first by
  `started`. `limit` defaults to 20 and must be an integer from 1 to 200. `kind` is optional:
  `sync` or `metadata`; without it both kinds are returned. Each element is the complete run
  record (RUN-1, RUN-6). Files that cannot be parsed are skipped.

  ```json
  {"source": "github", "count": 2, "runs": [
    {"id": "metadata-20261025T131640Z", "kind": "metadata", "...": "..."},
    {"id": "20261025T131500Z", "kind": "sync", "...": "..."}
  ]}
  ```

- API-15. `GET /api/v1/sources/<source>/runs/<id>`: one run record, as the JSON object of the
  file. `<id>` must match `^(metadata-)?[0-9]{8}T[0-9]{6}Z(-[0-9]+)?$`; anything else, or an id
  without a file, is 404.
- API-16. `GET /api/v1/sources/github/repositories?org=ALIAS&status=S`: manifest entries sorted
  by key. Each element is the manifest entry (MAN-1) plus `"key"`. `org` keeps one alias (an
  alias without entries gives an empty list). `status` is one value or several separated by
  commas, each one of the `last_status` values of MAN-2 or `pending` (which selects
  `last_status` `""`); any other value is 400.

  ```json
  {"source": "github", "count": 1, "repositories": [
    {"key": "acme/api", "alias": "acme", "org": "acme", "name": "api",
     "last_status": "fetched", "...": "the other fields of MAN-1"}
  ]}
  ```

- API-17. Run progress is part of the status object (`run`, STAT-4 rule 7). Because it is read
  from `progress.json`, it is shown for runs started by the daemon, by hand, or by a LaunchAgent
  alike.
- API-18. The status endpoints are cheap enough to poll every 2 seconds: they read a few small
  files and never start a process (API-20).

## 18. LaunchAgents

- LA-1. `mirror launchagent` prints to stdout a macOS LaunchAgent property list (XML) that keeps
  the daemon running, and prints to stderr the commands to install, inspect and remove it. It
  installs nothing and writes no file.
- LA-2. The daemon plist has: `Label` `xyz.databeets.mirror`; `ProgramArguments`
  `[<mirror executable>, "serve", "--config", "<source>=<absolute config path>", ...]` with one
  `--config` pair per source whose config file is found at generation time (given with
  `--config` or found by the search order), and `--port <N>` appended only when `--port` was
  given; `KeepAlive` true; `RunAtLoad` true; `ProcessType` `Background`; `StandardOutPath`
  `<home>/Library/Logs/databeets/mirror.out.log`; `StandardErrorPath`
  `<home>/Library/Logs/databeets/mirror.err.log`; `EnvironmentVariables` as in LA-5.
- LA-3. `mirror github launchagent` prints the alternative for people who do not want a daemon:
  `Label` `xyz.databeets.mirror.github`; `ProgramArguments`
  `[<mirror executable>, "github", "sync", "--config", "<absolute config path>"]`;
  `StartCalendarInterval` an array with one `{"Hour": H, "Minute": M}` dictionary per schedule
  time (an array also for one time); `RunAtLoad` false; `StandardOutPath`
  `<home>/Library/Logs/databeets/mirror-github.out.log`; `StandardErrorPath`
  `<home>/Library/Logs/databeets/mirror-github.err.log`; `EnvironmentVariables` as in LA-5. With
  an empty schedule the command exits 2 with `[mirror] schedule is empty; nothing to schedule`.
- LA-4. `<mirror executable>` is the absolute path of the `mirror` command that is running. Both
  plists pin it and the absolute config path. When the executable cannot be determined the
  command exits 2.
  When the environment variable `MIRROR_EXECUTABLE` holds the absolute path of an existing file, that
  path is used as given, without resolving links: a wrapper script (a package manager's, for example)
  sets it to the stable command, because its own path may change with every upgrade.
- LA-5. `EnvironmentVariables` holds `PATH`: the folder of `<mirror executable>` first, then the
  fixed value `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`, so `git` and `gh`
  are found. A folder of the fixed value that equals the first one is not repeated.
  When a pinned config's root came from the environment (CFG-17), it also holds `MIRROR_ROOT`
  with the value in use, so the job resolves the same root.
- LA-6. Both commands load and validate the config first; a config error exits 2. With no config
  for any source, `mirror launchagent` exits 2. Without `--port`, `mirror launchagent`
  also validates `mirror.toml`. A relative `--config` path is made absolute against the current
  working folder (also for `mirror serve`).
- LA-7. The stderr text, with `<label>` and `<command>` being `xyz.databeets.mirror` and
  `mirror launchagent`, or `xyz.databeets.mirror.github` and `mirror github launchagent`:

  ```text
  # install
  mkdir -p ~/Library/Logs/databeets ~/Library/LaunchAgents
  <command> > ~/Library/LaunchAgents/<label>.plist
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<label>.plist
  # run now
  launchctl kickstart gui/$(id -u)/<label>
  # status
  launchctl print gui/$(id -u)/<label>
  # stop and unload
  launchctl bootout gui/$(id -u)/<label>
  # generate again after changing the schedule, the config path or the mirror installation
  ```

  For the daemon the "run now" pair of lines is left out.
- LA-8. Installing both agents is not needed; the daemon already schedules syncs. If both are
  installed the lock still prevents overlapping runs.

## 19. Troubleshooting behaviours

These behaviours must hold so that the listed problems can be diagnosed.

- TRB-1. `gh` not authenticated: `plan`, `sync` and `metadata` stop with exit code 2 and the
  message of GH-1. The token needs the scopes `repo` and `read:org` and SSO authorisation for
  each organisation; the tool does not check scopes itself.
- TRB-2. Git credentials: with transport `ssh`, a key that needs a passphrase and is not in an
  agent makes each clone fail quickly with git's own message (SYNC-8), reported as `failed`.
- TRB-3. `dirty`: the entry's `last_error` and the output line say how many paths changed. Once
  the clone is clean again the next sync fetches it.
- TRB-4. `diverged`: moving the folder away (for example into `_retired/`) makes the next sync
  clone it fresh, because the repository then has no clone (PLAN-1).
- TRB-5. `failed`: `status` shows the message of the last run; failed repositories are tried
  again on every sync; `sync --only <name> --verbose` shows the git output.
- TRB-6. Retirement held back: `status` shows `retirement skipped` for the last run; `plan`
  shows the reasons.
- TRB-7. Lock held: the message names the kind of run and its pid (LOCK-3).
- TRB-8. Metadata stopped by the rate limit: shown on the `last metadata run` line of `status`;
  the snapshots left over are refreshed by the next run.
- TRB-9. Metadata failed for a repository: listed under the last metadata run in `status`; a
  section that fails on its own is not a failure and is visible in `snapshot.errors`.

## 20. Testing

- TEST-1. The test suite runs with `uv run pytest`, fully offline. No test may use the network,
  start a real `gh`, `git` or `du`, or read or write a real mirror root or the real home folder.
- TEST-2. All external commands go through one injectable command runner. Tests replace it with
  a fake that returns prepared results and records the calls.
- TEST-3. The home folder, the current working folder, the environment variables, the clock
  (current time, local time zone, sleeping) and the output streams reach the code through one
  context object. Code must not read `os.environ`, `Path.home()`, `Path.cwd()`,
  `datetime.now()`, `time.time()`, `sys.stdout` or `sys.stderr` directly, except where the
  context object is built for the real program.
- TEST-4. Tests use temporary folders for the home folder and the root.
- TEST-5. HTTP API tests start the server on port 0 (any free port) of `127.0.0.1` and talk to
  it with the standard library. This loopback traffic is the only socket use allowed in tests.
- TEST-6. Scheduler tests drive the scheduler tick by tick with a fake clock; they do not sleep.
- TEST-7. Every requirement of this document that describes observable behaviour must be covered
  by at least one test, named so that the requirement identifier can be found (for example
  `test_ret_5_guard_trips_at_two_of_fourteen`).

## 21. Example config shipped with the project

- EX-1. The project ships `mirror-github.example.toml` with this content:

  ```toml
  # Settings for `mirror github`. Copy to ./mirror-github.toml or
  # ~/.config/databeets/mirror-github.toml and edit.
  # Timestamps written by the tool are UTC; `schedule` is local time.

  [mirror]
  root = "$MIRROR_ROOT"         # absolute path, ~ path, or $MIRROR_ROOT; ~/.config/databeets/mirror.env can set it per machine
  workers = 8                   # parallel git operations
  clone = "blobless"            # blobless | shallow | full
  size_cap_mb = 1024            # larger repositories are skipped unless listed in allow_large
  schedule = ["06:15", "18:15"] # local times of scheduled syncs; one "HH:MM" string also works
  rate_sleep_seconds = 0        # minimum gap between the starts of git operations
  transport = "ssh"             # ssh | https

  [orgs.beets]                  # the table name is the alias: the folder name under the root
  github = "databeets"          # the GitHub organisation or user login
  mode = "all-non-archived"     # explicit | all-non-archived
  include = []                  # added on top of the mode; the only way to mirror an archived repository
  exclude = []                  # removed from the scope
  allow_large = []              # mirrored even when over size_cap_mb
  include_forks = true          # false leaves forks out, except those named in include

  [orgs.acme]
  github = "acme"
  mode = "explicit"             # only the repositories named in include
  include = ["api", "web"]
  exclude = []
  allow_large = ["web"]

  [roster]
  path = ""                     # reserved; ignored

  [metadata]
  enabled = true                # sync refreshes due snapshots after clone, fetch and retire
  tier = "core"                 # core | full
  max_age_days = 7
  budget = 1500                 # GitHub requests per run spent on metadata
  workers = 4
  ```
