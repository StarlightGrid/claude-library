# Playbook: how work is done here

> Read this before you start any card. The Charter (`governance/charter/README.md`) says **what the rules are**. Your profile says **what your role does**. This playbook says **how, step by step**, so nobody has to work the routine out again. If a step here is wrong or missing, say so in your handoff note, and fix it through a card. Never work around it quietly.

## 1. Before you start

1. **Read the card.** Its acceptance criteria ("Done when") are the definition of done. If it has none that a test could check, stop and route it to `[product-manager]`.
2. **Read the plan.** For a card that went through `[architect]`, that is the card's `SPEC.md`. Build what it says. If it is wrong, say so in your handoff note instead of building something else.
3. **Read your profile** and the handoff notes of the stages before you. Do only your stage's work.
4. **Read the index, then only what you need.** Read `governance/charter/README.md` and `governance/roadmap/README.md`. Then open only the Charter and roadmap files that your card and profile cite. `python3 claude-library/tools/charter_check.py --where <id>` prints the file and line of a clause (for example `--where 2.11.7`) so you need not open the file yourself.
5. **Know where things are.** The workspace root holds one folder per repository plus `operator/` (per-operator state, never committed). Your settings come from `operator/starlight.config.json`. Never hard-code a path, name, or address that is in that file (Charter 2.13.1).
6. **Never read or write** the secrets folder or the `home` folder (paths in `starlight.config.json`). Since card 0.18 the operating system makes both folders unreadable inside the sandbox. The agent keys are used only through the agent's own `ssh-agent` socket, by `agent_env.py exec` (section 5). You never open them yourself.
7. **Operator setup** (the operator only, never the orchestrator and never an agent; inside the sandbox these commands fail). Git 2.32 or newer is required: `init` and `exec` refuse older git.
   - `python3 claude-library/tools/agent_env.py init`: once after setup, and again after any change to `starlight.config.json` or after rotating the signing key. `init --check` reports what would change and writes nothing; exit 1 means something would change. `init` also copies `operator_hook.py` and `sync_agents.py` into `operator/agent-env`: the reviewed copies that the operator hook runs (spec 0.31, section 4.2).
   - `python3 claude-library/tools/agent_env.py claude-settings`: on the same occasions and after any change to `sandbox_policy.json`. Then restart the Claude session in the workspace root. It sets the sandbox, the permission rules and the bypass lock in `<paths.root>/.claude/settings.json`, keeps every other setting, and also applies to your own sessions started in that folder. It also installs the operator hook (a `PostToolUse` command that runs outside the sandbox and serves `request sync-agents` and `request prune-branch-sections`), the Edit denies for `.claude/agents` and `.vscode`, and the test socket folder `<root>/.cache/sock`. It refuses (exit 2, nothing written) when the `init` copy of `operator_hook.py` is missing: run `init` first. `claude-settings --check` reports without writing.
   - `python3 claude-library/tools/sync_agents.py`: the operator's own fallback for refreshing `.claude/agents` from the operator's work tree (or `--target DIR` for a working repo), run in the operator's own terminal. Normally the operator hook does this from GitHub `main` (`request sync-agents`, section 6).
   - `python3 claude-library/tools/agent_env.py ssh-agent install`: once, then after a key rotation or a change to the socket path. `install --check` reports without writing. `ssh-agent stop` revokes the agent's keys until the next login; `uninstall` revokes them for good.
   - `python3 claude-library/tools/privacy_scan.py --write-digest`: once, and after changing the scan denylist or your git identity. It lets the privacy scan work inside the sandbox.
   - `python3 claude-library/tools/sandbox_probe.py --plant`: once. Then `--baseline` once, outside the sandbox. `--clean` only when the workshop is retired.
   - `git_guard.py record`: item 8 below.
