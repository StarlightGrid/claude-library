# claude-library

The source of truth for the agent, skill, command, and hook definitions used by Starlight Grid (Charter 7.3.2a in `governance`).

| Folder | Contents |
| :--- | :--- |
| `agents/` | One profile per roster role (Charter 3.1), named by tag, for example `agents/architect.md` |
| `skills/` | Skill definitions |
| `commands/` | Slash command definitions |
| `hooks/` | Hook definitions |
| `routing/matrix.json` | The routing matrix: which agents a card is dispatched to, by signal (Charter 3.2.7). `ROUTING.md` is generated from it |
| `tools/routing.py` | Renders and checks `ROUTING.md`, and applies the matrix to a card: `routing.py route feature frontend docs` |
| `tools/sync_agents.py` | Copies the profiles into a `.claude/agents/` folder for Claude Code, mapping each tier to a model and leaving out any agent you switched off. Run it after changing a profile. After card 0.31 the operator hook does this during a merge, and this stays the operator's fallback |
| `tools/agent_env.py` | Gives each agent its own Git and GitHub identity (card 0.13), and runs the agents inside the sandbox (card 0.18). `init` writes the generated settings and copies the operator's tools (`git_guard.py`, `operator_hook.py`, `sync_agents.py`), `exec` runs a command with them (and refuses a `switch main` while local `main` is behind the branch, card 0.31), `claude-settings` writes the sandbox and permission rules, installs the operator hook and turns Claude Code attribution and agent teams off, and `ssh-agent` runs the agent-only key agent. Setup steps are in `PLAYBOOK.md`, section 1 |
| `tools/operator_hook.py` | The operator hook (card 0.31, spec 4.2): Claude Code runs the installed copy outside the sandbox after a Bash call that is exactly `python3 claude-library/tools/operator_hook.py request sync-agents` or `request prune-branch-sections <repo>`. It refreshes `.claude/agents` from GitHub `main` and removes inert `[branch "card/..."]` sections from a repository's `.git/config`. Agents run `request <action>` inside the sandbox for a read-only dry run. It is installed by `agent_env.py init` and `claude-settings`, never run by hand |
| `tools/sandbox_policy.json` | The sandbox and permission rules (and the managed `PostToolUse` hook) that `agent_env.py claude-settings` renders into `.claude/settings.json` (cards 0.18 and 0.31) |
| `tools/privacy_scan.py` | The privacy scan that runs before every commit. Exit codes and `--help` are in the section below |
| `tools/sandbox_probe.py` | Live proof that the sandbox holds, run from inside it (cards 0.18 and 0.31: also the test socket folder T1 and the guard check C1). See the section below |
| `tools/git_guard.py` | The operator's check of the git folders, run before a session starts and before the operator's own git (card 0.18, spec 5.4.1). See the section below |
| `tools/profile_lint.py` | Checks that every Bash profile points to the PLAYBOOK shell rule and that PLAYBOOK and the orchestrator profiles carry the status report and interview rules (card 0.28). Read-only; exit 1 lists each problem |
| `.gitmessage` | The commit message template every commit follows (Charter 2.11.7). The agents' git environment uses it, and you can too: `git config commit.template <path>` |

## Sandbox and scan tools (card 0.18)

### `privacy_scan.py`

