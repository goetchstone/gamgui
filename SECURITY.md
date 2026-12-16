# Security Policy

## Reporting a vulnerability

Please report it **privately**, not in a public issue — a public report on a tool that holds
domain-wide admin credentials is itself a risk to everyone running it.

Use GitHub's private reporting on this repository: **Security → Report a vulnerability**
([direct link](https://github.com/goetchstone/gamgui/security/advisories/new)). If that page is not
available to you, open a public issue containing **no details** — just asking for a private channel —
and the maintainer will follow up.

Include what you did, what happened, and what you expected. A proof of concept helps enormously.
This is a small volunteer project: expect a reply in days, not hours.

## What GamGUI is, for threat-modelling purposes

GamGUI is a **local, single-operator desktop app**. It runs a FastAPI server bound to `127.0.0.1`
on a random port, gated by a per-launch token, and displays it in a native window (WKWebView on macOS, WebView2 on Windows). (Without
pywebview it can instead be opened in a normal browser — a developer fallback with a known weakness,
below; the packaged `.app` never uses it.) There is no hosted service, no multi-tenancy, and no
remote users. Nothing is sent anywhere except to Google, by the bundled `gam` binary — and, when a
signature preview renders, the image requests its HTML names (see Known limitations).

The stakes are nonetheless high, because of what the app can reach:

> `oauth2service.json` can impersonate **any user in the domain**, and `oauth2.txt` is effectively an
> administrator password. Anything that exposes those, or that causes `gam` to run a command the
> operator did not intend, is serious.

**In scope** — the adversaries this project actually defends against:

- another **local process** running as the same user, reading credentials at rest or reaching the
  loopback server (within the limits under *Known limitations*);
- **hostile or malformed data returned by Google** (display names, signatures, calendar summaries,
  event titles, group descriptions) flowing into HTML, CSV, or a `gam` argument list;
- **supply chain** — a tampered `gam` binary, a malicious dependency, or a compromised GitHub Action in CI;
- **another page in the operator's browser** reaching `127.0.0.1` (CSRF / DNS rebinding).

**Out of scope** — these are not defects here, and reports about them will be closed:

- no rate limiting, no account lockout, no password policy;
- no role-based access control or multi-user authorization (there is exactly one operator);
- no TLS on the loopback socket;
- anything requiring an attacker who *already* has root, or the ability to modify the app bundle.

## Properties the code is expected to hold

These are deliberate and load-bearing. A change that breaks one is a bug, and several have tests
guarding them:

- **Credentials live in the macOS Keychain** (on the experimental
  Windows build, DPAPI-encrypted files; see *Known limitations*). GAM's plaintext files are materialized into a `0700`
  directory (files `0600`) only for the duration of a single `gam` call, then wiped — including via
  an `atexit` hook and an owner-PID marker, so quitting mid-call does not strand them on disk; a
  quit that cancels a call in flight also kills its `gam` process.
- **`gam` is never invoked through a shell.** Every invocation is an explicit argv list; operator
  input is always a single list element and is never string-interpolated into a command.
- **The launch environment can't steer `gam`.** It inherits only an allowlisted set of variables
  (no `DYLD_*`, no `PYTHON*`); the packaged app always runs its bundled `gam`, ignoring the
  `GAMGUI_GAM_BINARY` development override; and on macOS the app and `gam` are signed with the hardened
  runtime, so dyld ignores injected `DYLD_*` variables.
- **Every mutation goes through the guard and is audited.** `guard.evaluate()` classifies risk and
  resolves the concrete affected set for a preview; for a destructive change, or any change to many
  targets, the route that applies it re-checks the posted confirmation with `guard.enforce()` before
  any write, so a POST that skips the confirm step writes nothing (a tripwire posts to every route,
  each either gated or exempt with a stated reason). By policy (`core/guard.py`) a single-target,
  low-risk change runs on one click: a delegate, a signature, an auto-reply, a calendar share. The
  Builder's export of a read to a Google Sheet runs only from its preview (the exact command with GAM's
  `todrive` options: a new Sheet in the connected admin's own Drive, shared with nobody). An account delete needs the exact address typed on
  every path; a confirm step that posts the page's form runs the values its preview held under a
  single-use token, so a form edited after the preview writes nothing; and the write is then
  appended to a local audit log — as failed and "interrupted" if quitting cut it off mid-call.
- **Only read-only commands can become runnable automatically.** The Builder promotes
  grammar-derived commands to runnable *only* when they are confidently read-only; every write must
  be hand-curated. Anything uncertain stays inert. The reads whose output is itself a secret or a
  file stay runnable and every run is audited as `sensitive_read` (the command and the target, never
  the output), as a Builder sequence step too, and so is downloading such a result as CSV
  (`sensitive_csv_export`, with the row count). A Builder sequence exported as a `gam batch` file is recorded too
  (`sequence_export`, each step's argv); that file then runs outside the app's guard and audit, and the export
  refuses a step that would write a password into it. Exactly two kinds: 2-Step Verification backup
  codes and Chrome browser enrollment tokens (`show`/`print backupcodes`, `show`/`print
  browsertokens`, named), and every read with GAM's download verb `get`, by rule — today a user's
  Drive file or Doc, their Keep note attachments, ChromeOS device files, and user and contact
  photos (`get drivefile`, `document`, `noteattachments`, `devicefile`, `photo`, `profilephoto`,
  `contactphotos`). Every other Builder read is recorded too, as `read` (the command, the domain and
  the row count, never the output), so a mailbox search or a domain-wide listing leaves a trace; reads
  stay open by design, and the reads screens make for themselves (a directory refresh, a person's
  tabs) are not recorded. Exporting any read to a Google Sheet is audited as the write it is
  (`export_to_sheet`, or `sensitive_export`), with the link GAM printed. Every
  audit record names its domain (`extra.domain`).
- **The loopback server rejects cross-origin callers and foreign hosts.** Cookies are not
  port-scoped, so a token cookie alone would let any page on another `127.0.0.1` port drive the app;
  and every request, even the health check, must carry a `Host` of `127.0.0.1:<port>` or
  `localhost:<port>`, so a DNS-rebound page can't reach it.
- **The page runs no inline script.** Every response carries a Content-Security-Policy with
  `script-src 'self'` and no `'unsafe-inline'` or `'unsafe-eval'`: the app's scripts are same-origin
  files, no template has an inline `<script>` or `on*=` handler (a test scans for them), and htmx's
  eval features are off. So markup that directory data smuggled into a page would render but not
  run. `style-src` still allows inline styles — signature HTML is styled inline, as email HTML must
  be, and its preview is a sandboxed `srcdoc` frame that inherits the page's policy — and `img-src`
  allows any `https:` image, for the logos in those signatures.
- **A student roster upload is read as hostile, and kept briefly.** On a school domain the operator can upload a SIS
  export (OneRoster 1.1 or 1.2, Clever's CSV, or one spreadsheet mapped by its columns). Only the columns a roster needs
  are ever read from a row, so the passwords some exports carry (Clever's, OneRoster 1.2's userProfiles.csv) are never
  read, and the files that hold nothing else are never unpacked. `core/roster.py` never extracts it and never treats a name inside it as a path: a member is
  matched by its base name against OneRoster's own, and a link, an encrypted member, `..`, an absolute name, a backslash,
  a NUL or nested folders refuse the package. Sizes are counted while unpacking, never taken from the archive's headers,
  and members, rows, fields and the unpacked total are all capped. What it read (names and addresses of teachers and
  students, and who is in which class) is kept by `core/roster_store.py` as one SQLite file per domain, `0600` in a
  `0700` folder under the app's data folder, for 14 days, and deleted on **Purge**. Deleting a file on an SSD doesn't
  overwrite it; FileVault (BitLocker on Windows) is what protects it at rest. GamGUI never sends it anywhere and never writes to Classroom. The change list it hands over (a ZIP the operator
  downloads) holds the same people's addresses, and the GAM files in it run outside GamGUI's guard and audit log; the page
  says so before the download.
- **A scheduled audit run keeps its last runs' tables on this computer.** An audit run (or a named report run there) given a
  schedule keeps the tables of its
  last runs, so the next run can say what changed: a count the operator picks per run (5 unless changed, at most 12), and
  no table over 50,000 rows. Those tables are the domain's own data: names and addresses, licences, shared drive members,
  classes, admins and the apps they granted, group memberships, mobile devices and Google's alerts. `core/schedules.py` keeps them per domain, each run one `0600` file in
  `0700` folders under the app's data folder (`schedules/`), never the steps' raw reads, and deletes them when the count is
  lowered, the run is no longer scheduled, on **Delete the kept runs**, or when Setup removes the domain. Runs kept for a
  report this GAM version can no longer run stay listed on Audit runs, where they can still be deleted. The run's screen
  says this beside the schedule. A schedule only says a run is due: nothing runs unattended, writes, reads something
  sensitive or exports to a Sheet. Deleting a file on an SSD doesn't overwrite it; FileVault (BitLocker on Windows) is what protects it at rest.
- **The vendored `gam` binary is checksum-pinned and verified fail-closed.** An asset with no
  committed pin is refused, not installed. `scripts/bump_gam.py` writes a new pin only after
  `gh attestation verify` shows the asset was built by GAM-team/GAM's release workflow
  (`build.yml`, from `main`, on a GitHub-hosted runner) — not by any other workflow in that repo.
- **The `.app`'s Python dependencies are hash-locked.** `scripts/build_app.sh` installs them, in a
  fresh virtualenv, only from `requirements/app.txt` with `pip install --require-hashes`: every
  file, and the build backend of the one package that ships only as source, must match a committed
  SHA-256. CI installs `requirements/dev.txt` the same way, from wheels only, and `make setup` — the
  from-source venv `make run` starts the app from — installs both locks with `--require-hashes`.
  The pip that runs these installs is itself locked (`requirements/pip.txt`).
- **The UI's CSS is built ahead of time, by a pinned tool.** `scripts/build_css.sh` runs the
  Tailwind standalone CLI only if it matches the SHA-256 committed for that platform in
  `scripts/tailwind_checksums.txt` (no pin, no run), and the unminified output is committed, so a
  change to it shows up in review. The page loads only same-origin files: that CSS, the bundled
  fonts (`static/fonts`, OFL, SHA-256s in `SHA256SUMS`), the app's own scripts and the SRI-pinned htmx.
  Nothing but `gam`'s own calls leaves the machine (`font-src 'self'`).
- **Every GitHub Action is pinned by commit SHA.** A tag can be moved to new code by whoever
  controls the action's repository, and the release-watch job holds a token that can push a branch
  and open a PR. `tests/test_workflow_safety.py` fails any `uses:` pinned by tag; Dependabot bumps
  the SHA and its version comment together.

## Known limitations

Accepted and documented rather than fixed; reports that only restate these will be closed.

- **Browser mode shares the session cookie with every other `127.0.0.1` port.** Cookies are not
  port-scoped, so while GamGUI runs in a normal browser, any other local web server that browser
  visits receives the token cookie and can then drive GamGUI from outside the browser. Browser mode is
  a developer fallback for when pywebview is not installed, and it prints a warning saying so; the
  packaged `.app` bundles pywebview and refuses to fall back. Use the native window for real work —
  its web view keeps a cookie store of its own.
- **During a `gam` call, the credentials are readable by your other processes.** The `0700`
  directory keeps other *users* out, not other processes running as you: for the length of the call,
  any same-user process can read the plaintext files. The wipe keeps that window short; it does not
  close it. The real boundary against same-user code is the Keychain item's access control, which
  asks before any other app reads the credentials at rest.
- **On Windows (experimental), any program running as you can read the credentials at rest.** They are
  DPAPI-encrypted to your Windows account (`core/secrets/dpapi.py`), which keeps out other users and a copy of the file
  on another PC, but Windows has no per-app prompt like the Keychain's. File checks there are also weaker: Windows has
  no `O_NOFOLLOW` or folder descriptors, so each name is checked for a link or junction and then opened by path
  (`core/fsys.py`), and something that swaps a link in between those two steps is followed. Both need code already
  running as you. The Windows zip is unsigned and maintained only by CI.
- **Previewing a user's current signature can tell a remote host that you looked.** The CSP keeps
  `img-src 'self' https: data:` rather than `'self'` (`gamgui/web/server.py`), and the sandboxed
  `srcdoc` frame that shows a signature read from Gmail (`_sig_current.html`) inherits it. Any
  `https:` image in that signature is fetched when the preview renders, so a tracking image learns
  the operator's network address and the time. No script runs in the frame, and no Referer is sent
  (`Referrer-Policy: no-referrer`). The Signatures screen's template preview (`_sig_preview.html`)
  is the same kind of frame and loads its images the same way. Clamping `img-src` was declined
  because Gmail accepts only public HTTPS images in a signature
  ([Hosting signature images](README.md#hosting-signature-images-logo-social-icons)). With the
  clamp, every real logo would be missing and the preview would quietly misrepresent what
  recipients see. Revisit this if the preview gains an explicit "load remote images" step, or if
  Gmail starts accepting inline images.

## Which Python a CVE report is about

GamGUI runs on exactly two interpreters, both of which it ships: the one frozen into the `.app` (the
Python that built `.venv` — python.org 3.14.x today; `scripts/build_app.sh` makes its build venv from
it) and the one inside the bundled `gam` binary (GAM-team's build; `gam version` prints it). Other
Pythons on the Mac — Apple's `/usr/bin/python3` (3.9, from the command-line tools), an older
python.org install — are never used, so a machine-wide scanner's CPython CVEs for them don't touch
GamGUI (triaged 2026-09-25: none of a 16-CVE report applied to 3.14.6 or GAM's 3.14.7). To check a
CPython CVE: `.venv/bin/python --version` and `gam version`, then the CVE's fixed versions. After a
CPython security release, rebuild `.venv` from the new python.org 3.14.x (`make setup`) and run
`make app`; GAM's own interpreter moves with a GAM bump. The Windows zip freezes the Python 3.14.x that CI's `windows-build` job
sets up, so it moves with the next CI run.

## Using it safely

- Destructive operations are guarded, but a guard cannot prove that a given GAM command does what
  you expect against *your* domain. Check
  [Live verification status](README.md#live-verification-status) and rehearse anything unproven on a
  throwaway user, event, or calendar first.
- Account deletion is reversible only within Google's ~20-day window.
- A release's download is signed with the maintainer's Developer ID and notarized by Apple; check it
  against the `.sha256` published beside it. A build of your own is signed for your own Mac (a local
  certificate or ad hoc), not notarized. The release script builds only from the tagged version's code,
  entitlements and pins, with GAM fetched afresh against its checksum.
- The Windows zip is unsigned. Check it against its `.sha256` (`certutil -hashfile <zip> SHA256`). A release's
  Windows zip is built by `.github/workflows/release.yml` from the release's tag and carries a GitHub build
  attestation. Name the workflow and the tag when you check it; `--repo` alone accepts any workflow in the repo:
  `gh attestation verify GamGUI-<version>-windows-x86_64.zip --repo goetchstone/gamgui --signer-workflow goetchstone/gamgui/.github/workflows/release.yml --source-ref refs/tags/v<version>`.
- For less damage if a machine is compromised, see [Recommended setup](README.md#recommended-setup).
- GamGUI is provided **as-is under the MIT License, with no warranty**. You are responsible for what
  you run against your own tenant.
