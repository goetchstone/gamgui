# Rule feedback ledger

Low-friction notes on how [CLAUDE.md](../CLAUDE.md)'s invariants performed in
practice. Appending costs one entry and commits to nothing — that low friction
is what keeps signal flowing. **Sessions append here; they do not edit
CLAUDE.md.** The [improve-rules](../.claude/skills/improve-rules/SKILL.md)
observer pass reads this pile later, *with distance*, and proposes at most one
focused constitutional edit as a PR. See [FRAMEWORK.md](FRAMEWORK.md) §3.

When to add an entry: an invariant almost let something through, was in the
wrong enforcement layer (a rule said it but nothing enforced it where it broke),
was worded loosely enough to permit a bad reading, or a failure hit a shape no
invariant covers at all.

**Format** — newest first:

```
## <date> — <one-line title>
- **What happened:** <the incident / near-miss; link commit/PR/failure-log entry>
- **Invariant in force:** <#N and its name, or "none — new shape">
- **Why it didn't hold:** <wrong layer / weak wording / not covered / not a rules problem>
- **Would a rule have caught it?** <no / only if enforced differently / yes but unworded>
  — the "no" and "only if enforced differently" answers are the valuable ones.
- **Enforcement home if changed:** <skill (soft) / hook (hard) / tripwire test (backstop)>
```

The most valuable entries are the ones that answer *"only if enforced
differently"* — the invariant already exists and is simply living in the wrong
layer. Moving it (skill → hook → tripwire) is a no-text-change fix.

---

## 2026-11-25 — GAM's exit code is the last warning's, and the mock gave the first
- **What happened:** roadmap 4.8's folder count took exit 60 as "an empty folder". In GAM 7.52.05, printFileList gives a folder
  it can't find a warning (50) and then, having printed no row, sets 60 over it (setSysExitRC is a plain assignment). So a
  mistyped folder ID would have previewed as "holds no files". The mock exited 50 for the not-found case, so the test of the
  failed read passed. Adversarial review with GAM's source caught it before the commit, along with a copy that brought trashed
  files back live and a mock copy that hid GAM's NOT_SELECTED exit 51.
- **Invariant in force:** 10, and "the mock lies".
- **Why it didn't hold:** known mode, wrong layer. The mock's exits are written from one warning's code, not from the order
  GAM sets them, and nothing checks that a read's "no row" exit can't also follow a failure.
- **Would a rule have caught it?** Only if enforced differently: a read whose "none" is an exit code must have a row that proves
  it read the thing (here `showparent`), or must tell "none" from "failed" another way.
- **Enforcement home if changed:** skill (`pre-commit`, for a read that takes exit 60 as an answer).

## 2026-11-25 — A panel loaded inside a form swapped its answer into the form's target
- **What happened:** the orphan check (roadmap 4.7) loads on its own (`hx-trigger="load"`) inside Close Out's picks form and
  the delete's confirm form. htmx inherits `hx-target`, so its warning landed in Close Out's confirm box, and in the delete
  form it would have replaced the form itself. Every offline test passed: TestClient renders HTML, it doesn't run htmx. Seen
  in the mock preview before commit. Naming `hx-target` and `hx-disabled-elt="this"` on it then left `htmx-request` on the
  panel, which only CI's a11y run (real htmx in headless Chrome) caught; the panel moved outside the form.
- **Invariant in force:** none numbered. The existing tripwire held `hx-disabled-elt` inheritance only.
- **Why it didn't hold:** not a rules problem so much as a missing tripwire for a known htmx behaviour.
- **Would a rule have caught it?** A tripwire does: `test_an_htmx_control_inside_a_targeted_form_names_its_own_target`
  (added, shown failing without the fix).
- **Enforcement home if changed:** tripwire (added); nothing for CLAUDE.md.

## 2026-11-24 — A new way to cut an account off slipped the shape list; a shared read still took "no table" as "none"
- **What happened:** Close Out (roadmap 4.5), before merge. An adversarial workflow showed, by running code, that archiving and
  removing an admin role ran on the admin GamGUI signs in as when the token named it by an old address or not at all: the route
  compared addresses, and `cut_off_account` knew delete, suspend, password and sign-out, not `archived`. It also showed
  `incomplete_transfers_for` reading output without its `id` title, and a row with no status, as "nothing pending". Both fixed
  in the PR; `/code-review` and `/security-review` had passed them.
- **Invariant in force:** 10 for the transfer read; the cut-off refusal (no number, `GAMConnector.cut_off_refusal`) for the admin.
- **Why it didn't hold:** wrong layer. The cut-off list is matched by shape, so a new write that signs an account out is
  safe only if someone remembers to add its shape; nothing asks. The transfer read predates `_rows_from_titles`.
- **Would a rule have caught it?** Only if enforced differently: a tripwire that every builder writing `update user` with an
  attribute that stops sign-in (`suspended`, `archived`, `password`) is in `cut_off_account`, and one that every per-user
  `print` read the app makes goes through `_rows_from_titles` or says why not.
- **Enforcement home if changed:** tripwire test (beside `test_write_routes_guarded.py`).