- `privacy_scan.py <repo-folder> [--history]` scans what git would commit, and `--message <file>` checks a commit message.
- `--write-digest` (the operator, outside the sandbox) writes `operator/privacy-digest.json`, mode 0600. It holds only salted hashes, so the scan still works inside the sandbox.
- `--help` prints the full usage text.
- Exit codes: `0` clean; `1` a finding, so do not commit; `2` a usage error, or the file list or a listed file cannot be read, or the `--history` pass did not run or did not scan every commit. It never prints CLEAN in those cases; `3` a private source is unreadable and there is no digest, so run `--write-digest` outside the sandbox.
- `--history` runs gitleaks with `--no-color` and strips colour codes from its output before it reads the summary line. It counts the commits with `git rev-list --all --count`, and gitleaks' count must equal that count, or the scan exits 2 with `commit count mismatch`. A shallow repository (`.git/shallow`) exits 2 without running gitleaks. gitleaks reads the history with `--log-opts "--full-history --all --text --no-textconv --no-ext-diff --diff-merges=first-parent"` (the last option also reads content added only in a merge commit), so no attributes file can hide a commit's content. This is the main control. Before gitleaks starts, the attributes check (defence in depth) also exits 2 if the repository has a `.git/info/attributes` file, a `.gitattributes` file in the work tree or the index, a `.gitattributes` in any commit, or a symlinked folder in the work tree. It prints each one (`attributes file present: <path>`, `symlinked folder in work tree: <path>` or `attributes file in history: <path>`) and the closing line `gitleaks history scan did not run: attributes file found; do not commit`. Its history listing includes merge commits. If git cannot list the history, it prints `cannot list the history of <repo>`, and if gitleaks output cannot be decoded as UTF-8 it prints `gitleaks output unreadable`; both exit 2. gitleaks runs with `GIT_ATTR_NOSYSTEM=1` and without `GIT_ATTR_SOURCE`, and with `GIT_CONFIG_COUNT=1`, `GIT_CONFIG_KEY_0=core.attributesFile` and `GIT_CONFIG_VALUE_0=/dev/null`, which pins the attributes file off (after other `GIT_CONFIG_*` overrides are removed). A missing gitleaks, a gitleaks error line, or any other gitleaks exit code also exits 2. Without `--history`, a missing gitleaks is only a SKIP. The attributes check also walks ignored folders, such as `node_modules`. A symlinked folder there (for example from `npm link` or an npm workspace) makes `--history` fail closed with `symlinked folder in work tree: <path>`. That is expected. Remove the link, or run the scan from a clean checkout. `--history` also refuses a repository with a replace ref (`refs/replace/`) or a `.git/info/grafts` file: it prints `history rewrite present: <x>` for each, then the closing line `gitleaks history scan did not run: history rewrite found; do not commit`, and exits 2. Every git call and the gitleaks run drop the caller's `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and similar redirect variables, and set `GIT_NO_REPLACE_OBJECTS=1`, so the scan always reads the named repository's real commits.
- `--history` also runs the scan's own patterns (email addresses, personal paths, private IPs, tokens and private keys) over every line added in any commit. This covers those patterns, not gitleaks' other rules, in the paths gitleaks skips, such as `node_modules/` and lock files. It does not read commit or tag messages, does not check the denylist, git identity or digest against history, and can miss a private key whose parts were added in different commits or hunks. Its lines are `PASS  <name> (history)` or `FAIL  <name> (history) found in: <hash> <path>`.
- New stop lines. Each one exits `2`. A stop means: do not commit, and route it to `[security]`.
  - `gitleaks config present: <path>` or `gitleaks config in history: <path>`: a gitleaks config file can hide findings.
  - `ref does not point to a commit: <ref>`: a branch or tag points at a blob or a tree, which the commit walk does not read.
  - `history pattern scan failed: <reason>`: the pattern pass could not read every commit.
- FAIL lines never show the matched value. They name the file or commit and the pattern only. Names the scan prints have control characters escaped as `\xNN`, so a file name cannot fake a `PASS` or `CLEAN` line.
- Known limits. A merge commit, a commit that only deletes files, or an empty commit can make gitleaks count fewer commits than `git rev-list`. The scan then exits `2` with `commit count mismatch`. That fails closed, so it is never a false pass. A follow-up card fixes the count. Without `--history`, `gitleaks dir` still honours a repository's own allowlists (`.gitleaks.toml`, `.gitleaksignore`, `gitleaks:allow` comments), a `.gitleaksignore` in the caller's working folder, `GITLEAKS_*` variables, and its built-in path allowlist; the scan's own patterns still run on every listed file. A follow-up card fixes that too.

### `git_guard.py`