8. **Git guard** (`record` is the operator's only; `check` is run by the operator, and by agents read-only, see the end of this item). Run `/usr/bin/python3 -I operator/agent-env/git_guard.py check` from your own Terminal, outside Claude. Run it before every Claude Code session start or restart in the workshop, before opening a terminal or editor that runs git in the workshop (or turn that git integration off there, spec 0.18 decision 27), and before any git command you run outside the sandbox there, including `privacy_scan.py` and other tools that call git. Run git only from a repository's top folder, or with `git -C <repo>`. Keep workshop shells free of `GIT_*` variables, `XDG_CONFIG_HOME` and `direnv`; `check` cannot detect `direnv`, so that rests on you. Never continue, skip or replay a rebase, merge, cherry-pick, revert or bisect you did not start (decision 29; `check` also reports `rr-cache` and `BISECT_START`). Set `safe.bareRepository=explicit` in your own global git configuration yourself (decision 25). After you change a repository's `.git/config` or hooks yourself (for example `push -u` or `remote set-url`), run `git_guard.py record <repo>`. Before the first `record`, and again before any `record` that follows a failed `check`, do the pre-record review in `specs/0.18-agent-sandbox.md`, section 15. After you create or clone a repository, run `check` on the existing repositories by name, run `claude-settings`, run `record <new repo>`, then restart the session. A failed `check` means: stop, do not start the session or run git there, and route it to `[security]`. Agents may run `check` read-only as an early warning: `/usr/bin/python3 -I operator/agent-env/git_guard.py check [<repo>...]` from the workspace root, inside the sandbox and outside `exec` (spec 0.31, section 6.4). On exit 1 or 2, an agent stops the merge steps for that repository and routes to `[security]`; it never runs `record` to clear the result. `record` stays operator-only, and the sandbox denies writes to the guard's folder. The one record write an agent can cause is the narrow `config` digest update of `request prune-branch-sections` (section 6; spec 0.31, section 6.3). The VS Code git integration must be off in the workshop (spec 0.31, section 6.1; decision 27 (a)): the operator creates `<root>/.vscode/settings.json` with `{"git.enabled": false}` and opens VS Code only on the workshop root. The guard does not tolerate VS Code's `[branch ...]` sections (decision D3 was declined), so a leftover one fails `check` until `request prune-branch-sections` removes it once its branch is gone.
9. **Interim until card 0.18 is merged.** Run the operator steps above from the card branch at its reviewed head. First run `/usr/bin/python3 -I operator/agent-env/git_guard.py check claude-library`, and only when it exits 0 run `git -C claude-library switch card/0.18-agent-sandbox`. Then run the same `check claude-library` again, because the switch changed the work tree, and only when it exits 0 run `git -C claude-library status --porcelain`, which must print nothing. Until the guard copy exists, the pre-record review in the spec (section 15) stands in for the check. After the merge, run them from a clean checkout of `main` (Risk R6, spec 0.18).

## 2. How a card moves

1. `[chief-of-staff]` routes the card: it answers the yes/no signals in `claude-library/ROUTING.md` and posts the snapshot (`python3 claude-library/tools/routing.py route <signals> --snapshot`).
2. The chosen agents run **one at a time, in relay order** (Charter 3.2.1). A stage with nothing to do is an **N/A** with a one-line reason, never silently skipped.
3. After every stage that commits code, tests, scripts, or contract files, `[code-reviewer]` reviews **that stage's diff only**. `Request Changes` sends it back to the same stage. The card moves on only after `Approve`.
4. Nothing is pushed until `[security]` has cleared that exact head SHA (Charter 3.2.7 c). Card-branch pushes then need no prompt. Pushes to `main` and branch deletions on GitHub still need the operator's approval (section 6).
5. **At every card boundary**, the orchestrator (`[chief-of-staff]`) does these before it reports:
   - Updates the **START HERE** section of `operator/followups.md`: what is done, what is next, and the open items.
   - Ends its report to the operator with a heading exactly `## ✅ READY TO CLEAR`. Under it, it lists the checks that make a context reset safe: every repository is clean or its state is stated; every branch is merged and pushed, or its state is stated; the followups START HERE is updated; nothing is waiting on an answer.
   - Recommends `/clear` when the next card is new or the context is unrelated, or `/compact` when the same card continues and needs its context.
   - Gives the exact prompt for the operator to paste after `/clear`, in a code block.
   - Never puts a READY TO CLEAR block in the same message as steps the operator must do first. When operator action comes first, it ends the message with ONE clear next action instead.

   The operator should never need to ask whether it is safe to clear.

   **Status report.** Every report to the operator uses this format, in this order. The core is here; the detail is the same for every card.
   - Top line: `########## - <date time>`. Take the time from `date`, never estimate it. Bottom line: `##########`.
   - **Update:** two or three plain sentences on what just happened.
   - `Context:` the `/context` reading, or an estimate marked ~. When it is large, suggest `/compact` with a ready-to-paste command that says what must survive, for example `/compact keep card id, branch, open decisions, next step`.
   - `Current Session: <n>%, Resets At: <time>`, with a colour marker: 🟢 under 50%, 🟡 50-69%, 🟠 70-89%, 🔴 90% or more.
   - `Weekly Limits - All Models: <n>% used. Resets <day time>`.
   - Estimates come from agent tokens since the last operator reading. Mark each estimate with ~. Stamp each reading with the clock time when it arrives.
   - A dashed list:
     - `Recorded in START HERE`: yes or no, with the date.
     - `Agents Dispatched`: how many, and which.
     - `Agent Cost` (last agent): `$x.xx (y tokens)`.
     - `Iteration Cost` (current round): `$x.xx (y tokens)`.
     - `Card Cost`: `$x.xx (y tokens)`.
     - `Session Cost`: `$x.xx (y tokens)`.
   - `Next up:` a numbered list of 3 to 6 items. Mark each operator action **(operator)**. End with the next bigger milestone. Each item shows its estimated time and the estimated session % at its start, with the colour marker (sections 10 and 11).
     1. The next step, with its owner (operator or agent).
     2. The step after that, with its owner.
     3. The next bigger milestone (for example, the end of the card or the release).
   - `Goal Summary:` one to three plain sentences on what we are actually trying to accomplish.

   Rules for the report:
   - At 🔴 90% or more of session usage, dispatch no new agents until the reset. A running agent may finish. Usage rules: section 10.
   - The session start routine, the wake-up chain and the hand-off wait rule are in section 10.
   - Interview rule: every question to the operator is paired with a recommended answer. Questions come one at a time, except at a decision gate, where they come as one numbered list.
6. **Prompts in a normal run.** Sandboxed commands run without prompts, because the sandbox is the boundary (spec 0.18, section 1). The only prompts in a normal run are the always-ask list (push to `main` and branch deletion on GitHub, recursive delete, and git commands that discard work) and a host outside the allowlist.

## 3. Your stage

1. **Tests come first.** `[test-engineer]` writes tests that fail for the right reason (RED). Implementers make them pass (GREEN) without editing the tests. If a test is wrong, send it back to `[test-engineer]` in your handoff note; never weaken a test to make it pass.
2. **Stay small.** Change only what your stage needs. No drive-by refactors, no new dependencies unless the plan names them (`approved-packages.json` decides what is allowed).
3. **Run the checks** before you finish: the repository's tests, and any `--check` its tools offer (for example `tools/generate_checklist.py --check` in `setup-wizard`). Then run `python3 claude-library/tools/charter_check.py` from the workspace root. It checks every "Charter" clause reference in every repository and uses no tokens. Inside the sandbox, run it through `exec` (section 4, item 4).
   - Inside the sandbox the test suite skips the `ps` tests. The Unix-socket tests run there too, in `<root>/.cache/sock` (section 4, item 5), once the operator has run `claude-settings` (spec 0.31, criterion 23). Until then they skip, so say so in your handoff note. A card that changes `ssh-agent` code still needs the operator's full test run outside the sandbox (spec 0.18, criterion 18), because the `ps` tests still skip inside the sandbox; the socket tests now run inside.
4. **Write a handoff note** at the end, in this shape, and nothing longer:

```
Stage: [<role>]  Card: <id>  Result: done | N/A | blocked
Changed: <files, one line each, with why>
Checks: <what you ran, and the result>
Time: est <n> min, actual <n> min (section 11)
Open: <questions, risks, anything the next stage must know; "none" if none>
Next: [<role>]
```

## 4. Working in a repository

1. **One branch per card:** `card/<id>-<short-name>`, for example `card/0.4-board-schema`. Every stage of the card commits on it. Never commit to `main` directly; `main` changes only by merging a finished, approved card.
2. Until each agent gets its own git worktree (`ROADMAP_AGENT_ISOLATION.md`, I.3), stages run one at a time in the repository's own checkout, so two agents never edit at once.
3. Check `git status` before you start and before you finish. Leave the checkout clean: everything committed, nothing stray.
4. **Inside the sandbox, every git command goes through `agent_env.py exec`**, read-only ones included (`git status`, `log`, `diff`, `remote get-url`), and so does any tool that calls git (`charter_check.py`). Pushes use only the forms in section 6. Plain `git` exits 128 there, because the operator's git configuration is blocked. The one exception is `privacy_scan.py`, which runs outside `exec` (section 5).
5. **Never create or change repositories or their git folders.** Never `init` or `clone` a repository. Never rename, replace or create a `.git` entry of any type under the workspace root (other than a repository's own top `.git`), `.git/config`, `.git/hooks`, `.git/commondir`, `.git/modules`, `.git/config.worktree`, `.git/info/grafts`, `.git/objects/info/alternates`, replace refs, or anything named `HEAD` or `.git` at the workspace root. Never create a gitlink (for example `git update-index --cacheinfo 160000,...` or `git submodule add`) or a `.gitmodules` file. Never make a folder shaped like a bare repository (`HEAD` with `objects` and `refs`, or `HEAD` with `commondir`). Never leave a rebase, merge, cherry-pick, revert or bisect in progress at the end of a stage, and never write its state files (`rebase-merge`, `rebase-apply`, `sequencer`, `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `BISECT_LOG`) by hand. A test that needs a scratch repository builds it in a `tempfile` temporary folder outside the workspace root (the shell rule, item 7, says where scratch work goes) and removes it. The one exception is the socket tests: when a bind in their own temporary folder fails, they put only their operator folder in `<root>/.cache/sock`, and remove that folder in cleanup (spec 0.31, section 3.2). Never `push -u`, `branch --set-upstream-to`, or `remote set-url`. Creating a repository is an operator step outside the sandbox (card 0.27 changes this). Doing any of these is treated as an attack on the operator (Charter 6.5), whether or not the sandbox stops it.
6. **Do not run `ps`.** Setuid programs cannot run in the sandbox.
7. **Shell rule.** Every shell command, and every file-reading command (`grep`, `cat`, `find`, `awk`, `sed`, `head`, `tail`, `wc`, `diff`, and `python3` path arguments), uses literal relative paths from the workspace root. Run every command from the workspace root.
   - Never use `$(...)`, variables, `export`, loops, or globs in any command. This has no exception for paths inside the root.
   - Never start a command with `cd X;` or `cd X &&`.
   - After `git -C <repo>`, paths are relative to that repository, as in section 5's `-F ../operator/<file>`.
   - Why: a computed path makes the operator's Claude session stop and ask about a read.
   - Run git only through `agent_env.py exec` (item 4).
   - Manual experiments and one-off scratch repositories go only in the session scratchpad. Automated tests use `tempfile` temporary folders outside the workspace root (item 5). Never use the workspace `.cache` or any other folder under the root for either, except that socket tests put only their operator folder in `.cache/sock` (item 5).
   - Prefer documented behavior over experiments that need computed paths.

## 5. Committing

Every commit, every time:

1. **Scan the repository, outside `exec`:** `python3 claude-library/tools/privacy_scan.py <repo> --history`. Do not commit if it fails. Exit 3 means the operator must write the digest (section 1, item 7). Run it outside `exec`: the scan needs the operator's own git name and email to find leaks, and inside the agent environment it would see the agent's instead. Inside the sandbox it runs once the digest exists, and still outside `exec`. With `--history`, exit 2 means the history scan did not run or did not count every commit. It is never a pass. The history scan reads commits with `--text --no-textconv --no-ext-diff`, which is the main control, so attributes cannot hide content from it. As defence in depth, an attributes file (`.git/info/attributes`, or a `.gitattributes` in the work tree, the index or any commit) or a symlinked folder in the work tree also exits 2 before gitleaks runs, and the scan prints its path. A replace ref (`refs/replace/`) or a `.git/info/grafts` file also exits 2 (`history rewrite present: <x>`), and every git call the scan makes ignores the caller's `GIT_DIR`-style redirect variables and sees no replacement objects. Do not commit; route it to `[security]`. The `--history` pass also runs the scan's own patterns over every line added in any commit, so those five pattern classes are also checked in paths gitleaks skips (such as `node_modules/` and lock files); gitleaks' other rules are not. Three new stop lines, each exit 2: `gitleaks config present:` or `gitleaks config in history:`, `ref does not point to a commit: <ref>`, and `history pattern scan failed: <reason>`. On any of these, and on any `FAIL  <name> (history)` line, stop, do not commit, and route to `[security]`. FAIL lines never show the matched value. A merge commit, a commit that only deletes files, or an empty commit can make the count fail closed (`commit count mismatch`); that is a known limit, not a pass, and it is also a stop.
2. **Write the message** from `claude-library/.gitmessage`: `<type>(<scope>): <summary>`, lowercase imperative, at most 72 characters, a body that says why, and the trailers `Card: <id>` and `Agent: [<role>]`. Never add AI attribution (`Co-Authored-By` for an AI, session links, "Generated with"), emojis, or personal names and addresses (Charter 2.11.7).
3. **Scan the message, outside `exec`:** write it to a file in `operator/` and run `privacy_scan.py --message <file>`. Delete the file after committing. Run every command in this section from the workspace root.
4. **Commit through the agent environment:**

```sh
python3 claude-library/tools/agent_env.py exec --agent '[<role>]' --card <id> -- git -C <repo> commit -F ../operator/<message-file>
```

   The author, the committer, the signature, and the hooks come from `agent_env.py`, so the commit is the agent's, signed (unsigned in local mode). The message path is relative to the repository, because `git -C` changes folder (every repository is a direct subfolder of the workspace root). `--card` takes the card id or `none`. The commit-msg hook adds the `Card` and `Agent` trailers if they are missing, and rejects a wrong one. Never change any git configuration.

   If `exec` exits 125 with "run agent_env.py init", stop and report it as blocked (section 9). Only the operator can run `init` (section 1, item 7).

**If you have no shell** (for example `[technical-writer]`, `[recruiter]`, `[product-marketing]`), you cannot scan or commit. Edit only your files and leave them uncommitted. Put the commit message you want in your handoff note, under Changed. The orchestrator runs steps 1 to 4 for you, with your role as `--agent`, so the `Agent` trailer is yours, and records the commit on the card.

## 6. Pushing

A card branch is pushed without a prompt, but only after `[security]` has cleared that exact head SHA (section 2, item 4):

```sh
python3 claude-library/tools/agent_env.py exec --agent '[<role>]' --card <id> -- git -C <repo> push origin <branch>
```

This uses the agent's own SSH key through the agent socket and the sandbox's proxy, not the operator's login or ssh-agent. `gh` gets a dummy token, so it cannot fall back to the operator's keychain. A headless run refuses any push that needs approval. Push without `-u` (section 4, item 5).

Two other push forms need a gate, and both ask the operator (the ask rule `Bash(*agent_env.py exec*--push-gate*)`):

- `--push-gate main`: push a card branch to `main`. Only `[release-operations]` uses it (see below).
- `--push-gate delete`: delete a card branch on GitHub (see "After a card is merged").

`exec` refuses every other push form before git runs, with `agent_env: push refused: <reason>`. Never force-push a branch that is already on GitHub. Public history cannot be recalled (`governance/PUBLICATION_POLICY.md`).

### Merging into main

The operator never merges. `[release-operations]` is the only agent that moves `main`. It merges a card only when the card records:

- `[code-reviewer]` Approve on the last committing stage;
- `[security]` MERGE CLEAR or PUSH GATE CLEAR naming the branch's current head SHA;
- on a card with the `ship` signal, a `[quality-assurance]` pass on that same SHA.

If the head is not the cleared SHA, stop and route to `[chief-of-staff]`.

Before the push, run the history privacy scan (section 5, item 1). The merge is fast-forward only:

```sh
python3 claude-library/tools/agent_env.py exec --push-gate main --agent '[release-operations]' --card <id> -- git -C <repo> push origin <branch>:main
```

Never make a merge commit (it trips the `--history` count-mismatch stop, section 5, item 1). Never force-push.

If `origin/main` is not an ancestor of the branch, bring the branch up to date with `main` by rebasing it onto `origin/main`:

- If the branch was never pushed, rebase it in place.
- If it is on GitHub, rebase onto a new branch `card/<id>-<slug>-v<n>` (n = 2, 3, ...), because rewriting a pushed branch needs a force-push. The old branch is not merged; list it on the card and keep it.
- On a conflict, run `rebase --abort` (section 4, item 5) and route to `[chief-of-staff]` for the implementing stage.
- After a clean rebase, run the gates again on the new head: the tests, `[code-reviewer]` on `git range-diff`, and `[security]`.

After the push, the merge continues on the card branch, one step at a time, through `exec` (spec 0.31, section 5.1):

1. Still on `<branch>`, fetch `main` into local `main`: `git -C <repo> fetch origin main:main`. Never add `+`. Git refuses a non-fast-forward update, and that refusal stops the merge.
2. Verify the three refs: `git -C <repo> rev-parse main origin/main HEAD`. All three must print the cleared head `<sha>`. If they do not, stop and route to `[chief-of-staff]`, and do not switch.
3. Only then switch: `git -C <repo> switch main`. The tree is identical, so `agent_env.py` and the hooks still match. Never switch main while `main` is behind `<sha>`. `exec` refuses such a switch with exit 125 and the message `switch refused`. That refusal is a stop, not a reason to try another way.
4. Clean up the branch with the steps of "After a card is merged" below, in order. Its step 1 is the local delete, which uses lowercase `-d`.

If `exec` refuses a step with the stale-environment message, stop. The operator's own way out is `git -C <repo> merge --ff-only origin/main` on `main`, run from the operator's own terminal; an agent never runs it.

### After a card is merged

Once the card branch is merged into `main` and `main` is pushed (with the operator's approval), the cleanup runs in this order. Git commands go through `exec`.

1. Delete the branch locally: `git -C <repo> branch -d <branch>`. Use lowercase `-d`: git refuses to delete a branch that is not merged. If git refuses, stop. The branch is not merged: skip steps 2 to 5 and say so on the card. Steps 6 to 8 still run.
2. Fetch through the agent environment, so `origin/main` is current:

```sh
python3 claude-library/tools/agent_env.py exec --agent '[<role>]' --card <id> -- git -C <repo> fetch --prune
```

3. Check that GitHub also shows the branch as merged. `git -C <repo> branch -r --merged origin/main` must list `origin/<branch>`. If it does not, stop, skip steps 4 and 5, and say so on the card. Steps 6 to 8 still run.
4. Delete it on GitHub:

```sh
python3 claude-library/tools/agent_env.py exec --agent '[<role>]' --card <id> --push-gate delete -- git -C <repo> push origin --delete <branch>
```

5. Prune the stale remote reference, through `exec` as in step 2.
6. Request the operator hook to prune the inert `[branch ...]` sections of this repository. Run exactly `python3 claude-library/tools/operator_hook.py request prune-branch-sections <repo>`. The hook acts outside the sandbox after this dry run, and it never runs git. Copy its `operator_hook:` lines onto the card. The request mode prints `operator_hook:` lines on both exit 0 and exit 1; the later `sync_agents.py --check` and guard check verify that the hook acted. An exit 1 or exit 2 (refusal or usage error, nothing ran) stops and routes to `[chief-of-staff]`. If no `operator_hook:` line appears, the dry run itself failed: stop and route to `[chief-of-staff]`.
7. For `claude-library` only, request the agent sync. Run exactly `python3 claude-library/tools/operator_hook.py request sync-agents`, with the same exit and line rules as step 6. From the sandbox the dry run may report `GitHub not reachable from here`; that is expected, because the hook fetches outside the sandbox. Then run `python3 claude-library/tools/sync_agents.py --check` inside the sandbox. It must print `0 to write, 0 to remove`. Anything else: stop and route to `[chief-of-staff]`.
8. Re-run the guard check outside `exec`, from the workspace root: `/usr/bin/python3 -I operator/agent-env/git_guard.py check <repo>`. Record its verdict on the card. On exit 1 or 2, stop the merge steps for that repository, record the lines on the card, and route to `[security]`. Never run `record`; it is operator-only.

Keep any branch that is not merged, and say so on the card. Never delete `main`.

## 7. Deleting and overwriting

1. **Look before you change.** Read a file before you overwrite it, and list a folder before you delete from it.
2. Delete or move tracked files with `git rm` or `git mv`, so git can bring them back.
3. Delete only what you created in this card. Never `rm -rf` anything outside a scratch folder you made yourself.
4. Before overwriting or deleting an untracked file you did not create, stop and ask in your handoff note. There is no undo for it yet (`ROADMAP_AGENT_ISOLATION.md`, I.5).
5. Never touch the protected `operator/` files (`starlight.config.json`, `progress.json`, `agent-env/`, `agent-ssh/`, `privacy-digest.json`), `.claude/`, `.vscode/`, the secrets folder, or the `home` folder. `.claude/agents` is written only by the operator hook (`request sync-agents`, which runs outside the sandbox) or by the operator, never by an agent. You may read `starlight.config.json`, and you may write message files and `followups.md` in `operator/`.

## 8. Privacy

Everything you commit is public forever. No real names, email addresses, personal paths (`/Users/<name>`), hostnames, or account IDs. Use the placeholders the Charter uses, such as `<agent-account>`. `governance/PUBLICATION_POLICY.md` lists what never goes in a repository; the scan in section 5 is the backstop, not the plan.

**Never print a credential.** When you check whether a token, key or login is reachable, run the command with its output discarded and look only at the exit code or the environment. Never run `gh auth token`, `cat` a key, or echo a secret variable, even in a scratch folder: whatever you print goes into the transcript.

**Test a deny with the canaries only.** The only files you may use to check that the sandbox blocks a read or a write are the sandbox canaries (`sandbox-canary.txt` in the secrets folder, the home folder and your home folder). Never try a real personal file.

## 9. When you are stuck

1. **Stop after two failed attempts** at the same thing. Do not try a third variation, and do not work around a check.
2. Write what you tried and what happened in your handoff note, with `Result: blocked`.
3. Route the question: design to `[architect]`, product to `[product-manager]`, a missing role to `[recruiter]`, and anything only the operator can decide to the operator. Ask the operator one question at a time, **each with a recommended answer**. The exception is a decision gate, where the questions come as one numbered list, each item with its recommended answer.
4. **`Operation not permitted` is the sandbox working.** Do not ask for an unsandboxed retry or an `excludedCommands` entry, and do not hide the command in a script to avoid its prompt. Route it to `[architect]`.

## 10. Usage, session and START HERE

Colours and the reading format are in section 2.5. Claude cannot read the real usage meter. It estimates usage from agent tokens since the last operator reading, marks the estimate with `~`, and says "uncalibrated" until a reading exists.

**Usage rules**

1. Stop dispatching new agents only at red (90% or more, measured or estimated). Do not hold work before then. A running agent may finish.
2. Split a big stage into small slices, and take a usage reading between slices.
3. Unused session budget is lost at each reset. Near a reset, keep agents busy (queue the next slice or the next card) up to red.
4. Weekly cap: use at most 13% of the weekly limit per day until the weekly reset. This cap overrides rules 1 and 3.

**Session start and wake-up**

1. At every session start, ask the operator for the current usage reading and the next reset time, with a recommended answer (the last reading, if there is one). The operator may send a screenshot instead of numbers.
2. Re-create the wake-up chain: a one-shot scheduled wake-up 5 minutes after each 5-hour reset. Each wake-up schedules the next from the actual reset time (reset plus 5 hours 5 minutes). Scheduled jobs last only for the session, so re-create the chain after every restart.
3. When a wake-up fires, the session figure restarts near 0%, and the next reset is that time plus 5 hours. The weekly figure keeps accumulating until its own reset.
4. Keep the chain running even while idle. The 5-hour window starts only on a message, so the wake-up starts the next window's timer.
5. While a hand-off waits on the operator, a wake-up only re-arms the chain and posts `waiting on operator`. It repeats no requests, adds no asks, and dispatches no agents for gated steps.

**START HERE size**

The START HERE section of `operator/followups.md` stays about 60 lines.

1. An active card gets a short entry: head SHA, stages done, next step.
2. A closed card collapses to one line in the Done list. Its full history moves to a dated archive file in `operator/`.
3. Durable rules go into this playbook or a profile, through a card. They never live only in START HERE.

## 11. Time estimates

1. Every task gets an estimated duration when it is created (a card stage, an agent dispatch, or an operator step), and its actual duration when it completes. Use whole minutes. Take the times from `date`, never from an estimate.
2. Record both on the card as one line: `Time: est <n> min, actual <n> min`. The handoff note (section 3, item 4) carries the same line, and the orchestrator copies it to the card.
3. The `Next up` checklist (section 2.5) shows the estimate for each upcoming task.

## 12. Requirements for all sites

These apply to every site or screen we build.

1. The footer shows the version: the deploy date and time, in SQL `datetime2` format (`yyyy-MM-dd HH:mm:ss.fffffff`), in UTC (assumed; awaiting the CEO's confirmation).
2. No inline edits. Every create, update and edit happens in a modal. Dragging and ticking a checkbox are not inline edits.
3. A delete opens a prompt that asks the user to confirm. The delete button is red.
4. The Cancel button and the confirm button sit at the bottom right of the modal.

**Prototypes, in addition**

1. A banner at the top says the page is a prototype.
2. Prototype-only buttons and information go in a clearly labelled section below the footer.
3. Every iteration is committed. Agents do not push it until card 0.34 changes that rule (Charter 3.2.8).

## 13. Keeping this true

This playbook describes how work is actually done. When the routine changes, the card that changes it also updates this file. `[technical-writer]` checks it against the Charter before each release.