## 2026-11-21 — Invariant #3's text no longer matches the read export it describes
- **What happened:** plan F4 (#174) made a read's export to a Google Sheet a curated write run only from its own preview
  (the read's argv plus `todrive tdtitle <t> tdnobrowser true tdnoemail true`, a single-use token, `guard.enforce` with
  the confirm step, then `_run_write`), always in the connected admin's own Drive (no `tduser`). #3 still says the export
  goes "in a named user's Drive, one click", and cites `test_a_read_s_export_is_the_one_write_a_bare_post_can_make`, which
  #174 renamed to `test_a_read_s_export_runs_only_from_its_preview` (a bare POST can no longer make it). #174 first
  edited #3's text directly; that was reverted, since sessions don't reword the numbered invariants.
- **Invariant in force:** #3 (only read-only commands may become runnable automatically) and #2 (the chokepoint).
- **Why it didn't hold:** not a broken guard: the code moved under the text. Three facts in #3 are now stale: the test
  it names, "one click" (now: run only from its preview), and "a named user's Drive" (now: the connected admin's Drive,
  shared with nobody). `tests/test_polish.py::test_runbooks_name_only_tests_that_exist` checks the runbooks' test names,
  not CLAUDE.md's, so nothing failed on the stale name.
- **Would a rule have caught it?** only if enforced differently: a tripwire that CLAUDE.md names only tests that exist
  would have failed #174 until the ledger entry was written.
- **Enforcement home if changed:** CLAUDE.md wording for #3 (the three facts above); optionally widen
  `test_runbooks_name_only_tests_that_exist` to CLAUDE.md (tripwire).

## 2026-11-18 — improve-rules pass: the window held; the overdue #3 wording goes in
- **What happened:** the observer pass over the window since 2026-11-14: no fix or revert commits on main, the ledger
  entries since then, and the four invariant-10 bugs found on 2026-11-18 by the swallowed-read ratchet (in review as
  #140 and #142-#144, failure-log 2026-11-18). Of them: the 2026-11-12 and 2026-11-15 grammar entries held and now
  have their tripwires (not a rules problem); the alias entry's home is pre-commit item 17 and the CodeQL entry's is
  `tests/test_route_error_text.py` (known mode, wrong layer: moved, no text change); the four invariant-10 bugs all
  predate #10 and are the same known mode, now held by `tests/test_swallowed_reads.py` (no text change); the
  2026-11-18 ledger-loop entry asks for a hook (local, no text change).
- **Invariant in force:** #3, for the one edit: the 2026-10-02 entry, named "next" by two passes.
- **Why it didn't hold:** weak wording. Nothing in the window outranked it.
- **Would a rule have caught it?** Yes, worded precisely. Demonstrated: with the Builder's export served before its
  read-only check, the new tripwire fails (the connector's own refusal raises); restored, it passes.
- **Enforcement home if changed:** CLAUDE.md #3 text, backed by the tripwire case in `test_write_routes_guarded.py`.

## 2026-11-18 — A ledger entry that asks for a tripwire is not a tripwire
- **What happened:** a light review of the repo at `ba5a717`. The code and the docs' claims held. What didn't: the
  2026-11-12 entry's tripwire for exception text in a route's answer was never built (about 59 sites in
  `web/routes/` still format the caught exception), the 2026-10-02 entry on #3's wording has been "next candidate"
  through two passes, and two entries name the `pre-commit` skill as their home without a line there to show for it.
- **Invariant in force:** none numbered. The loop itself (FRAMEWORK.md §3).
- **Why it didn't hold:** wrong layer. An entry's "Enforcement home" line records an intent; nothing checks that the
  test, hook or skill line it names was ever written, so an entry can sit open and read as handled.
- **Would a rule have caught it?** Only if enforced differently: the session-start nudge counts open entries, but not
  how long each has been open, nor whether its named home exists.
- **Enforcement home if changed:** hook (the nudge names any entry open past one observer pass). The backlog itself
  is a plan the operator keeps locally (not in the repo).

## 2026-11-15 — Joining continuation lines exposed the read builder's guesses about groups
- **What happened:** the parser now joins each entry's continuation lines (the follow-up the 2026-11-14 entry asked
  for). Before the read builder was fixed with it, the join would have handed 127 promoted reads a bogus required slot:
  `(addcsvdata <FieldName> <String>)*` kept `<FieldName>` without its keyword, an unbalanced `]` in GAM's grammar
  turned later optional groups required, and `show contacts` would have demanded a value for an all-optional
  `<PeoplePrintShowUserContactSelection>`. None could write: each was a read verb with operator values as single argv
  elements. Promotion itself did not change (verb and risk stay first-line).
- **Invariant in force:** #3. It held: the gate is the verb, and nothing on a continuation line classifies an entry.
- **Why it didn't hold:** it held for safety; correctness of a promoted read's argv rests on grammar heuristics no
  invariant names, and first-line parsing had hidden how many of them were wrong.
- **Would a rule have caught it?** A diff of every promoted read's argv before and after did. The general write-word
  tripwire the 2026-11-12 entry asked for now exists over the built argv
  (`test_no_promoted_read_emits_a_write_keyword`).
- **Enforcement home if changed:** tripwire test (done); the catalog-builder runbook carries the parsing rules.

## 2026-11-14 — The self-update tripwire went blind when GAM reflowed one grammar entry
- **What happened:** GAM 7.52.02 added `install <Path>` and `update path <Path>` to the `version` command and moved its
  options onto continuation lines. `parse_grammar` reads only an entry's first line (true of 691 of 1052 entries, and
  undocumented until now), so the catalog's `version` line lost its options and
  `test_runnable_gam_version_can_never_self_update`'s "does this guard anything" assertion failed on the bump (#131).
  The runnable form stayed exactly the bare command, so nothing unsafe could run.
- **Invariant in force:** #3 and #7, through the 2026-11-12 entry's line-specific tripwire.
- **Why it didn't hold:** it held: the tripwire failed loudly, as designed. What it exposed is that the catalog's
  `raw_syntax` is a first-line view, so a check that reads `raw_syntax` for write keywords sees only part of an entry.
- **Would a rule have caught it?** The tripwire did. The general scan the 2026-11-12 entry asks for (every promoted
  line's write words, on each bump) must read whole entries from the grammar, not `raw_syntax`.
- **Enforcement home if changed:** tripwire test, reading the vendored grammar (now
  `test_gam_version_still_offers_the_self_update_the_catalog_must_never_run`). Joining continuation lines in the parser
  is a separate change: it alters what auto-promotes (#3) and needs its own review.

## 2026-11-14 — "Not under this address" read as "no account", and drove a removal
- **What happened:** the roster planner compared SIS addresses with Classroom's primaries as strings, so a SIS alias read as
  "no account" and its own account was planned out of the class it owned (failure-log 2026-11-14). Found by the
  SwiftGamGui port's review.
- **Invariant in force:** #10 (a read that failed or stopped short is never an answer).
- **Why it didn't hold:** weak wording. The read succeeded; it just answered a narrower question (which primaries exist)
  than the one asked of it (is this person an account), and #10 reads as being about errors and short reads.
- **Would a rule have caught it?** Yes but unworded: an identity lookup answers "unknown" until every address an account
  can have (aliases, alias-domain addresses) was checked.
- **Enforcement home if changed:** skill (`pre-commit`, for a compare keyed on addresses).
- **Resolved (2026-11-18):** pre-commit item 17 (a compare keyed on addresses reads "not under this address" as
  unknown until the primary and every alias were checked).

## 2026-11-14 — improve-rules pass: a failed read kept standing as the answer
- **What happened:** the observer pass over the window since 2026-10-16: 19 fix commits (add6308 to
  3618971 and 5ba5c31), the failure-log entries since then, the ledger entries below, and failed CI runs.
  Of 32 pieces of evidence, 14 were not a rules problem, 8 were known modes in the wrong layer (mostly
  mock lies, each fix landing its own tripwire), 6 were weak wording and 4 were new. One shape recurred
  with no invariant behind it: a read that failed or stopped short treated as a definite negative that
  drives a decision. 7c06ccf (an exit-56 warning, so a leaver "owns no classes"), fc39ac3 (the same read
  with no table, two days later), ad2f183 (any failed group lookup read as "a person"), e395b6e (any
  sqlite3 error read as corrupt, and the roster deleted), a85f435 (a claim-less token took the fail-open
  branch), and the 2026-11-06 entry below.
- **Invariant in force:** none numbered. The 2026-11-06 entry already named it.
- **Why it didn't hold:** not covered. Each fix closed its own read, and the next feature's read
  repeated the shape.
- **Would a rule have caught it?** Yes, if each read that drives a decision were tested on its failing
  and partial exits. Proposed as invariant 10, with pre-commit item 16 as its home. Demonstrated: with
  fc39ac3's change to `gam_connector.py` reverted, `test_unknown_owners_with_no_table_never_read_as_owning_none`
  fails; restored, `tests/test_classroom_reads.py` passes (39).
- **Enforcement home if changed:** CLAUDE.md text and the pre-commit skill (soft), backed by the
  per-read tripwires each fix added. No generic test: no mechanical scan can tell which "none" is a
  decision.
- **Not a rules problem (recorded, no change):** the roster store fixes (57f2d82, e395b6e's folder
  swap, f148c6c) and 3b6d8f5 were ordinary state and path bugs, caught by adversarial review before any
  live use, as CLAUDE.md already prescribes for path handling. 5ba5c31 (the mock's date check exiting
  silently under dash) was caught by the Ubuntu CI tripwire as designed; its lesson went into pre-commit
  item 16. Eleven red CI runs were macOS runners never acquired, which `ci-ok` now fails correctly.
- **Still open, next candidates:** mock lies remains the largest cluster. The new sub-shapes are a mock
  that ignores an operator-supplied parameter (3525a63, 3618971's `after`/`before`) and the 2026-11-12
  read-verb-with-a-write-keyword entry, which asks for a per-bump scan of every auto-promoted line. One
  change per PR, so they wait for the next pass. Most fixes in this window were found by the SwiftGamGui
  port's review, not here: that review has been acting as GamGUI's adversarial verifier.
- **Resolved (2026-11-18):** invariant 10 and pre-commit item 16, which now also says the failing- and
  partial-exit tests land in the PR that adds the read.

## 2026-11-12 — A read verb with one write keyword: `gam version update`
- **What happened:** GAM 7.52.00 added `gam version [... (update [quiet])]`, which downloads the latest release and
  installs it over the running binary: an unpinned, unattested GAM. `version` is in the parser's `_READ`, so the line is
  auto-promoted. It was safe only because the read builder drops optional groups. Found by reading the release notes
  during the bump (#116), not by any check.
- **Invariant in force:** #3 (only read-only commands auto-promote) and #7 (the pin fails closed).
- **Why it didn't hold:** it held, by luck of mechanism. #3 classifies a whole grammar line by its verb; #7 guards
  vendoring, not what the vendored binary can do to itself at runtime.
- **Would a rule have caught it?** Only if enforced differently: a tripwire that no runnable command emits a keyword
  that writes. #116 added one for this line (`test_runnable_gam_version_can_never_self_update`); a general one would
  scan each promoted line's optional groups for write words on a bump.
- **Enforcement home if changed:** tripwire test (on every bump's catalog).

## 2026-11-12 — The same CodeQL finding twice in two days
- **What happened:** `py/stack-trace-exposure` blocked #114's merge (exception text in the handover route's answer),
  a day after 1214420 fixed the same shape on the owned-classes CSV. The PR showed BLOCKED with every check green: the
  ruleset's code-scanning rule, not a check.
- **Invariant in force:** none numbered. The fix's rule (answer with fixed words, never `str(exc)`) lived only in that
  commit's message.
- **Why it didn't hold:** nothing local checks it; CodeQL only runs on the PR, and its block doesn't say why.
- **Would a rule have caught it?** Only if enforced differently: a tripwire over `web/routes/` for a `Response` or JSON
  answer built from a caught exception, or a pre-commit item for route changes.
- **Enforcement home if changed:** tripwire test (backstop), plus the build-packaging runbook's note on the gate.
- **Resolved (2026-11-18):** `tests/test_route_error_text.py` (every handler in `web/routes/` classified; no bare
  `Exception` or `OSError` text reaches the operator), and the rule in the web-server-security runbook.

## 2026-10-16 — improve-rules pass: the mock-lies rule named one mock; the fakes that lied were others
- **What happened:** the observer pass over the window since 2026-10-01: fix commits b6feae3, 383100a,
  6947456 and 5f8193e, the failure-log entries from 2026-10-01 to 2026-10-08, the two open entries
  below, and failed CI runs. Three of the four fixes share one shape, a stand-in kinder than the real
  thing: the in-memory Keychain's delete could not fail, so a refused one read as success (b6feae3);
  every test and the in-memory store held one spelling of a domain, so a capitalized import became a
  second tenant (6947456, whose PR added two fake stores the in-memory one can't model); TestClient and
  headless Chrome download an attachment the app's WKWebView displays as a page (5f8193e).
- **Invariant in force:** the unnumbered "mock lies" section.
- **Why it didn't hold:** weak wording. The section names only `tests/fixtures/mock_gam.sh` and GAM, so
  it read as a rule about the GAM mock; the Keychain fake and the test browser fell outside it.
- **Would a rule have caught it?** Yes, but it wasn't worded to cover them. Each fix landed its own
  tripwire; the section now says the rule covers every stand-in and names those tripwires as the model,
  and pre-commit item 6 says the same. Demonstrated: with the swallow put back in
  `_KeyringBackend.delete_password`, 11 tests in `test_vault.py` fail; with `download` dropped from the
  Audit export link, `test_every_link_to_a_download_route_carries_the_download_attribute` fails; both
  pass restored.
- **Enforcement home if changed:** CLAUDE.md text and the pre-commit skill (soft), backed by the
  existing tripwires (`test_fake_raises_what_the_real_macos_backend_raises`,
  `tests/test_app_window_downloads.py`). No new test.
- **Not a rules problem (recorded, no change):** 383100a, the third looped-button naming case the last
  pass was watching, closed the class with `test_no_looped_button_is_named_by_literal_text_alone`, so
  "a convention tested per template, not per class" is resolved. The hook-test incident (2026-10-01)
  was already moved to a local hook (`credential-guard.sh`, logged in #32). CI: the 7.48.26 bump's red
  run was the exit-code tripwire failing rather than skipping on GAM's move to Python 3.15 bytecode,
  which is evidence it earns its place; a 2026-10-07 Scorecard failure passed on its next runs.
- **Still open, next candidate:** the 2026-10-02 entry (#3's "the only ones that can change anything").
  One change per PR, so it waits for the next pass.

## 2026-10-08 — A CSV link worked in every test and stranded the operator in the app window
- **What happened:** Download CSV replaced the app window's page with the CSV as text, with no way back
  (failure-log 2026-10-08). pywebview's WKWebView downloads only what WebKit can't show, or a `download`
  link; a browser downloads either way.
- **Invariant in force:** none — new shape: the app window behaves differently from a browser.
- **Why it didn't hold:** not covered. Every test, the a11y run and the mock preview use TestClient or
  Chrome; CI builds the `.app` (`check_app.py`) but never launches it, so WKWebView's choices are never
  exercised.
- **Would a rule have caught it?** Only if enforced differently: a launched-app smoke test (open the
  window, click each download) would, but the `.app` launch is deliberately the operator's. The narrow
  tripwire (`tests/test_app_window_downloads.py`) now covers downloads; other WKWebView-only behaviour
  (navigation, dialogs, printing) has no equivalent.
- **Enforcement home if changed:** a CLAUDE.md "Corollary" line for the observer pass to weigh:
  passing browser tests do not mean the app window behaves the same; a change to links, navigation or
  dialogs is unproven until clicked in the app.
- **Resolved (2026-10-16):** folded into the widened mock-lies section (chore/improve-rules-20261016).

## 2026-10-02 — Invariant #3 says only the 26 curated commands "can change anything"; a read's Sheet export does too
- **What happened:** a repo-wide review found SECURITY.md promising every mutation is confirmed and
  invariant #3 saying the curated commands are the only ones that can *change* anything. The Builder's
  export of any runnable read (`todrive`) writes a Google Sheet into a named user's Drive on one click
  (it is audited, through `_run_write`), and 13 single-target LOW writes run without a confirm step by
  `core/guard.py`'s stated policy. SECURITY.md was corrected (chore/repo-hygiene); the invariant text was not.
- **Invariant in force:** #3 (only read-only commands may become runnable automatically) and #2.
- **Why it didn't hold:** weak wording, not a broken guard: "the only ones that can change anything"
  reads as absolute, and a reviewer took the export and the one-click LOW writes for violations.
- **Would a rule have caught it?** Only if worded precisely: name the read export as the one write a
  promoted read can make (a new Sheet, never a change to an existing object), and say where the
  one-click policy lives.
- **Enforcement home if changed:** CLAUDE.md wording for #3, plus a tripwire case in
  `tests/test_write_routes_guarded.py` posting the Builder's export (`td_export`), which no case covers.
- **Resolved (2026-11-18):** #3 now names the read export as the one write a runnable read makes, and points at
  `core/guard.py` for the one-click policy (chore/improve-rules-20261118);
  `test_a_read_s_export_is_the_one_write_a_bare_post_can_make` holds the export to reads only.

## 2026-10-01 — improve-rules pass: the mock-lies rule held in prose, not for exit codes
- **What happened:** the observer pass over 8 fix commits since 92e8f36, the 2026-09-30 failure-log
  entries, a failed CI run and two pre-merge review findings. One gap was still open live:
  `SCOPES_NOT_AUTHORIZED_RC` was 1 where the vendored build says 10, and the mock agreed, so every
  test asserted the guess (failure-log 2026-10-01; 5804cc4, e84a74a).
- **Invariant in force:** the unnumbered "mock lies" section — the vendored build is the source of truth.
- **Why it didn't hold:** wrong layer. Message text was read from the build; exit codes and streams
  were guessed, and nothing mechanical compared them.
- **Would a rule have caught it?** Only if enforced differently — now a tripwire,
  `tests/test_gam_exit_codes.py`. No CLAUDE.md text change.
- **Enforcement home if changed:** tripwire test (drift-guard family).
- **Not a rules problem (recorded, no change):** 4e5d46e, 2c8a5d8, c3c4318, 4640722, b709353, bbceb9d,
  255e49d, the early-merged GAM bump, the py3.10 fuzz failure — each landed its own tripwire or was
  caught by CI. Shapes to watch for a third case: snapshot-after-await (2, both tenant switches);
  a convention tested per template, not per class (a11y names: 2 — `_commands.html`'s Copy is still
  open); "swallowed failure reads as success" (3; vault/ephemeral fix tracked separately); "the grammar
  proves syntax only" (2: exit codes here, Google's state lag in bbceb9d).
- **Resolved (2026-10-01):** fix/gam-exit-codes. The window stamp is date-only, so the next pass
  re-counts today's fixes; stamping a time needs the local hook changed, left to the operator.

## 2026-09-23 — "Run executes the live form" was fixed in offboarding, then found in four more flows
- **What happened:** offboarding's Run rebuilt its steps from the live form, so a manager retyped
  after Preview would have been handed the mailbox unpreviewed (failure-log 2026-09-23,
  "Offboarding's Run executed the live form, not the preview"; `46e0bea`). The fix was a single-use
  token in that one route. A later review of the same branch found the identical shape in four
  sibling flows — signatures (a
  stale "Apply to 1 user" overwrote the whole company), onboarding (an account created that no
  preview showed), the bulk department job, and the Builder (a stale Run deleted an account nobody
  previewed) — four more failure-log entries, fixed by lifting the token into `web/previews.py`
  (`fd41d16`, `7b7c4ef`, `23c0afc`, `49514af`, `8d4d908`); the large calendar group share was built
  on it from the start (`412f5ce`). The signatures entry says it plainly: offboarding "had just been
  fixed for this exact class, route by route, and the other confirm steps were not swept".
- **Invariant in force:** #2 (builder → `ChangePreview` → `guard.evaluate()` → `_run_write`). It names
  the stages, not that the `ChangePreview` which runs is the one the operator was shown.
- **Why it didn't hold:** not covered, and a fix in the wrong layer. Preview and Run are two HTTP
  requests; every flow satisfied #2 by rebuilding a fresh `ChangePreview` from the second POST. The
  offboarding fix was local, and nothing — no skill step, no tripwire — asked where else the shape
  lived. The guard sweep then made one sibling worse: once `confirmed=1` was unconditional
  (`a31b146`), a stale button carried a valid confirmation (onboarding's entry).
- **Would a rule have caught it?** Only if enforced differently. The tripwire does now:
  `tests/test_write_routes_guarded.py` requires any confirm step that posts the page's live form to
  carry its preview's token, fails if an edit made after the preview writes anything, and fails if a
  replay writes twice (`ce2fb2f`) — a new flow can't ship the shape. Two candidates for the observer
  pass: #2 wording — "… → the apply route runs the change its preview held (single-use), never one
  rebuilt from the posted form → …"; and a post-failure step — after fixing a shape in one route,
  search its siblings for the same shape before closing (a later review found the four; a sweep
  at fix time would have).
- **Enforcement home if changed:** tripwire test (done); the #2 wording (CLAUDE.md) and the sibling
  sweep (post-failure skill, soft) are for improve-rules.

## 2026-09-23 — Invariant #2 said "every mutation goes through guard.evaluate()"; five routes only rendered it
- **What happened:** suspend, bulk department, event delete, offboarding and signature apply ran on a
  bare POST (failure-log 2026-09-23, "Five write routes ran on a bare POST"). They did call
  `guard.evaluate()` — in the *preview* route, to draw the Confirm button. The apply route never
  checked that the POST carried the confirmation.
- **Invariant in force:** #2 (every mutation goes through the chokepoint: builder → `ChangePreview` →
  `guard.evaluate()` → `_run_write`).
- **Why it didn't hold:** wrong layer, and wording that permits the bad reading. `evaluate` only
  decides; "goes through guard.evaluate()" was satisfied by a template rendering its decision. The
  enforcement that matters is server-side at apply time, and each route reimplemented it (Builder,
  delete) or didn't.
- **Would a rule have caught it?** Only if enforced differently — now a tripwire
  (`tests/test_write_routes_guarded.py`) enumerates every POST route and fails on any that writes
  without the confirmation, and `guard.enforce` is the one server-side check. A wording candidate for
  the observer pass: "…→ `guard.enforce()` against the posted form, in the apply route, before the
  first write →…", and noting that single-target LOW writes and the typed-exact deletes are the
  documented exceptions.
- **Enforcement home if changed:** tripwire test (done); the #2 wording is for improve-rules.

## 2026-09-15 — Secret redaction covers `argv` but not the audit record's `extra.error`
- **What happened:** An adversarial review of the onboarding `notify` change noted that `_run_write`'s
  failure path records `extra={"error": str(exc), …}` (`gamgui/core/connectors/gam_connector.py`), and
  that string is **not** run through `redact_argv` the way `argv` is. It's safe today — `GAMError`'s
  message excludes the submitted argv and GAM doesn't echo a submitted password in its stderr — so no
  secret reaches `audit.jsonl` now.
- **Invariant in force:** #4 (secrets never persisted outside the Keychain) / #2 (the audited chokepoint).
- **Why it didn't hold:** wording/coverage. "Secrets are redacted before audit" is enforced only on the
  `argv` field; a future GAM version (or a new command) that echoed a submitted secret value in stderr
  would land it unredacted in `extra.error`.
- **Would a rule have caught it?** Only if enforced differently — a redactor applied to *every* audited
  field (or a tripwire asserting no audited field carries an un-redacted value) rather than to `argv`
  alone.
- **Correction (2026-09-22):** the premise "GAM doesn't echo a submitted password in its stderr" is
  FALSE — GAM echoes the full command line on a usage error. Now redacted at `GAMError` construction
  (`core/gam/errors.py.__post_init__`: `redact_argv(argv)` + `_scrub_stderr(stderr)`), so `exc.argv`
  and `exc.stderr` are safe for any consumer; `extra.error` derives from the scrubbed `.message`.
- **Enforcement home if changed:** tripwire test + a one-line scrub of `extra.error` through the
  redactor in `_run_write`. Low priority (no live exposure today) — for the observer pass.
- **Resolved (2026-09-22):** `extra.error` is `str(exc)` of an already-scrubbed `GAMError`; tripwire
  `tests/test_onboarding.py::test_gam_error_scrubs_password_from_stderr_and_argv`.

## 2026-09-15 — Invariant #2 reads absolute, but audited mutations exist outside `_run_write`
- **What happened:** While writing the domain runbooks, the adversarial verifiers found that
  `create_onboarding_runbook` (`gamgui/core/connectors/gam_connector.py`) runs its `create tasklist` /
  `create task` GAM calls via `runner.run_authenticated(..., serialize=True)` and calls
  `self.audit.record` **directly** — skipping `ChangePreview` and `guard.evaluate()`, and auditing only
  a summary (not each task). `reset_password`'s best-effort follow-up `signout_user` is serialized but
  **not audited at all** (fire-and-forget).
- **Invariant in force:** #2 ("Every mutation goes through the chokepoint … There is no second write
  path. Don't add one.").
- **Why it didn't hold:** wording. These are deliberate, low-risk, serialized shapes (a two-step call
  that needs the returned tasklist id; a fire-and-forget sign-out) — but #2 reads as absolute, so a
  reader can't tell an accepted exception from a violation, and the audit log isn't the complete record
  #2 implies.
- **Would a rule have caught it?** Only if enforced differently — a tripwire test asserting every
  mutation/`audit.record` call routes through `_run_write` except an explicit allowlist would make the
  exceptions visible and catch a genuinely rogue new one.
- **Enforcement home if changed:** tripwire test (allowlist of non-`_run_write` audited mutations) plus
  a one-clause sharpening of #2's wording to name the audited-exception shape. For the observer pass —
  not this session.
- **Resolved (2026-09-22):** the tripwire now exists —
  `tests/test_command_contract.py::test_audit_record_only_in_run_write_or_allowlist` asserts every
  `self.audit.record(` in the connector sits in `_run_write` or the named allowlist
  (`{_run_write, create_onboarding_runbook}`) and fails on any new bypass. The #2 wording-sharpening
  remains for the observer pass.

## 2026-11-04 — A real-system check can be a stand-in too
- **What happened:** #73 "fixed" `ci-ok` passing on jobs no runner picked up, and was reported proven by
  a run cancelled by hand on real GitHub. That is a different path; the next starved run passed `ci-ok`
  again (failure-log 2026-11-04).
- **Invariant in force:** none numbered; CLAUDE.md's "the mock lies" section, on stand-ins.
- **Why it didn't hold:** weak wording. The section speaks of fakes in the suite. This stand-in was the real
  system driven down a look-alike path, which reads as stronger proof than a mock and was trusted more.
- **Would a rule have caught it?** Only if enforced differently: run a fix on the failing input itself, a
  captured one when it can't be reproduced on demand, and when neither is possible, report it as unproven.
- **Enforcement home if changed:** skill (`post-failure` step 2, on what counts as a reproduction).

## 2026-11-06 — The tests can't see "reads finished when it isn't"
- **What happened:** every incident slice passed its suite, its a11y walk and a look in the browser, and every one then failed adversarial review the same way: a block GAM never did read as done, a computers read that never ran read as "None", a narrow read made a whole log read complete, a report read as whole with its Gmail log unread. The ports had the spec's tests, and in several the spec had the gap too.
- **Invariant in force:** none numbered. CLAUDE.md's "the mock lies" is the nearest: here the mock had no silent exit 0, and the tests asked only what the original's tests asked.
- **Why it didn't hold:** a green test says the thing works when it works. Nothing asks what the screen says when a read fails, stops short, or answers for less than it seems to.
- **Would a rule have caught it?** Yes, if a slice's tests must cover each read's failure and partial cases on the screen, and if a mock must model GAM's exit 0 without doing it. It was a review with GAM's source that found them, not a rule, and it cost about 200k tokens a slice.
- **Enforcement home if changed:** skill (`pre-commit`, for any read or report that can stand as the record), or a tripwire on `verify=` for writes GAM can leave undone.

## 2026-11-05 — A port can drop what the original already fixed
- **What happened:** the phishing port from SwiftGamGui left out three things that app's runbook lists as fixed: showing what a
  Message-ID matched before trashing (F5), showing lines GAM said that no reader knows (P5), and saying suspended accounts aren't
  searched. A false "no mailbox has it" was one result. A review caught them before merge, with its runbook as the evidence.
- **Invariant in force:** none numbered. The back-port plan says to read the runbook first, and it was read, for behaviour.
- **Why it didn't hold:** weak wording. "Read the runbook" reads as learning how it works, not as a list to tick off.
- **Would a rule have caught it?** Yes, if a port treats the original's list of past fixes as acceptance criteria: each one is
  ported or said to be left out.
- **Enforcement home if changed:** skill (`start-session`, or a line in the back-port plan's Phase E).

## 2026-11-27 — A stderr wording the app keys on was written from a function's name, not GAM's tables
- **What happened:** the signature reads (roadmap 4.1, 5.4) required "Getting Signature for <u>". GAM writes
  `Ent.PluralGetting()`, which is "Signatures". The mock was written to the same guess, so the suite passed. Live, every read
  would have been unknown and no signature run would have written anyone. SwiftGamGui's port caught it; see failure-log
  2026-11-27.
- **Invariant in force:** the mock-lies rule (CLAUDE.md: check syntax against the grammar, make the mock fail as GAM fails).
- **Why it didn't hold:** wrong layer. The grammar says what GAM accepts, not what it prints. Output wording lives in GAM's
  source (`glentity`, `glaction`, `glmsgs`), and nothing asks for that to be read for wording the app makes a decision on.
- **Would a rule have caught it?** Yes, if any stderr or stdout wording the app keys a decision on cites the source table it
  came from at the pin (the entity name, the action, the message), as 5.4's "Signature: <u>, Set" line does.
- **Enforcement home if changed:** skill (`pre-commit`: "a wording you match, cite its GAM source"), or a tripwire that
  compares each matched "Getting <X> for" against glentity's plurals.

## 2026-11-27 — A mock that matches one exact argv vouches only for that argv
- **What happened:** 5.4's mock handler for `csv -` compared the argv to one list copied from the builder. GAM reads csv's
  options once each, in `openCSVFileReader`'s order, and the builder had two of them swapped. The suite passed; live, GAM
  would have refused every fast write after the backup read. SwiftGamGui's port caught it (failure-log 2026-11-27, the csv
  entry).
- **Invariant in force:** the mock-lies rule: a mock that is more permissive than GAM is worse than none.
- **Why it didn't hold:** weak wording, or the wrong layer. An exact-match handler isn't permissive, so it feels strict, but
  it is the builder's own guess played back. It refuses only what the builder never sends, so it can't catch the builder.
- **Would a rule have caught it?** Yes, if a handler had to parse as GAM's own function does (the same sequence, the same
  refusals), not compare against the builder's output, and if the grammar contract checked the order of options where GAM
  reads them in sequence.
- **Enforcement home if changed:** tripwire (a contract test that the fixed-order groups in GamCommands.txt keep their order in
  each builder), or skill (`add-builder-command`: "model the parser, never `argv == BUILDER()`").

<!-- Add new entries ABOVE this line, newest first. -->

## 2026-12-12 — Invariants 4 and 5 name macOS mechanisms that Windows doesn't have
- **What happened:** the operator decided to ship an experimental Windows build (PRs #212-#214). Invariant 4 says secrets
  live in the Keychain; on Windows they are DPAPI-encrypted files (`core/secrets/dpapi.py`), because Credential Manager
  can't hold `oauth2service.json`. Invariant 5 describes the import bound by descriptors and `O_NOFOLLOW`; Windows has
  neither, so `core/fsys.py` and `setup.py` check each name with `lstat` and then open it by path. Review of that port
  found the Windows pin taking the folder's identity in a second step, which a rename could win (fixed in #212).
- **Invariant in force:** 4 and 5, as written for macOS.
- **Why it didn't hold:** not a breach; the wording assumes one platform. The intent (secrets encrypted at rest and wiped
  after each call; the import proved in bounds by identity, never by a path string) carries over, the mechanism doesn't.
- **Would a rule have caught it?** A platform-neutral wording would: "secrets live in the OS secret store (Keychain;
  DPAPI on Windows)" and "the bound is identity-based (`st_dev`, `st_ino`), proved by descriptor where the OS has one".
- **Enforcement home if changed:** text only; `tests/test_fsys.py`, `tests/test_dpapi_vault.py` and `pytest --windows-fs`
  already hold the Windows side.

## 2026-12-12 — A GAM bump changed failure shapes the mock models, and only a source read caught it
- **What happened:** the 7.56.00 bump passed the whole suite. Reading GAM's source diff found two places where real GAM
  now fails differently from the mock: `main()` refuses an argument wrapped in curly quotes (exit 2, before anything
  runs), and a refused Alert Center read is a 403 at exit 9 instead of the 73 warning. GamUpdate.txt mentioned the first
  in passing and not the second (#210).
- **Invariant in force:** the mock-lies rule.
- **Why it didn't hold:** wrong layer. The bump procedure checks the grammar and the exit-code table, which catch a
  renamed command or a changed `*_RC`, but not a changed error path inside a function we call.
- **Would a rule have caught it?** A bump step that diffs GAM's source for the functions our builders and parsers reach.
- **Enforcement home if changed:** skill (the build-packaging runbook's bump step says so now, in prose), or a tripwire
  listing the GAM functions each command reaches, failing a bump that touches one unreviewed (as SwiftGamGui's
  `CommandKindTests` does for its one dry run).

## 2026-12-28 — The next GAM bump changed failure shapes again, and the watch's PR would have shipped them
- **What happened:** the 7.57.04 bump (#225) passed the whole suite and every drift guard. GamUpdate.txt listed only bug
  fixes and new license SKUs. A read of GAM's source diff found the mock modelling 7.56 in three places: `update alias … user` now takes a
  group's alias from the group (the Close Out pre-read is all that stops it), and retries a Duplicate for about 125 s, past
  the 120 s write timeout; `create admin` reports Google's internalError at exit 50 where it passed over it at exit 0; and
  `csv -` refuses a bad row with exit 6 before running any. No live break: both apps already read the new shapes right (a `create admin` whose retries outlast the 120 s write
  timeout reads as a timeout, an unknown).
- **Invariant in force:** the mock-lies rule; the bump step that says to read GAM's source diff (entry of 2026-12-12).
- **Why it didn't hold:** wrong layer, a second time. The step is prose in a runbook; the release watch opens a bump PR
  with nothing that reads the diff, and auto-merge would have merged it on a green suite.
- **Would a rule have caught it?** A tripwire that fails a bump until the GAM functions our builders reach are marked
  reviewed at the new version, as SwiftGamGui's `CommandKindTests` does for its one dry run. Two bumps in a row is the
  recurrence the 2026-12-12 entry was waiting for.
- **Enforcement home if changed:** tripwire test (a reviewed-at version per reached GAM function), or the watch's PR
  holding auto-merge off until a source review is noted.