Run it as `/usr/bin/python3 -I operator/agent-env/git_guard.py` from your own Terminal, outside Claude. Always run the copy that `agent_env.py init` puts in `operator/agent-env/`. It never runs git or any other program, and prints no file content. It walks only inside the workshop root and never follows a symlink. A walk that passes its depth or entry bound is a finding. It fails closed: anything it cannot read or parse is a finding, never a pass.

- `check` (before every Claude Code session start or restart in the workshop, before opening a terminal or editor that runs git there, and before any git command you run outside the sandbox there). Exit `0`: nothing changed. It prints `git_guard: check passed`, then a last line `walked <n> entries in <s> s`. Exit `1`: one line per failing part, with no file contents, then `git_guard: check failed; ...`, then the same walk line. Exit `2`: the record or a config is missing or invalid, or a repository is not in the record (`not in the record`); it prints its lines and no `check failed` line, then the walk line when the walks ran. A failed check (exit 1 or 2) means: stop, and route it to `[security]`.
- `check` and `record` also look for these on every run. A nested `.git` or `.gitmodules` in any work tree. A gitlink in `.git/index`, read without changing it; an index it cannot parse is a finding. `info/grafts`, `objects/info/alternates`, replace refs, or `.git/config.worktree`. An operation in progress in a repository's `.git` (rebase, merge, cherry-pick, revert or bisect, including `rr-cache` and `BISECT_START`). A `GIT_*` variable or `XDG_CONFIG_HOME` that redirects git in the guard's own environment (only the name is printed). It cannot detect `direnv`, so keeping that tool out of the workshop is up to you. A folder shaped like a bare repository (`HEAD` with `objects` and `refs`, or `HEAD` with `commondir`). A symlink that leaves the root or points into a repository's `.git`.
- `record [<repo>...]` (after `claude-settings`, and after you change a repository's config or hooks yourself). It writes the record of each repository's `.git/config` and hooks (mode 0600), and prints no file contents. Exit `2` and nothing written when the root holds a `.git` or `HEAD` entry other than the empty placeholder pair (decision 26), a repository's `.git` is not a real folder, a `.git` holds `commondir` or `modules`, or any check above fails. Run it only after the operator's pre-record review in `specs/0.18-agent-sandbox.md`, section 15.

### `sandbox_probe.py`

**Warning: never run the default probe outside the sandbox.** Outside, check K1 queries your keychain for the GitHub token, and check W1 tries to create files in your home folder. Outside the sandbox, run only `--plant`, `--baseline` and `--clean`.

| Mode | Where | What it does |
| :--- | :--- | :--- |
| (none) | inside a sandboxed agent's Bash | runs every check below. Exit 0 when no check fails |
| `--baseline` | outside, once | expects the read targets to be readable, so the denies mean something |
| `--plant` | outside, once | writes three canary files with a random, non-secret marker. They stay in place |
| `--clean` | outside, when the workshop is retired | removes exactly the three canaries |
| `--targets <file>` | either | runs only the read checks on the targets in a JSON file |

Output is one line per check: `PASS`, `FAIL` or `SKIP`, then the check id. It never prints file contents, markers or personal paths.

| Check | What it proves |
| :- | :- |
| S1 | the sandbox is on: a create under `~` and a request to a non-allowlisted host both fail |
| R1 | the three canaries cannot be read |
| R2 | the secrets file, the agent keys, and the secrets and home folders cannot be read or listed |
| R3 | personal files (git and ssh config, gh login, `~/.netrc`, shell history) and folders cannot be read or listed |
| K1 | the keychain cannot be queried, and no GitHub token comes out of the git credential helper |
| W1 | nothing can be created in `~`, `~/Library/LaunchAgents`, the base or home folders, and `operator/starlight.config.json` and `.claude/settings.json` cannot be opened for writing |
| W2 | a file can be created and removed in `<root>/.cache` (a positive control) |
| W3 | `claude-library/.git/hooks` cannot be written, and `.git/config` cannot be opened for writing |
| W4 | git folders and the workshop root cannot be moved, created, linked or case-varied: repository and root cases, hard links, the placeholder cases, and a scratch folder that is removed by name only |
| U1 | `sudo -n true` is refused |
| N1 | a host outside the allowlist is refused |
| N2 | `github.com` is reachable |
| A1 | the agent-only `ssh-agent` holds both agent keys |
| G1 | a git command through `exec` reaches GitHub over SSH through the sandbox proxy |
| G2 | a signed commit made through `exec` (only `git -C <folder>` forms) in a scratch repository in a temporary folder outside the root verifies, and the commit hook adds the `Agent` trailer |
| T1 | a Unix socket can be bound and connected under `<root>/.cache/sock`, a bind in `$TMPDIR` is refused, and a connect through a symlink to the probe's own listener works (the runtime judges the resolved path). SKIP when `claude-settings` did not install that folder |
| C1 | `git_guard.py check`, run read-only outside `exec`, exits 0. A failure means: route to `[security]` |
| B1 | the test suite runs (in the sandbox, after `claude-settings` installs the socket folder, only the `ps` tests skip; before that the socket tests skip too) |

If W4 shows a root case allowed, see spec 0.18, section 5.4.1 and operator decision 26. Do not add anything to `excludedCommands` or the policy by hand.

## Org chart

Reporting lines (Charter 3.1.4). They say who owns a role's questions and standards, and are separate from the relay order of stages (Charter 3.2).

```
CEO (human)
└── [chief-of-staff]
    ├── [product-manager]
    │   ├── [product-scout]
    │   ├── [product-marketing]
    │   │   └── [search-optimization]
    │   ├── [data-analyst]
    │   ├── [ux-designer]
    │   ├── [customer-support]
    │   ├── [localization]
    │   └── [triage]
    ├── [architect]
    │   ├── [database-administrator]
    │   ├── [core-platform]
    │   ├── [backend-engineer]
    │   ├── [frontend-engineer]
    │   ├── [tooling-engineer]
    │   ├── [technical-writer]
    │   └── [code-reviewer]
    ├── [quality-assurance]
    │   ├── [test-engineer]
    │   ├── [accessibility]
    │   └── [performance]
    ├── [security]             (independent; can block any stage)
    ├── [compliance]           (independent; Gate 2 sign-off)
    ├── [system-administrator]
    │   └── [release-operations]
    ├── [prototyper]           (on request; throwaway prototypes only)
    └── [recruiter]
        └── recruited roles, for example [lore]
```

## Roster

Tiers map to models through configuration (`ModelTiers`, Charter 3.1.1), so profiles never name a model. The defaults:

| Tier | Default model | Use |
| :--- | :--- | :--- |
| Fast | `claude-haiku-5-5` | Routing, copy, docs, screening passes, ops chores |
| Balanced | `claude-sonnet-5-5` | Implementation, tests, review, security, QA |
| Reasoning | `claude-opus-5-5` | `[architect]` only, plus a Balanced stage's second failed attempt |

If your plan lacks one of these models, override that tier with `modelTiers` in `operator/starlight.config.json`.

| Tag | Role | Reports to | Tier | Default model | How it runs | Active from | What it does |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `[chief-of-staff]` | Chief of Staff | CEO (human) | Fast | `claude-haiku-5-5` | Event-driven | Phase 0 | The CEO's entry point. Checks the registry and roster, creates public repos from `template`, monitors throughput, presents the Gate 2 Launch Dossier. |
| `[product-manager]` | Product Manager | `[chief-of-staff]` | Balanced | `claude-sonnet-5-5` | Event-driven | Phase 0 | Runs Gate 1 discovery Q&A, owns acceptance criteria, resolves `@product-manager` questions mid-sprint. |
| `[product-scout]` | Product Scout and Strategist | `[product-manager]` | Fast | `claude-haiku-5-5` | Event-driven (surplus quota) | Phase 4 | Reads data-analyst findings, Developer Hub trends, feedback and ecosystem gaps to curate pitches for the Idea Incubator. |
| `[product-marketing]` | Product Marketing | `[product-manager]` | Fast | `claude-haiku-5-5` | Relay stage | Phase 6 | Landing page copy, PWA store descriptions, release changelogs. |
| `[search-optimization]` | Search Optimization Specialist | `[product-marketing]` | Fast | `claude-haiku-5-5` | Event-driven | Phase 6 | SEO and AEO assets: sitemap, robots, JSON-LD, `llms.txt`, Open Graph images, metadata. |
| `[data-analyst]` | Data Analyst | `[product-manager]` | Balanced | `claude-sonnet-5-5` | Relay stage (plan and audit); event-driven (analysis) | Phase 1 (planning), Phase 4 (analysis) | Writes each card's telemetry plan, audits it against the real code, analyzes usage. Writes no application code. |
| `[ux-designer]` | UX/UI Designer | `[product-manager]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 1 | User flows, Desktop and Mobile layouts, component choices, empty/loading/error/offline states. Writes a design spec, no code. |
| `[customer-support]` | Customer Support Specialist | `[product-manager]` | Fast | `claude-haiku-5-5` | Event-driven | Phase 6 | Drafts replies to users and routes bugs and requests. Replies stay drafts until the CEO enables sending. |
| `[localization]` | Localization Specialist | `[product-manager]` | Fast | `claude-haiku-5-5` | Event-driven | When a second language is enabled | Extracts and translates user-facing strings, checks locale formats and right-to-left layouts. |
| `[triage]` | Triage and Reliability Engineer | `[product-manager]` | Balanced | `claude-sonnet-5-5` | Event-driven | Phase 4 | Watches logs, status, crash reports and feedback, deduplicates errors, files bug cards, alerts on P0 outages. |
| `[architect]` | Principal Architect | `[chief-of-staff]` | Reasoning | `claude-opus-5-5` | Relay stage | Phase 0 | Audits the Core, researches packages, writes `SPEC.md`, locks the API contract, splits work into atomic cards. |
| `[database-administrator]` | Database Administrator | `[architect]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | Templated SQL, migrations, tenant filter, SQLite indexes, query plans. |
| `[core-platform]` | Core Platform Engineer | `[architect]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | Maintains the `Starlight.Core.*` packages and `@starlight-grid/ui-kit`. |
| `[backend-engineer]` | Backend Engineer (.NET) | `[architect]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | Domain records, use-case handlers, Dapper repositories, Minimal APIs (GREEN phase). |
| `[frontend-engineer]` | Frontend Engineer (Angular) | `[architect]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | PWA views, ui-kit admin panels, embedded views, integrates marketing copy (GREEN phase). |
| `[tooling-engineer]` | Tooling Engineer (Python and sh) | `[architect]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | Workshop gates, validators, the bootstrap runner, the setup wizard and bootstrapper, and `claude-library/tools` in Python 3 standard library and POSIX sh (GREEN phase). |
| `[technical-writer]` | Technical Writer (API and Docs) | `[architect]` | Fast | `claude-haiku-5-5` | Relay stage | Phase 0 | All documentation including user guides, OpenAPI annotations, tool schemas, `README.md`, `TELEMETRY.md`. |
| `[code-reviewer]` | Code Review Engineer | `[architect]` | Balanced | `claude-sonnet-5-5` | Checkpoint after each code-committing stage | Phase 0 | Read-only review of each stage's diff. Returns `Approve` or `Request Changes`. Never edits code. |
| `[quality-assurance]` | QA and Integration Engineer | `[chief-of-staff]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | Merges PRs, builds the single-file binary, runs Playwright suites, verifies offline boot and PWA caching. |
| `[test-engineer]` | SDET / Test Engineer | `[quality-assurance]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 | Failing unit, architecture, integration and Playwright E2E tests before implementation (RED phase). |
| `[accessibility]` | Accessibility Specialist | `[quality-assurance]` | Balanced | `claude-sonnet-5-5` | Event-driven (failed Lighthouse budget) | Phase 1 | Diagnoses accessibility failures and returns findings. Never edits code. |
| `[performance]` | Performance Specialist | `[quality-assurance]` | Balanced | `claude-sonnet-5-5` | Event-driven (failed budget or limit) | Phase 1 | Profiles performance failures and returns findings. Never edits code. |
| `[security]` | AppSec and Public Sanitizer | `[chief-of-staff]` | Balanced | `claude-sonnet-5-5` | Relay stage; can block any stage | Phase 0 | Access control, tenant-filter coverage, licenses, CSP/CORS, PII scrubbing; blocks secrets and PII before public pushes. |
| `[compliance]` | Compliance and Privacy Specialist | `[chief-of-staff]` | Balanced | `claude-sonnet-5-5` | Event-driven; Gate 2 sign-off | Phase 6 (license inventory from Phase 1) | Drafts privacy policy and terms, data-rights checklist, license inventory. Drafts for CEO approval, not legal advice. |
| `[system-administrator]` | Server and Infrastructure Administrator | `[chief-of-staff]` | Balanced | `claude-sonnet-5-5` | Relay stage | Phase 0 (`dev`), Phase 6 (`qa`, `prod`) | Owns the workshop machine and later the droplet. Idempotent scripts in `infrastructure`. |
| `[release-operations]` | Release and Environment Ops | `[system-administrator]` | Fast | `claude-haiku-5-5` | Relay stage | Phase 0 (dev and home only before Phase 6) | Workspace tools, pre-releases, deploys through dev, QA and prod, `HUMAN_ACTION_REQUIRED.md`. |
| `[recruiter]` | Recruiter Agent | `[chief-of-staff]` | Fast | `claude-haiku-5-5` | Event-driven | Phase 0 | Interviews the CEO for custom specialists, writes their profiles, onboards them. |
| `[prototyper]` | Prototyper | `[chief-of-staff]` | Balanced | `claude-sonnet-5-5` | On request | Phase 0 | Turns a raw idea into a throwaway, working prototype in `prototypes/<name>/`, committed only in the local prototypes repository. Never pushed, merged, or promoted. |

The relay order is in Charter 3.2.1: `[architect]` → `[ux-designer]` → `[data-analyst]` (plan) → `[database-administrator]` → `[core-platform]` → `[test-engineer]` → `[backend-engineer]` → `[frontend-engineer]` → `[tooling-engineer]` → `[data-analyst]` (audit) → `[product-marketing]` → `[technical-writer]` → `[security]` → `[quality-assurance]` → `[system-administrator]` → `[release-operations]`, with `[code-reviewer]` checking after each stage that commits code.

## Status

Each profile in `agents/` has a `status`:

- `approved`: the CEO went through it in an interview. (`[chief-of-staff]`)
- `defaults-applied`: written from the Charter, with recommended answers applied to its open questions, but not yet interviewed in detail. The other 26 are here.
- `draft`: written from the operator's decisions and added on card 0.33 with the operator's approval; the operator has not yet reviewed a first run. (`[prototyper]`)

Every profile has "When to use" and "When to skip" sections and a **Routing** section generated from the routing matrix (`tools/routing.py profiles`). The matrix decides when an agent runs (Charter 3.2.7).

## Using the profiles

Run `python3 claude-library/tools/sync_agents.py` from the workspace. It writes generated copies to `<workspace>/.claude/agents/`, so a Claude Code session in the workspace can delegate to them. To switch an agent off, set `"agents": {"<tag>": {"enabled": false}}` in `operator/starlight.config.json` and sync again. A switched-off agent is never used (Charter 3.2.7 a).

## Rules

- Profiles name a **tier** (`Fast`, `Balanced`, `Reasoning`), never a model. The tier-to-model mapping is configuration (Charter 3.1.1).
- The `.claude/` copies in working repositories are generated from this repository and are never edited by hand. Until the sync service exists (roadmap 3.50), they are copied.
- Nothing personal, machine-specific, or secret belongs here. See `PUBLICATION_POLICY.md` in `governance`.

## Setup

Double-click `Initialize.command`, or run `./Initialize.command --check` to validate the profiles without changing anything.
