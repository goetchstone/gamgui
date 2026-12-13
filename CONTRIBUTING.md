# Contributing to GamGUI

Thanks for helping out. GamGUI is a local, open-source macOS GUI for managing Google Workspace via
[GAM7](https://github.com/GAM-team/GAM).

**Read [CLAUDE.md](CLAUDE.md) first.** It is addressed to an AI coding agent, but it is the shortest
route to the invariants this codebase actually enforces — the argv-only chokepoint, why every
mutation goes through the guard and the audit log, why only read-only commands may be auto-promoted
to runnable, and why a mock that is *more permissive* than real GAM is worse than no mock. Each entry
is there because something broke once. If a change of yours contradicts one of them, that is the
conversation to have in the PR.

Looking for something to pick up? [ROADMAP.md](ROADMAP.md) is the ranked backlog, and its
"Deliberate trade-offs" section explains the two things GamGUI does not do today, and why.

Taking part here is under the [code of conduct](CODE_OF_CONDUCT.md). Questions go to
[Discussions](https://github.com/goetchstone/gamgui/discussions) — [SUPPORT.md](SUPPORT.md) says what
goes where — and issues use the forms on **New issue**: a bug, a feature request, or *I tried it on a
real domain* when you've run something against a real domain (two minutes; Classroom reports are the most wanted). A pull request fills in the
template's checklist, and the `main` rulesets require CI to pass before it merges: `ci-ok` (tests on
macOS and Linux, the Windows tests and build, lint, accessibility, the GAM compatibility check, the app build,
fuzzing), CodeQL,
dependency review and the PR rules (below).

## Rules, and what enforces each

Each rule below has a home that holds it: a test or CI job fails, the `main` rulesets refuse the merge, or review
catches it. A rule enforced only by review says so. [SwiftGamGui](https://github.com/goetchstone/SwiftGamGui), the
same app in Swift, keeps the same rules where they apply to it, with its own homes.

| Rule | Enforced by |
| --- | --- |
| Every change reaches `main` through a pull request; no force-push, no deleting `main` | rulesets `main: PR gate` and `main: history` |
| A PR merges only with CI green: `ci-ok`, CodeQL (and no high alert), Dependency review, PR rules | the `main: PR gate` ruleset's required checks |
| The PR title has a type (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`…): the squash merge makes it the commit | `PR rules` (`scripts/pr_rules.py`) |
| A `fix:` adds an entry to [docs/failure-log/](docs/failure-log/) (symptom, cause, why not caught, fix, prevention) | `PR rules` |
| Every `gam` call is an argv list from a `GAMCommands` builder; an operator's value is exactly one element | `tests/test_props_argv.py`, `tests/test_command_contract.py` |
| Every write goes preview → `guard.enforce()` in its route → `_run_write` (audited); none runs on a bare POST | `tests/test_write_routes_guarded.py` |
| Only a confidently read-only command becomes runnable on its own; a write is curated by hand | `tests/test_builder.py` (the promotion boundary) |
| The mock `gam` fails the way GAM does, and every argv the suite sends is a shape GAM's grammar takes | `gam-compat` (the end-of-session argv sweep, on the pinned GAM) |
| Credentials live in the Keychain only (DPAPI files on Windows), and the per-call copy is wiped | `tests/test_vault.py`, `tests/test_dpapi_vault.py`, `tests/test_ephemeral.py`; secret scanning with push protection |
| The loopback server refuses another origin; scripts are same-origin files, never inline | `tests/test_server_security.py` |
| No `\| tojson` inside a double-quoted HTML attribute | `tests/test_template_safety.py` |
| A read that failed or stopped short is never an answer ("none", "not found") | review, and a test on the failing exit for any read that drives a decision |
| A screen is usable by keyboard and screen reader, and text reads at WCAG AA | `a11y` (axe-core ratchet), `tests/test_contrast.py` |
| Coverage stays at or above the floor in `pyproject.toml` | the coverage leg of `test` |
| Dependencies are hash-locked, and `pyproject.toml` and the locks agree | `tests/test_locks.py`, Dependency review |
| Docs follow code: the guide maps each screen, and the catalog counts are true | `tests/test_guide.py`, `tests/test_polish.py` |
| A write isn't called working until it has run on a real domain | the README's live verification table, and review |
| Nothing private in an issue or PR: no credentials, real domains or real people | the forms' required checkbox, secret scanning, review |

The invariants behind these, and the incidents that made them, are in [CLAUDE.md](CLAUDE.md). A rule that strains is
recorded in [docs/RULE-FEEDBACK.md](docs/RULE-FEEDBACK.md), and changed by a PR of its own.

**A good first contribution:** run something on a real domain and send the [I tried it
form](https://github.com/goetchstone/gamgui/issues/new?template=live_verification.yml) (it moves the README's live
table), an issue labelled [good first issue](https://github.com/goetchstone/gamgui/labels/good%20first%20issue), a
gap in the [user guide](docs/guide.md), or an accessibility fix (`make a11y`).

## Quick start

You need **Python 3.10+** (`pyproject.toml` sets `requires-python = ">=3.10"`). macOS's own
`/usr/bin/python3` is 3.9 and cannot install this project, so `make setup` auto-picks the newest
`python3.1x` on your PATH; pin it with `make setup PYTHON=python3.13` if you'd rather choose. If
nothing suitable is installed, `make setup` says so and stops instead of building a broken venv.

```bash
git clone <your-fork-url> && cd gamgui
make setup        # creates .venv (Python 3.10+), installs the hash-locked dev + native-window deps
make gam          # vendors the GAM7 binary into gamgui/resources/gam7 (needs network)
make test         # runs the offline test suite
make test-fast    # the same suite across every core: about 1.5 min instead of 5, for use while editing
make run          # launches the app
```

`make help` lists every target.

You do **not** need the GAM binary or any Google credentials to run the tests — the suite drives a
mock `gam` (`tests/fixtures/mock_gam.sh`) and an in-memory Keychain, so it is fully offline and runs
in CI on macOS and Linux. On Windows the mock can't run (it's a shell script), so CI runs the Windows-specific tests
there; `pytest --windows-fs` runs the same Windows code paths on a Mac.

To look at a screen without a tenant, `.venv/bin/python scripts/preview_mock.py` serves the app at
<http://127.0.0.1:8766/?token=t> on the same mock `gam`, an in-memory Keychain and made-up
`example.com` data (a few users and groups, an onboarding role, a small calendar index); its state
lives in a temp dir that is deleted when it stops. A write there only proves the mock accepted it.

**Trying Classroom without a school domain.** The same preview has the Classroom screens with made-up classes. On
**Classroom → Plan an import**, upload the sample Clever export in `tests/fixtures/roster/clever/` (all five CSVs), or
a small spreadsheet of your own: one row per person in a class, with a class ID, class name, email and role column.
Never use a real district's export outside your own Mac. If you do run it on a real school domain, the
[I tried it form](https://github.com/goetchstone/gamgui/issues/new?template=live_verification.yml) is the most useful
thing you can send: your SIS, its export format, the header row (column names only) and what the screen said.

**Working with Claude Code (or another agent).** The repo carries what the maintainer's own agent sessions use:
[CLAUDE.md](CLAUDE.md) (the invariants, loaded every session), the area runbooks in [docs/domains/](docs/domains/README.md),
the skills in [.claude/skills/](.claude/skills) (`start-session`, `pre-commit`, `post-failure`, `live-verify`,
`add-builder-command`, `end-of-session`, `improve-rules`), and two agents in [.claude/agents/](.claude/agents)
(`gam-command-author`, `gam-command-reviewer`). [docs/FRAMEWORK.md](docs/FRAMEWORK.md) explains how they fit together.
The maintainer's local hooks are not published; the rules they enforce are in CLAUDE.md, and the one that matters
most for you is never to run `gam` from a shell or read the Keychain from an agent.

## Project layout

```
gamgui/core/        # engine: GAM runner, parser, command builders, secrets, guard, audit, connectors
gamgui/web/         # FastAPI app + Jinja/HTMX templates (the UI) + static/*.js (its scripts)
gamgui/app.py       # entry point: pywebview window wrapping the local server
gamgui/resources/   # vendored GAM7 binary (fetched, not committed)
tests/              # offline test suite + fixtures (incl. the mock gam)
requirements/       # hash-locked dependencies: *.in (inputs) -> *.txt (make lock)
scripts/            # fetch_gam.sh (vendor GAM7 + grammar), gam_checksums.txt (SHA-256 pins),
                    # build_command_catalog.py (regenerate the browse catalog after a GAM bump),
                    # build_app.sh (PyInstaller .app), check_app.py (smoke-check a built .app),
                    # acceptance.py (read-only live check),
                    # vendor_assets.sh (vendor htmx), build_css.sh + tailwind_checksums.txt
                    # (make css: build the UI's Tailwind CSS with the pinned CLI),
                    # preview_mock.py (the UI on the mock gam, for looking at a screen)
```

## Conventions

- Target **Python 3.10+**, matching `requires-python` in `pyproject.toml` (`from __future__ import
  annotations`; no 3.11+ runtime-only syntax — CI's floor job is 3.10).
- All `gam` invocations are built in `gamgui/core/gam/commands.py` as **arg lists** (never shell
  strings) — keep it that way; it's the injection-safety boundary, and the arg-shape tests pin it.
- Mutations go through the destructive-op guard and the audit log.
- No inline JavaScript in a template — no `<script>` body, no `onclick=`-style attribute: the
  Content-Security-Policy allows only same-origin script files, so it wouldn't run. Give the element
  a `data-action` and its handler in `gamgui/web/static/` (see `app.js`).
- Add or update tests for any change; keep `pytest` green. Code that takes outside input — a GAM
  output, an uploaded CSV, an operator's free text — also gets a property in `tests/test_props_*.py`:
  a module-level `@given` function with no fixtures, so CI's fuzz job (Atheris, `fuzz/`) drives it too.
- Tests never touch the operator's own data. `tests/conftest.py` sets each test's HOME to its
  `tmp_path` and fails any test that opens anything under the real `~/Library/Application
  Support/GamGUI` or `~/.gam`. A web fixture still hands its stores (`RunbookStore`, `SignatureStore`,
  `AuditLog`, `CalendarIndex`) explicit `tmp_path` paths, so a test reads only what it seeded.
- A change an admin would notice — a screen's steps, a label, what a write does — updates the user
  guide, [`docs/guide.md`](docs/guide.md), in the same commit.

## Coding standards

Write like the surrounding code — a reviewer shouldn't be able to tell which lines were generated.

- **KISS.** The smallest change that does the job. No speculative abstraction, no config knobs nobody
  asked for, no dead code. Delete more than you add when you can.
- **Comments explain *why*, not *what*** — one line above a non-obvious block, skip the obvious. No
  banner art, no restating the code in prose, no "Step 1/Step 2" narration.
- **Names carry the meaning** so comments stay sparse. Match the existing naming and file layout.
- **No AI tells:** no "Note that…"/"It's worth noting", no "robust/seamless/leverage", no emoji in
  code, no comments that hedge or apologize. Terse and factual.
- **Reuse before adding** — look for an existing helper (`guard.evaluate`, `_run_write`,
  `parse_records`, the `BatchJob` runner, the catalog) before writing one.
- **Errors surface, never crash** — map a failure to a friendly message and return an error partial,
  never a 500 or a silent success.

## Adding a Builder command

Every *write* the Builder (`/builder`) can run is curated by hand. Full recipe + safety invariants in
[`docs/builder-commands.md`](docs/builder-commands.md). In short: verify the syntax against the
vendored `GamCommands.txt`; add the arg-list builder to `core/gam/commands.py` (+ an arg-shape test;
the grammar contract checks every builder by itself); add a `CatalogCommand` with typed slots and an
authoritative `RiskLevel` to `core/catalog/catalog.py`; add a web test; give the mock gam a strict
handler for it. Two rules hold everywhere: a slot value is always exactly one argv element (never
shell-spliced, never f-stringed into a token), and only `buildable=True` commands run. Anything
that can write must be hand-curated in `GAMCommands` — the generic grammar-derived builder in
`core/catalog/readbuilder.py`, which does assemble argv from the vendored grammar line, is attached
only to commands confidently classified `RiskLevel.READ_ONLY`.

## Dependencies

`pyproject.toml` holds the flexible ranges; only `make setup-latest` installs from them (newest
allowed, no hash checks — for trying a dependency before locking it). What CI runs, what `make setup`
installs and what the `.app` ships are hash-locked instead: `requirements/dev.txt` (the runtime
dependencies plus the test and lint tools, and the hatchling that builds the project), and
`requirements/app.txt` (the runtime dependencies plus pywebview and PyInstaller), each compiled from
the `.in` file beside it and installed with `pip install --require-hashes`. `requirements/pip.txt`
locks the pip that `make setup` and `make app` install first: they pass pip's `--build-constraint`
(pip 25.3+, so pywebview's source-only `proxy-tools` is built by the locked setuptools), and Python
3.10–3.12 bundle an older pip. `make setup` installs dev and app together in one resolve (the two
locks must agree on every shared pin — `tests/test_locks.py` checks), then the project with
`--no-deps --no-build-isolation`. To add, remove or re-range a dependency:

1. edit `pyproject.toml` **and** the matching `requirements/*.in` — `tests/test_locks.py` fails on
   either one alone;
2. run `make lock` (it uses the uv pinned in the dev extra; it keeps every other pin, and
   `make lock ARGS=--upgrade` refreshes them all);
3. commit the `.in` and `.txt` together.

The locks are made with `uv pip compile --universal` rather than pip-tools because one file then
installs on Linux, macOS and Windows across Python 3.10–3.14 (`pip-compile` locks for the interpreter it runs
on, and would need a file per CI job). `pip install --require-hashes -r requirements/dev.txt` in a
fresh venv gives you exactly CI's environment. Dependabot keeps the locks current through its `uv`
ecosystem, which regenerates them with the same flags.

## Before opening a PR

```bash
make test
make lint
make cov     # optional: the suite under CI's coverage gate
make a11y    # after a template change: the accessibility ratchet (needs Google Chrome)
```

`make lint` runs [ruff](https://docs.astral.sh/ruff/) with the rule set in `pyproject.toml`: checks
that catch bugs (pyflakes, pycodestyle errors, bugbear, blocking calls in `async` code), not style.
Ruff's formatter is not adopted — it would rewrite most files — so match the surrounding layout by
hand. A `# noqa: CODE` carries its reason after it.

It then runs [mypy](https://mypy.readthedocs.io/) over `gamgui/core` and `gamgui/web` (settings in
`pyproject.toml`'s `[tool.mypy]`). The bar is non-strict for now: the bodies of unannotated
functions are checked, but annotations aren't required yet. When mypy can't follow code that is
correct, restructure it so the type is visible (bind the value to a local before narrowing it, as a
lambda doesn't keep an `is None` check) before reaching for a narrow `# type: ignore[code]` with its
reason after it — `warn_unused_ignores` fails one that stops being needed. Only the optional
`abapit` backend is exempt from missing stubs; a new dependency without types fails the check.

Last, it checks that `gamgui/web/static/app.css` is current. The UI's Tailwind CSS is built ahead
of time from the class names in the templates (and any static JS or Python that holds them): after
adding a class, run `make css` and commit `app.css` with the template. The first run downloads the
pinned Tailwind CLI (checksum-verified, like the GAM binary) into `build/`. Write each class name
in full — one assembled from pieces (`'bg-' + tone`) isn't found, so it isn't styled. Text takes a
colour that reads at WCAG AA: `text-brand-grayink` for muted text, never `text-brand-gray` (the light
gray is for borders), and no `/70`-style opacity on text. `tests/test_contrast.py` reads every text
colour and white-label fill out of `app.css` and fails one under 4.5:1 on paper or white.

CI runs the lint once, and the suite on Ubuntu and macOS across Python 3.10, 3.12 and 3.14, each
installed from `requirements/dev.txt`. The macOS 3.14 run also measures line coverage and fails
below `fail_under` in `pyproject.toml` (90%; the suite covered 90.5% when the gate went in) — `make
cov` runs the same check locally. Raise the floor as tests land; don't lower it to get a PR green.
On top of that there's a macOS `gam-compat` job that vendors the *pinned* GAM7 and runs the whole
suite against the real command reference — the command contract, and the end-of-session sweep that
every argv the suite sent the mock `gam` is a shape the grammar vouches for (a test that sends a
malformed one on purpose marks itself `@pytest.mark.hand_built_argv`) — plus a non-blocking
`gam-latest-preview` job that runs the token contract against the *newest* GAM7 as an early warning
that a command we use was renamed or removed. An `app` job builds `dist/GamGUI.app` exactly as `make
app` does (ad-hoc signed — the runner has no identity) and runs `scripts/check_app.py` on it: the
signature and hardened runtime, the frozen modules, the bundled data files and a `gam version` from
the bundle. Run the same check after a local `make app` when you change `gamgui.spec`, the app lock
or the signing scripts. An `a11y` job runs `make a11y`'s check on macOS:
[axe-core](https://github.com/dequelabs/axe-core) (vendored in `tests/a11y/`) over every main screen
of the mock-backed app in headless Chrome, failing on a serious or critical violation
`tests/a11y/baseline.json` doesn't already list — and on a count that dropped, so rewrite the
baseline (`A11Y_UPDATE_BASELINE=1 .venv/bin/python -m pytest -m a11y`) in the commit that fixes one.
The baseline only shrinks; it is empty now. The same job works the tab strips, the confirm panels,
the Groups board's add and remove and the jobs tray with the keyboard alone, fails a Tab stop with no focus ring,
and runs an offboarding to check that a polled panel speaks through one stable live region. The
default run reads every template: a form field needs an accessible name, a confirm panel's
`data-focus` heading a `tabindex="-1"`, and a polled job panel one `data-announce` line and a word
behind each ✓/✗ (`templates/_job_live.html`).
