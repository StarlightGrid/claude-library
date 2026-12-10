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
| `tools/sync_agents.py` | Copies the profiles into a `.claude/agents/` folder for Claude Code, mapping each tier to a model and leaving out any agent you switched off. Run it after changing a profile |
| `tools/agent_env.py` | Gives each agent its own Git and GitHub identity (card 0.13). `init` writes the generated settings, `exec` runs a command with them, and `claude-settings` turns Claude Code attribution and agent teams off. Setup steps are in `PLAYBOOK.md`, section 1 |
| `.gitmessage` | The commit message template every commit follows (Charter 2.11.7). The agents' git environment uses it, and you can too: `git config commit.template <path>` |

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

The relay order is in Charter 3.2.1: `[architect]` → `[ux-designer]` → `[data-analyst]` (plan) → `[database-administrator]` → `[core-platform]` → `[test-engineer]` → `[backend-engineer]` → `[frontend-engineer]` → `[tooling-engineer]` → `[data-analyst]` (audit) → `[product-marketing]` → `[technical-writer]` → `[security]` → `[quality-assurance]` → `[system-administrator]` → `[release-operations]`, with `[code-reviewer]` checking after each stage that commits code.

## Status

Each profile in `agents/` has a `status`:

- `approved`: the CEO went through it in an interview. (`[chief-of-staff]`)
- `defaults-applied`: written from the Charter, with recommended answers applied to its open questions, but not yet interviewed in detail. The other 26 are here.

Every profile has "When to use" and "When to skip" sections and a **Routing** section generated from the routing matrix (`tools/routing.py profiles`). The matrix decides when an agent runs (Charter 3.2.7).

## Using the profiles

Run `python3 claude-library/tools/sync_agents.py` from the workspace. It writes generated copies to `<workspace>/.claude/agents/`, so a Claude Code session in the workspace can delegate to them. To switch an agent off, set `"agents": {"<tag>": {"enabled": false}}` in `operator/starlight.config.json` and sync again. A switched-off agent is never used (Charter 3.2.7 a).

## Rules

- Profiles name a **tier** (`Fast`, `Balanced`, `Reasoning`), never a model. The tier-to-model mapping is configuration (Charter 3.1.1).
- The `.claude/` copies in working repositories are generated from this repository and are never edited by hand. Until the sync service exists (roadmap 3.50), they are copied.
- Nothing personal, machine-specific, or secret belongs here. See `PUBLICATION_POLICY.md` in `governance`.

## Setup

Double-click `Initialize.command`, or run `./Initialize.command --check` to validate the profiles without changing anything.
