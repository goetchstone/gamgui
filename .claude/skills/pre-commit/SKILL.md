---
name: pre-commit
description: The checklist to apply before a `git commit` in GamGUI — catches the failure classes this repo keeps hitting (the mock lying, a mutation slipping the chokepoint, a secret reaching the log, a stale catalog). The pre-commit hook injects the items relevant to your changed files automatically; read this file for the full list.
---

# Pre-commit checklist

Not every item every time — act on the ones your diff touches. Each failure
class below has bitten this repo before. See
[FRAMEWORK.md](../../../docs/FRAMEWORK.md) for how this skill (soft) relates to
the hook (hard) and the drift-guard/mock-lies tests (tripwire).

## Always

1. **The offline suite is green and lint is clean.** `.venv/bin/python -m pytest -q`
   and `make lint` (ruff + mypy). A red or unrun suite is not committable. (`make
   setup` first if there's no `.venv`.)
2. **Read before you wrote.** You opened the file/function you changed rather
   than editing from memory. Verify claims against the code, not against a doc
   or a recollection.
3. **Docs follow code in the same commit.** Touched a domain? Update its
   [docs/domains](../../../docs/domains) runbook in this commit. Fixed a
   regression? Add a [failure-log](../../../docs/failure-log/) entry — the
   pre-commit hook hard-blocks a `fix:`/`fix(` commit that skipped it (bypass
   with `no-failure-log:` in the body for a non-regression fix). See
   [post-failure](../post-failure/SKILL.md). Closed an item of a
   `docs/plans` plan? Update its **Status** on disk (plans are local, never staged) —
   sessions trust that line and skip what it marks applied (a plan once read
   "NOT STARTED" after thirty of its items had landed).

## If your diff touches GAM

4. **argv-only (invariant 1).** Every `gam` call is a `GAMCommands` static
   builder returning a list; every operator-supplied value is exactly one list
   element, never interpolated into a string.
5. **Every mutation goes through the chokepoint (invariant 2).** New writes go
   `GAMCommands` → `ChangePreview` → `guard.enforce()` in the apply route, on the
   changes the preview held → `_run_write(...)` in `gam_connector.py`. A new
   POST route goes in `tests/test_write_routes_guarded.py` (GATED, or exempt
   with its reason). There is no second write path. A secret in the argv
   (a password) is redacted before audit via `_run_write(audit_argv=...)`.
6. **The mock lies.** If you touched `tests/fixtures/mock_gam.sh`, it must
   **fail the way real GAM fails** — a mock more permissive than GAM turns a
   live break into a green test. Check every command/flag against the vendored
   grammar `gamgui/resources/gam7/GamCommands.txt`, not memory. Passing tests
   do **not** mean a GAM write works — say so if it's unproven on a tenant.
   The same holds for any fake you touched (the in-memory Keychain, a fake
   keyring, TestClient standing in for the app window): it must refuse what
   the real one refuses.
7. **Keep the drift guards true.** New builder → the grammar contract in
   `tests/test_command_contract.py` covers it; a validated argument goes in `ENUM_ARGS`. Bumped GAM → regen
   `command_catalog.json` (`scripts/build_command_catalog.py`) and keep the
   catalog counts in CLAUDE.md accurate. Only confidently READ_ONLY commands
   may auto-promote to runnable (invariant 3) — adding write coverage is
   deliberate curation.
16. **A failed read is not an answer (invariant 10).** For any read whose
   result drives a decision (a preview, an offboarding warning, a delete, a
   "none" on screen), a test covers each failing and partial exit: a non-zero
   exit, a warning exit with and without its table, a refused scope. Each one
   shows as unknown and never as none, not found or proceed. These tests land
   in the PR that adds the read, not in the fix after it misleads someone. In
   the mock, a platform-dependent `x=$(cmd)` that is meant to fail needs
   `|| true`, because dash exits on it under `set -e`.
17. **An address that isn't found is not "no account".** A compare keyed on
   addresses (a roster against Classroom, a list against the directory) reads
   "not under this address" as unknown until every address the account answers
   to (its primary and its aliases, alias-domain ones included) has been
   checked. Only then is it "no account", and only then may it plan a removal.

## If your diff touches secrets, the web layer, or anything polled

8. **Secrets stay in the Keychain (invariant 4).** Nothing plaintext persisted
   anywhere but the ephemeral `0700`/`0600` GAMCFGDIR that gets wiped. The
   credentials-import bound stays inode-based (invariant 5) — not a string
   compare.
9. **No `| tojson` in a double-quoted HTML attribute (invariant 8).** Google
   directory data goes in an autoescaped `data-*` attribute read via
   `el.dataset.*`. The loopback server still rejects cross-origin (invariant 6).
10. **Bound anything polled (invariant 9).** Live progress feeds keep a fixed
    rolling window and cap retained failure lists.

## Before the PR

Model review is the step between the checklist and CI. Scale it to the stakes (CLAUDE.md, "Working
here economically"):

12. **`/code-review medium`** on every PR's diff. Use **`high`** when it touches `core/secrets/`,
    `core/setup.py`, `core/audit.py`, `core/gam/runner.py`, `core/guard.py`, `web/server.py` or a
    write route.
13. **`/security-review`** when the diff touches those same paths, or anything that parses operator
    or Google-supplied input.
14. **The `gam-command-reviewer` agent** when it touches `core/gam/commands.py`, `core/connectors/`,
    `core/catalog/` or the Builder routes.
15. **Fix what's real; feed the loop.** A finding an invariant *should* have stopped is evidence: one
    entry in [RULE-FEEDBACK.md](../../../docs/RULE-FEEDBACK.md) ("only if enforced differently" is
    the valuable answer). Multi-agent scans (`claude-security`, `review-council`) are release-time,
    not per PR.

## Scope

11. **macOS first; Windows is experimental** — keep platform specifics in the
    shell, `core/fsys.py` (file calls) or the vault backend (secrets), not in
    `core/` callers. Don't pitch Windows; don't build Linux. Never run a real-tenant mutation without explicit
    per-action permission; verify destructive commands on a throwaway first.
