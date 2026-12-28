# Domain: Lifecycle — Offboarding

**One line:** The ordered "a user is leaving" routine — reset password, revoke access (sessions, app
passwords, backup codes, OAuth tokens), turn off mail forwarding, delegate + auto-reply the mailbox, transfer Drive/Calendar,
sweep the user off every active user's primary calendar, and drop a dated reminder on the manager — plus the
separate, gated account **delete** that IT runs later.

**Handing over a secondary calendar can fail for a calendar not shared with the admin.** GAM's `validateCalendar` reads a
`.calendar.google.com` ID with the admin's own sign-in, before the transfer that uses admin access. So one nobody shared with
the admin is Not Found, exit 50, and the rest still go (source read, not yet seen live). The mock fails it by default:
`tests/fixtures/calendars_shared_with_admin.txt` lists the only ones it finds.

**The filter step is checked again at the run, even when the preview found none.** The leaver is signed in until the sign-out,
and a forwarding filter made since would keep sending their mail out after the run says it's done.

**Added steps (back-port plan C3).** Off by default, each one GAM command needing only the reset: clear recovery, remove filters that forward, IMAP off, POP off, hand over secondary calendars, hide from the directory (`ADDABLE_STEPS`). With none added the routine is the eight, byte for byte. Two reads run whatever the steps, and a refused one is said, never taken as "none": the secondary calendars the leaver owns (Google deletes them with the account, and the transfer doesn't move them) and Vault holds (held data isn't transferred, and a held account can't be deleted). A third, on school domains: the Classroom classes the leaver owns (plan 2026-11-11 C1.5), named with a CSV to hand over; GamGUI never changes Classroom, so it's a warning, not a step, and it's skipped only on an admin token known not to read Classroom (classroom runbook). A step over a list isn't planned when it finds nothing or is ticked done. The filters are read again at the run, and a change refuses it: the leaver is signed in until the sign-out. Ten steps with a destructive one needs `confirm` typed, because the steps count as the guard's targets. `calendars <ids> transfer ownership` is from GAM's source: the grammar lacks `ownership`.

**Templates (back-port plan C5).** `core/offboard_templates.py`: a saved routine holds the whole form but the two addresses and the "already done" ticks. Picking one fills the form and nothing else (`GET /lifecycle/template`), so the plan is always the form's, and a template can't leave out the lock. `offboarding-templates.json`, written atomically `0600` in a `0700` folder; a file it can't read, or one holding a template that couldn't run, is moved aside whole, never saved over. The page still opens as all eight steps until the operator picks another default: SwiftGamGui opens on "Hand-over", its operator's own routine, which would have turned the calendar sweep off for anyone here.

**Close Out (roadmap 4.5, plan D2).** A section of the Lifecycle page for after the transfer: `core/closeout.py`, `web/routes/closeout.py`,
`_closeout_*.html`. It reads `print datatransfers olduser` first and offers nothing while a transfer from the leaver is unfinished,
or when the read failed or had no table (`incomplete_transfers_for` → None): groups, the org unit and suspend can switch off what
it needs. A failed transfer has stopped, so it is named, not refused. Then each read on its own, and a failed one offers nothing
for it: `print groups member` (`groups_of`, strict: no `email` title is Incomplete), `print admins user` (`role_assignments_of`:
direct roles only, each needing its numeric ID), the record (`suspended`, `archived`, `orgUnitPath`, `aliases`; `archived` missing
is unread, so archive isn't offered), `print orgs`, `print licenses`. Every pick is off; Preview reads it all again and refuses a
pick the read no longer has. Steps are `OffboardStep`s run by `run_offboard` with no `requires`, so a refused one doesn't stop
the rest. Order: groups, roles (`delete admin <id>`), org unit, suspend or archive (`archived on`), licenses, aliases
(`update alias <a> user <manager>`). Archive and a license removal aren't planned together: Google swaps the license for an
Archived User one (Admin Help, "Archive former employee accounts"). `update alias` deletes the alias from **whoever holds it
now**, a user or (since GAM 7.57.04) a group, then adds it, so Run reads the leaver again and refuses an alias no longer
theirs: that read is all that keeps a group's alias from moving. An add that fails after the delete leaves it on nobody
(exit 50, or 57 for a Duplicate GAM retried for about two minutes; the write's timeout, `ALIAS_MOVE_TIMEOUT`, outlasts the
retries), and the step says so. Run also reads the transfer again, and refuses while an offboarding or
another Close Out of them runs (and an offboarding refuses while their Close Out runs). The admin GamGUI signs in as is refused
by Google account ID (`cut_off_refusal`, at the check and again at Run), so a renamed admin or one the token doesn't name
can't be archived or lose its role here; `archived on` is a cut-off shape too. `incomplete_transfers_for` takes output
without its `id` title as unread and a row with no status as unfinished, for the delete gate as well. The alias step reads
the leaver's aliases again right before it runs. The confirm step posts only its token, the leaver's address typed, `confirm` at ten steps.
The delete isn't a step: the check embeds the Users delete zone (`/users/delete/zone`), the one delete path. Not run live yet.
The check and the delete's confirm step both load the shared drive orphan check (`/drives/orphans`, roadmap 4.7; see
web-screens-jobs): the drives the leaver is the only active manager of, a warning with an "Add a manager" link, never a refusal.

**Owns invariant(s):** the two domain rules called out in the task — **delete is gated on
data-transfer completion** (advisory) and **the all-users calendar-ACL sweep is best-effort**
(tolerates own-calendar / not-shared / no-Calendar, nothing else). Both flow through the write chokepoint (CLAUDE.md #2) and the
combined transfer service list is one argv element (CLAUDE.md #1).
**Enforcement home:** `tests/test_offboard_safety.py`, `tests/test_lifecycle.py`; the mock
`tests/fixtures/mock_gam.sh` reproduces the real 409 and cannotChangeOwnAcl stderr.

## Files
- `gamgui/core/lifecycle.py` — pure step builder. `build_offboard_steps(...)`, `fill_autoreply`,
  `autoreply_html` (the text → the HTML body sent; the user page's Vacation form and the Builder's
  `build.set_vacation` send it too) and its inverse `autoreply_text` (the stored body `show vacation`
  prints → the text that form is pre-filled with, so an unchanged save sends a reply that reads the
  same). `show vacation` prints the body as stored and doesn't say HTML or plain text, so
  `autoreply_text` decides from the body: an email tag written as a tag, or an entity, is HTML and is
  decoded; anything else is plain text and is kept verbatim (read as HTML, a `<` in a plain-text
  reply started a "tag" and the rest was lost — review 2: R10). A plain-text body that happens to hold
  a real tag or entity is read as HTML — the heuristic's known edge,
  `OffboardStep` dataclass (its `commands` = the exact argv(s) it runs), `command_line` (argv → the
  quoted, redacted `gam …` line the preview shows), `check_addresses` (both addresses against the
  directory → `AddressCheck` errors/warnings), `DEFAULT_SUBJECT` / `DEFAULT_MESSAGE`, and the step
  executor `run_offboard` (moved from the route, plan Q9). No scheduler, no persisted state.
- `gamgui/web/routes/lifecycle.py` — `/lifecycle` page + `/offboard/{preview,autoreply,run,status}`.
  Starts the held steps as a progress-tracked `BatchJob` (`lifecycle.run_offboard`); name-resolution helpers;
  `_running` (one offboarding per leaver).
- `gamgui/core/closeout.py`, `gamgui/web/routes/closeout.py` — Close Out (above): the reads, the picks, the steps, the run.
- `gamgui/web/routes/users.py` — the **delete** flow, the only one (the Builder has none, roadmap 2.9):
  `delete_zone`, `delete_confirm` (refuses a Vault hold or an owned secondary calendar, warns on a pending or
  unknown transfer and on a read that failed, and holds which reads answered under a single-use token, flow
  `user_delete`), `delete_apply` (takes that token first, then the type-the-exact-email confirm —
  `guard.enforce`'s rule for every account delete — and the alias check; then reads the holds and calendars again:
  one found refuses, and a read that answered at the confirm step must answer now). A typo gives the step back
  under a fresh token. `_delete_reads` and `lifecycle.delete_refusal` hold the reads and the words.
- `gamgui/core/connectors/gam_connector.py` — the real mutations: `transfer_data`,
  `remove_from_all_calendars`, `reset_password`, `revoke_access`, `forward_off`, `delete_user`,
  `add_delegate`, `set_vacation`, `add_calendar_event`; all via `_run_write` (`tolerate_kinds`). `incomplete_transfers_for` is a
  **read** (direct `run_authenticated`, not `_run_write`) that the delete gate calls.
- `gamgui/core/gam/commands.py` (~275-335) — argv builders (`create_datatransfer`,
  `remove_all_calendar_acls`, `print_datatransfers`, `delete_user`, `reset_password`,
  `deprovision_user`, `forward_off`, …).

## How it works
**Both addresses are checked first**, by the preview and again by the run (`_check` →
`lifecycle.check_addresses`, against the cached `gam print users`, ≤5 min old — a single-user write patches its record but never resets that age, plan U12; never `stale_ok`, so a list past its TTL is re-read first and a failed re-read blocks rather than falling back to the old list, plan U12b, `tests/test_cache_freshness.py`). Blocked, before any
write: an address not in the directory, an alias (the message names the primary), the same account
twice, and a directory that can't be read (fails closed). Warned in the preview, not blocked: a
super-admin or delegated-admin leaver (offboarding doesn't remove the role), an already-suspended
leaver (mailbox steps may fail), a suspended manager (delegate/transfer/reminder go there), a
manager who is already the leaver's delegate (the preview only; see "Re-running after a failure"), and
a `print delegates` read of the leaver that failed — the delegate step uses the same Gmail access, so
it will likely fail after the irreversible reset (the warning quotes GAM's error; the read was once
swallowed and the preview looked clean, failure-log 2026-09-23). The
steps then act on the directory's primary addresses, whatever case was typed. A typo'd manager used
to be accepted and half-offboard the account (failure-log 2026-09-23).

`build_offboard_steps` returns 8 ordered `OffboardStep`s (`password`, `revoke`, `forward`,
`delegate`, `vacation`, `transfer`, `calacls`, `reminder`), each a `lambda conn: conn.<method>(...)` plus
`commands`, the one argv that method runs (one command per step, so each has its own `✓/✗`), built from the same `GAMCommands` builders and values. It is pure and
testable; the route runs it. The **preview** lists every step with its exact command
(`command_line`: one `gam …` line per argv, each element shell-quoted so a subject with spaces is
visibly one argument; a value after a sensitive key masked as the audit log masks it, GAM's own
`password random` shown as is — offboarding carries no secret). Display only: nothing is ever run
through a shell. `test_offboard_preview_commands_are_what_runs` holds the preview to what the mock
receives, in order. `offboard_run` first refuses a POST without `confirmed=1`
(`guard.enforce`, the leaver declared `DESTRUCTIVE`: the preview's Run button posts it, and
`hx-disabled-elt` stops a double-click starting a second run — a bare POST once ran the whole
routine, failure-log 2026-09-23). **Run executes exactly what was previewed**: the preview holds the
steps it built (`_Preview`) under a single-use token that the Run button posts (`hx-vals`) — the
shared `AppState.previews` store (`web/previews.py`: at most 8 per flow, for `PREVIEW_TTL`, 15 min),
which the other confirm steps now use too. Run refuses a missing, used or expired
token, and a live form (`hx-include`) that no longer matches the previewed one (`_form_key`) — edit a
field after Preview and you must preview again. It then re-checks the previewed addresses against the
directory, refuses a leaver whose offboarding is still running (below), and hands the held steps,
never rebuilt ones, to `start_job` and `run_offboard` (once it
rebuilt them from the live form, failure-log 2026-09-23). An emptied subject/message runs the default
text, as the auto-reply block shows. `run_offboard` runs each step in order and appends a `✓/✗`
line to `job.log`; **a step whose `requires` did not all succeed is not run** (a `–` line, listed in
`job.skipped`, and the panel says "Offboarding stopped"). The green "Offboarding complete" panel
means every step succeeded; any `✗` makes it "incomplete" (amber, with the recovery steps). The
"timer" is the last step: a calendar reminder event on the manager's calendar `days` out — there is
no app-side scheduler. The final
account **delete** is a distinct guarded action on the user detail page (`delete_user`,
`RiskLevel.DESTRUCTIVE`).
A `✗` line gives the step's remediation (`ChangeResult.remediation`, or `GAMError.remediation` for a step that
raised), never GAM's raw line; `job.record` keeps that line as the failure's `detail`, and the finished panel lists
it under `failures(job)` one click away (roadmap 0.4; a step that raised something not GAM's logs the exception, and it or a
result with no remediation says "Something went wrong talking to GAM."). The running panel lists them too, so a
"See details below" has its details while the run goes on.

**Why there is no scheduler.** This is deliberate. GamGUI's server runs only while its window is
open (`app.py` stops it when the window closes), and the window is normally closed long before the
reminder falls due (30 days by default, `web/routes/lifecycle.py`). Its jobs live only in memory
(`AppState.jobs` / `offboard_jobs`, `web/server.py`). An in-app timer would therefore seldom fire, and
a persisted queue would be a second place to keep state. Durable state lives in Google instead: the
reminder is an event on the manager's calendar, onboarding's checklist is a Tasks list, and the delete
screen reads pending transfers live (`incomplete_transfers_for`). Offboarding keeps nothing locally
but its audit records (`audit.jsonl`, like every write); onboarding's only local state is its role
templates (onboarding.md). "Run the delete automatically on day N" is also out on its own merits:
`delete_apply` refuses without the exact address typed (`guard.enforce`), and the pending-transfer
check is only a warning `delete_confirm` shows a person. That warning is advisory and stays silent on
a read error (`incomplete_transfers_for` returns `[]`). A timer can neither type the address nor heed
the warning. Revisit this only if the app gains a component that runs while the window is closed. Even
then, the delete stays a typed confirm in the apply route (CLAUDE.md #2), not a timer.

**Stop (plan U5).** The running panel and the header's jobs tray have a Stop for the run. It asks first
(`hx-confirm`; `POST /jobs/stop` refuses an offboarding's Stop without `confirmed=1`), then only sets
`job.cancel_requested`: `run_offboard` checks it before each step, so the step in progress always
finishes and is audited, and every later step is logged "– <step> — not run: stopped" (in
`job.skipped`, `job.interrupted` stays false) with "Stopped by you — N not attempted." on the panel,
which reads "Offboarding stopped". Stopping between the reset and the revoke leaves the leaver signed
in — the panel's revoke warning says so — so finish as after a failure: tick the `✓` steps, preview
again, run the rest (`test_stop_ends_offboarding_between_steps_and_says_what_did_not_run`).

**One offboarding per leaver at a time.** `AppState.offboard_jobs` maps a leaver to their running
job; while it runs, a Preview or a Run for that leaver is refused with the running job's own
progress panel (`_offboard_running.html`), the way back to it after a reload or leaving the page.
Two held previews once both ran, interleaved: two resets, transfers, sweeps and reminders
(failure-log 2026-09-23). The check and the registration have no `await` between them.

### When a step fails
`lifecycle.REQUIRES`, pinned by `test_offboard_step_dependencies_are_the_documented_ones`. Until
2026-09-23 no failure stopped anything, so a failed reset or a bad manager still ran every later
step (failure-log).

| Step | If it fails | Why |
|---|---|---|
| Reset password | **stop** — nothing else runs | The lock is the point. Nothing may announce the departure or move data while the old password still works, and a first-step failure (wrong credentials, a missing user) usually fails every step. |
| Revoke access & sign out | continue — `✗`, and the run is not "complete" | Runs straight after the reset, before anything is handed over, and nothing but the reset can stop it. It gates nothing: the reset has already stopped new sign-ins, and its likeliest failure (a missing `admin.directory.user.security` scope) would otherwise strand the mailbox with no delegate. The panel says the leaver may still be signed in. Until 2026-09-23 the sign-out rode inside the reset and a failure was swallowed (failure-log). |
| Turn off forwarding | continue — `✗`, and the run is not "complete" | Like the revoke: straight after the reset, stopped by nothing but the reset, gating nothing. Runs whether or not forwarding was on — the leaver can switch it on until the sign-out, so a preview read could be stale. |
| Set delegate | **stop the hand-over** — the auto-reply, the transfer and the reminder don't run; the calendar sweep still does | The first write to the manager, whom the auto-reply names and who receives the transfer and the reminder. The sweep never touches the manager, so there is no reason to leave the leaver on colleagues' calendars (until 2026-09-24 a failed delegate skipped it too). |
| Auto-reply | continue | Nothing depends on it; senders get no auto-reply until it's re-run. |
| Transfer Drive & Calendar | continue, **but no reminder** | The reminder asks the manager to approve deletion, and deleting before the transfer loses the files for good. A transfer that was never created leaves nothing for the delete screen's pending-transfer warning to find. |
| Remove from everyone's calendars | continue | Needs only the reset. The account is locked, so a leftover share grants nothing; the reminder doesn't depend on it. **Scope:** every *active* user's *primary* calendar — secondary calendars other users shared with the leaver, and suspended users' calendars, are not swept. |
| Manager reminder | (last) | — |

### The transfer's recipient and services (roadmap 3.4, plan P1.3)
The form's "The transfer" row: **Transfer to** (empty is the manager) and **What it moves** (Drive, Calendar, Looker Studio;
`lifecycle.SERVICE_CHOICES`). `build_offboard_steps(recipient=, services=)` sends the transfer, and the secondary-calendars
hand-over, to the recipient; the delegate, the auto-reply's contact and the reminder stay the manager's. The services ride as
one `<DataTransferServiceList>` element, always in `SERVICE_CHOICES` order (`transfer_services`), and the privacy level
`all` only with Drive: GAM's `_assignAppParameter` refuses a parameter no chosen service takes ("No data transfer
application for key PRIVACY_LEVEL", a usage error, read statically from the vendored build; the mock refuses it the same
way). The default (no recipient, Drive and Calendar) sends the routine's argv byte for byte, label included
(`test_the_default_transfer_is_the_routine_s_own_byte_for_byte`). The recipient is checked against the directory as the
manager is (`check_addresses(recipient=)`: unknown, an alias, the leaver themself are errors; suspended a warning), at the
preview and again at the run from what the preview held (`_Preview.recipient`). No service ticked is refused unless the
transfer is left out or done (`services_shown` marks a form that offers the choice; a post without it is the default).
Every option is in `_form_key` (`test_changing_any_option_changes_the_form_key`, plan P1.5). Templates hold the services,
not the recipient (one leaver's, like the addresses): `offboarding-templates.json` version 3; 1 and 2 read as Drive and
Calendar. **Release the rooms their events booked** adds `release_resources`, last on the line: a Calendar parameter, so
it needs Calendar ticked (refused at the preview, by `build_offboard_steps`, and by the mock as GAM refuses it: "No data
transfer application for key RELEASE_RESOURCES"). Off by default; templates keep it (version 3 files without it release
nothing; `tests/test_release_resources.py`). Still open in 3.4: the manager optional when no running step needs one. Not run on a real
tenant: a transfer to someone other than the manager, or of anything but Drive and Calendar.

### The auto-reply's end (roadmap 3.4, plan P1.4)
"Stop the auto-reply on" (optional, a date input) ends the reply on that day: `set_vacation(..., end=YYYY-MM-DD)`, where
the routine sends `end NotSpecified`. It is held as that date from the preview to the run (it is in `_form_key`, and the
held steps carry the argv), never recomputed as "N days from whenever it runs". GAM sends the start of that day in this
Mac's time zone (`getYYYYMMDD`: `time.mktime(...) * 1000`, read from the vendored build), so the reply stops as the day
begins and the first day allowed is tomorrow (`lifecycle.autoreply_end_problem`: a YYYY-MM-DD after today, at most ten
years out). An auto-reply left out or already done ignores it. Templates don't hold it: a date is one leaver's, like the
addresses. Tests: `tests/test_autoreply_end.py`. Not run on a real tenant.

### No manager, when nothing needs one (roadmap 3.4, plan P1.3)
The manager is asked for only when a step that runs acts on them (`lifecycle.needs_manager`): the delegate, the
auto-reply (it names them as the contact), the reminder, and the transfer and the secondary-calendars hand-over when no
transfer recipient takes them. A step left out, ticked as done, or handed to the recipient doesn't count. With the manager
empty and one of those running, the preview names them ("Enter the manager: “Set delegate” needs one. Or leave it out.")
and holds nothing; with none running, nobody is looked up (`check_addresses` skips an empty manager), the preview holds
`manager=""`, and the run checks the same. The reminder's label reads "for the manager" when it has none. The field has no
`required`, and the routes default it to empty: FastAPI reads an empty form field as missing, so a required one would
have answered a blank manager with a 422. Tests: `tests/test_manager_optional.py`.

### Leaving a step out ("doesn't apply")
Not every org hands a leaver's mailbox to the manager or moves their data. The form's "Doesn't apply to this leaver" boxes
(posted as `na`) list `lifecycle.OPTIONAL_STEPS` only — delegate, auto-reply, transfer, calendar
sweep, reminder; the reset, the sign-out and forwarding off are the minimum lock and always run (a
crafted `na=password` is ignored, `build_offboard_steps` raises on one). A step left out is not run
and **never counts as succeeded** — unlike an "already done" tick — so `effective_requires` routes
the others around it: no delegate means the auto-reply and the transfer need only the reset; no
transfer means the reminder still needs the delegate (and says "nothing transferred"). `REQUIRES`
itself is unchanged and pinned. The left-out keys are in the frozen form and the held preview like
the ticks; ticking one step both ways is refused. The preview strikes it through with
`NOT_APPLICABLE_COST`'s line (no transfer: "deleting the account loses them") and its dependency,
auto-reply, reminder and transfer paragraphs follow what runs. The run logs one "· Doesn't apply,
left out: …" line and fills `job.not_applicable`, which never makes the panel "stopped": a routine
without them is complete. The run route records `offboard_plan` (target the leaver,
`extra.not_applicable`, a readable `extra.detail`) whenever a step is left out, so a missing transfer
reads as decided, not forgotten. With nothing left out every command is today's, byte for byte
(`test_the_default_offboarding_is_pinned_byte_for_byte`).

### Re-running after a failure
The form has one "already done" box per step (`lifecycle.STEP_NAMES`, posted as `done`; the page's
opening sentence joins the same names, in run order — it once went stale by hand). A ticked
step is not run and **counts as succeeded** for the steps that require it; the preview shows it
struck through, without a command, and the ticks are part of the frozen form (tick one after Preview
and Run refuses). All eight ticked (or every step ticked or left out) is refused ("nothing to run"). On a re-run, leave out the same steps as before. **Tick exactly the `✓` lines of the
failed run** — ticking a step that did not succeed tells the routine it did (tick the transfer and
the reminder runs without one). What each step does if run again after it succeeded (GAM 7.48.11):

| Step | Run again after it succeeded | Tick it? |
|---|---|---|
| Reset password | Harmless: `password random` makes a new password each time. | optional |
| Revoke access & sign out | Harmless: whatever app passwords and tokens are left are deleted, the backup codes are invalidated again, sessions are ended again. | optional |
| Turn off forwarding | Harmless: `forward off` when it's off changes nothing. **Leave it unticked if "Revoke access" failed** — a session left open could have switched forwarding back on. | optional |
| Set delegate | **Fails.** GAM catches the Gmail API's `alreadyExists` and reports "Add Failed" with exit 50 (`processDelegates` → `entityActionFailedWarning`, read statically from the vendored build's bytecode) — and a failed delegate stops the routine. The preview warns when the manager is already a delegate (`_delegate_warning`, a `print delegates` read), which also covers a manager who had access before offboarding started. The run's ✗ line says what to do in words, the finished panel keeps GAM's line ("… Add Failed: Delegate already exists.") in its collapsed "GAM's error", and the panel says the routine stopped. The mock refuses an add of a delegate the user already has (and any `*exists*` address) the same way, exit 50; end to end, with nothing patched, in `test_offboard_with_the_manager_already_a_delegate_stops_at_the_delegate_and_says_why`. Google's exact wording is not captured. | **yes** |
| Auto-reply | Harmless: the command names every setting (on, subject, message, every sender, no start or end date), so a re-run writes the same reply. GAM itself *merges* `vacation` into the stored settings — see Gotchas. | optional |
| Transfer Drive & Calendar | **Fails** while the first is still in progress (409 "already in progress", mock `CONFLICT409`), which also skips the reminder. After the first completes, a new one moves what the leaver still owns — normally nothing (Data Transfer API semantics, unverified live). | **yes** |
| Remove from everyone's calendars | Harmless: users without an ACL for the leaver answer "does not exist" and users without Calendar "Calendar Service/App not enabled", both tolerated. Takes as long as the first time. A sweep that timed out partway should be re-run. | optional |
| Manager reminder | **Duplicates**: `add event` without an `id` creates a second event (and emails the invitee again). | **yes** |

A failed step changed nothing, except a sweep stopped by its timeout (partly done — run it again).

## Grammar check of every step (GAM 7.48.11, re-verified 2026-09-23)
Each argv our builder emits, next to its line in the vendored `gamgui/resources/gam7/GamCommands.txt`
(line numbers at this pin). Where the grammar was ambiguous the vendored GAM build's own argument
parser was read statically (its bytecode, never run). No mismatch found.

| Step | argv we emit | Grammar | Verdict |
|---|---|---|---|
| Reset password | `update user <leaver> password random changepassword off` | `gam update user <UserItem> [ignorenullpassword] <UserAttribute>*` (5942); `<UserBasicAttribute>` (5823): `(password (random [<Integer>])\|…)`, `(changepassword\|changepasswordatnextlogin <Boolean>)` | Match. GAM generates the password; we never see it. |
| Revoke access & sign out | `user <leaver> deprovision signout` | `gam <UserTypeEntity> deprovision\|deprov [popimap] [signout] [turnoff2sv]` (7899) | Match. Per user, GAM (`deprovisionUser`, read statically) deletes every app password, invalidates the backup codes, deletes every OAuth token, then with `signout` calls `users.signOut` (as `gam <UserTypeEntity> signout`, 8938, does). A failed listing or sign-out is reported against the user (exit 50) and ends that user's remaining parts; one app password or token that fails to delete is reported and the rest go on. **Not** `turnoff2sv` — it would weaken a locked account, and nobody needs to sign in as the leaver (the manager gets delegation). **Not** `popimap` — POP/IMAP need the password, an app password or a token, all revoked here; it would add two Gmail settings writes for nothing. |
| Turn off forwarding | `user <leaver> forward off` | `gam <UserTypeEntity> forward <FalseValues>` (7998); `<FalseValues>= false\|off\|no\|disabled\|0` (22) | Match. GAM (`setForward`) sends `updateAutoForwarding` with `enabled: false` and shows the result; a user without Gmail is "Service/App not enabled", exit 73. The same builder as the Builder's "Turn off forwarding". |
| Delegate | `user <leaver> add delegate <manager>` | `gam <UserTypeEntity> create\|add delegate\|delegates [convertalias] <UserEntity>` (7910) | Match; `convertalias` optional, unused. |
| Auto-reply | `user <leaver> vacation on subject <S> message <M> html contactsonly false domainonly false start Started end NotSpecified` | `gam <UserTypeEntity> vacation [<Boolean>] [subject <String>] [<VacationMessageContent> …] [html [<Boolean>]] [contactsonly [<Boolean>]] [domainonly [<Boolean>]] [start\|startdate <Date>\|Started] [end\|enddate <Date>\|NotSpecified]` (8283-8288); `<VacationMessageContent>` ::= `(message\|textmessage\|htmlmessage <String>)\|…` | Match, in grammar order; no `formatjson`. GAM's `getYYYYMMDD` compares `Started`/`NotSpecified` case-insensitively and returns no date for them, which clears a stored one. Why every setting is named, and `html`: see Gotchas. |
| Transfer Drive + Calendar | `create datatransfer <leaver> drive,calendar <manager> all` | `gam create\|add datatransfer\|transfer <OldOwnerID> <DataTransferServiceList> <NewOwnerID> [private\|shared\|all] [release_resources] (<ParameterKey> <ParameterValue>)* [wait …]` (3598-3601) | Match; the service list is ONE element. `all` = `PRIVACY_LEVEL: PRIVATE,SHARED` (GAM's `PRIVACY_LEVEL_CHOICE_MAP`), attached by `_assignAppParameter` only to a listed app whose `transferParams` take it — Drive, not Calendar (read statically from the vendored build; GamUpdate 6.07.21 fixed it reaching every listed app). See Gotchas. |
| Calendar sweep | `all users delete calendaracls primary <leaver>` | `gam <UserTypeEntity> delete calendaracls <UserCalendarEntity> <CalendarACLRole>] <CalendarACLScopeEntity>` (6327) | Match. The grammar line lost its `[`: the role is optional, as in `calendars … delete acls [<CalendarACLRole>]` (1689) and in GAM's parser (`getChoice(…, defaultChoice=None)`, then the scope, then no extra arguments). `all users` = `<UserTypeEntity>`, `primary` = `<UserCalendarEntity>`, a bare address = `<CalendarACLScope>` (a user). |
| Manager reminder | `user <manager> add event primary summary <S> start allday <D> end allday <D+1> [description <T>] [attendee <E> sendupdates all]` | `gam <UserTypeEntity> create\|add event <UserCalendarEntity> [id <String>] <EventAttribute>+ [<EventNotificationAttribute>]` (6469); `<EventAttribute>` (6391): `summary`, `start\|starttime (allday <Date>)`, `end\|endtime (allday <Date>)`, `description`, `attendee <EmailAddress>`; `<EventNotificationAttribute>` (6459-6460): `sendupdates all\|…\|none` | Match. The end date is exclusive, so a one-day event on D. With an invitee, `sendupdates all`: GAM's `add event` defaults `sendUpdates` to `none` (`_getCalendarCreateImportUpdateEventOptions`, read statically), so until 2026-09-23 the invitee got no email, only a silent calendar entry (failure-log). |
| Close Out: remove an admin role | `delete admin <id>` | `gam delete admin <RoleAssignmentId>` (1583) | Match; the ID is `print admins`' `roleAssignmentId`. |
| Close Out: archive | `update user <leaver> archived on` | `gam update user <UserItem> <UserAttribute>*` (`archived` a PC_BOOLEAN at the 7.52.04 tag) | Match. |
| Close Out: move an alias | `update alias <alias> user <manager>` | `gam update alias\|aliases <EmailAddressEntity> user\|group\|target <UniqueID>\|<EmailAddress> [notargetverify] [waitafterdelete <Integer>]` (1621) | Match; target verified, then delete, wait 2 s, add. |
| Delete (later, user detail page) | `delete user <leaver>` | `gam delete user <UserItem> [noactionifalias]` (5964) | Match; `noactionifalias` unused (the page passes the primary address). |
| Undelete (Builder) | `undelete user <email>` | `gam undelete user <UserItem> [ou\|org\|orgunit <OrgUnitPath>]` (5965) | Match. |
| Delete gate (read) | `print datatransfers olduser <leaver>` | `gam print datatransfers\|transfers [todrive …] [olduser\|oldowner <UserItem>] …` (3603) | Match. |

## Invariants & the failure history
- **Delete gated on transfer completion (advisory).** `delete_confirm` calls
  `incomplete_transfers_for(email)` and loudly warns if a Drive/Calendar transfer is still running —
  deleting then permanently loses the un-transferred data. It is a warning + type-the-email confirm,
  **not a hard block**. A read that failed, or exited without its table (GAM prints the header even with no
  transfers: read statically from the 7.52.03 build), returns `None`, and the Users delete zone says
  "Couldn't check for a data transfer". It once returned `[]`, which read as
  "nothing pending" and offered the delete with no warning (failure-log 2026-11-18). Added in `b26da7e`.
- **Delete refused on a Vault hold or an owned secondary calendar (roadmap 2.9, SwiftGamGui's Off3).** Google
  won't delete an account on hold, and it deletes a deleted account's secondary calendars, events and all, with
  nothing to transfer them from after. `delete_confirm` reads `user L print vaultholds` and `user L print calendars
  ownedsecondary showhidden` (a read GAM skipped without a word, a refused token's titles alone and exit 0 with no "Getting Calendars for" line, is `Incomplete`, never none: failure-log 2026-11-19); anything found refuses ("Not deleted. …") and nothing is held. A read that failed is
  said as unread, never as none, and the operator may go on (Google itself refuses a held account). `delete_apply`
  reads both again: a hold or calendar since refuses, and so does a read that answered at the confirm step and
  fails now. SwiftGamGui refuses the same two; neither app refuses on a running transfer (a loud warning in both).
  Tests: `test_delete_is_refused_*`, `test_a_delete_reads_again_*`. Not run on a real account yet.
- **Calendar sweep is best-effort.** `remove_from_all_calendars` runs `all users delete calendaracls
  primary <email>` and passes `tolerate_kinds=SWEEP_TOLERATED` to `_run_write`: NOT_FOUND = that
  user never shared with the leaver; SERVICE_NOT_ENABLED = a user without Calendar ("User: x,
  Calendar Service/App not enabled", exit 73 — `all users` is every active user, so a Calendar-off
  OU or a licence without Calendar is enough); OWN_ACL = the leaver's OWN primary calendar
  (`cannotChangeOwnAcl`, exit 50). All expected, so the step still counts as success and is audited
  `ok=True, tolerated=True`. Anything else fails it: a real SCOPE_MISSING/AUTH_EXPIRED, a 403 for
  some user (PERMISSION_DENIED), an unrecognized line. Until 2026-09-23 a user without Calendar
  failed the step on every run, and every PERMISSION_DENIED line was tolerated, so a real 403 read
  as a clean sweep (failure-log). The sweep
  prints one stderr line per user, so tolerance needs **every** error line to be tolerable
  (`GAMError.kinds`, 2026-09-23): one unrecognized per-user failure among the benign lines fails the
  step and is the detail shown. Before that, the first "Does not exist" line classified the whole
  stderr `NOT_FOUND` and a partial failure was reported as success.
- **The sweep is one domain-wide call, so it gets a domain-wide timeout.** GAM visits every user in
  turn inside one process (~0.5–1 s each); under the runner's 120s default a sweep of a few hundred
  users was killed partway (failure-log 2026-09-23). `remove_from_all_calendars` passes
  `DOMAIN_WIDE_TIMEOUT` (1 h, `core/gam/runner.py`). A timeout is a plain step failure — never
  tolerated — and its log line reads "timed out after 60 min and was stopped; it may have done part
  of its work", so some users may still share with the leaver; the routine goes on to the reminder.
  The write lock is held for the whole sweep, so other writes in the app wait behind it.
- **One transfer, not two (CLAUDE.md #1 + #2).** `26eee5b` (post-mortem from a real audit log):
  offboarding fired two `create datatransfer` calls (drive, then calendar); Google DTS allows one
  in-flight transfer per user, so the second returned "409: already in progress" and was silently
  ignored. Fix: a single call with the comma-joined service list `"drive,calendar"` — a valid
  `<DataTransferServiceList>` that rides as **one argv element**. Reduced offboard from 7 steps to 6.
- **Ending access is its own step, and its failure is a failure (2026-09-23).** The sign-out used to
  run inside `reset_password` as a best-effort follow-up whose `ChangeResult` was discarded: a
  refused sign-out showed `✓ Reset password` and "complete — 6 of 6 steps succeeded" while the
  leaver's sessions stayed open, and a re-run (tick the `✓` lines) could never retry it. Reset +
  sign-out also left app passwords, backup codes, connected apps' OAuth tokens and mail forwarding
  working. Now `revoke` runs `deprovision signout` and `forward` runs `forward off`, each its own
  step; `reset_password` runs only the reset.
- The one-transfer commit also fixed the sweep misclassification: `classify_stderr` mapped "Cannot
  change your own access level" to UNKNOWN (no 403 token), so the already-present PERMISSION_DENIED tolerance never
  fired. `errors.py` mapped `cannotChangeOwnAcl` → `PERMISSION_DENIED`; since 2026-09-23 it is its own
  kind, `OWN_ACL`, and the sweep no longer tolerates PERMISSION_DENIED.

## Gotchas / mock-lies traps
- **The mock resolves a transfer's owners as GAM does:** a non-user ends the command (exit 56), the same account twice
  (an alias too) is a usage error, and a second transfer is Google's 409 under `gam_state`. Deprovisioning a suspended
  user with backup codes exits 51 after its other parts. `tests/test_mock_gam_shapes.py`, failure log 2026-11-04.
- **`set_vacation` rejects `formatjson`** (see MEMORY / the formatjson gotcha) — the mock can't catch
  that; verify against the vendored grammar `gamgui/resources/gam7/GamCommands.txt`.
- **GAM's `vacation` merges, it does not replace.** `setVacation` (read statically from the vendored
  build) reads the stored settings (`getVacation`), overwrites only the fields the command names and
  writes the result back. The auto-reply once named only on/subject/message, so a leaver who had ever
  answered only people in their organization (`restrictToDomain`) or only their contacts, or set a
  last day that is now past, kept it: customers got no auto-reply, or nobody did, and the step
  showed ✓ (failure-log 2026-09-23). `GAMCommands.set_vacation` now always sends `contactsonly
  <bool> domainonly <bool> start <date>|Started end <date>|NotSpecified` — which also fixed the user
  page's Vacation form, where unticking "Domain only" sent nothing. That form now shows the stored
  dates (`Vacation.start`/`.end`), so a blank box means "no date", not "keep a hidden one". The mock
  merges the same way when `GAM_MOCK_STATE` is set (the `gam_state` fixture), and `show vacation`
  then prints the stored settings with GAM's Start/End Date lines.
- **What the routine does not cut off.** Sign-in through a third-party identity provider (SSO)
  doesn't use the Google password: disable the user there too. Gmail filters that forward mail are
  not touched (`forward off` is the account's auto-forward setting only): look at them before the run (Builder → Users → Gmail - Filters → Show filters, a
  read). Admin roles aren't removed either (the preview warns).
- `SIGNOUTFAIL` in an address makes the mock refuse the sign-out (`signout`, and `deprovision … signout`
  after its other parts) the way a missing security scope does: "Sign Out Failed: Not Authorized to
  access this resource/api", exit 50. The deprovision handler's stdout is GAM's shape, not captured.
  `FWDFAIL` makes `forward` fail as for a user without Gmail (exit 73); `forward` also fails for a
  `missing` user now, as GAM does.
- The mock only 409s when the old-owner email contains the literal `CONFLICT409`. The `all users
  delete calendaracls` sweep succeeds by default; `OWNACL` in the address emits the exact own-ACL
  stderr (exit 50, tolerated) and `SWEEPFAIL` a scope error (not tolerated); `SWEEPBENIGN` a
  multi-user stderr where every line is tolerable (not-shared, a user without Calendar, the own ACL)
  and `SWEEPMIXED` the same plus one real per-user
  failure (not tolerated); `SWEEPSLOW` sleeps so the timeout fires. Every step's write has a strict
  handler that fails a malformed argv. It does **not** model real DTS async timing, partial
  multi-app transfer failures, or per-user calendar iteration — a green sweep/transfer test proves
  classification/argv, not that a live tenant transfers cleanly.
- **Route tests offboard fixture users** (`carol@` leaves, `alice@` takes over): the directory check
  refuses anyone else. The mock's per-user reads answer for that user (`print delegates`: Alice has
  assistant@/backup@, Carol has helpdesk@, Bob none) and fail for an address that isn't one, as GAM
  does; with `GAM_MOCK_STATE` (`gam_state`) a delegate added is listed by the next `print delegates`
  and a second add of it fails "already exists". The executor tests call `build_offboard_steps` + `run_offboard` directly, so
  they can use any address — including the mock's trigger substrings above.
- **The transfer names the Drive privacy level `all`.** GAM 7.48.11 sends `PRIVACY_LEVEL` only when
  `private|shared|all` is given (`all` = `PRIVATE,SHARED`; read from the vendored build's parser).
  Until 2026-09-23 the step gave none, leaving it to the Data Transfer API's undocumented default
  whether the files the leaver had *shared* moved — and what stays with the leaver is lost at delete,
  while the delete gate still passes on a `completed` transfer (failure-log). The mock refuses a
  privacy level on a transfer without Drive, as GAM does ("No data transfer application for key
  PRIVACY_LEVEL"). The Builder's "Transfer Drive/Calendar ownership" sends `all` too whenever Drive is in the service list (calendar alone takes no level). GAM also
  refuses a transfer to the same user (the step fails with a usage error).
- **The auto-reply is sent as HTML** (`html`), built from the text by `lifecycle.autoreply_html`: each
  line break becomes `<br/>`, `&`/`<`/`>` are escaped and a backslash is `&#92;`, so senders read
  what the preview block ("Auto-reply senders will receive") shows. Before 2026-09-23 the raw text
  went out: HTML collapsed its line breaks into one paragraph (GAM turns only the two characters `\n`
  into `<br/>`, `setVacation`) and a typed `<`/`&` was markup (failure-log). The step's `gam` line
  shows the HTML that is sent; the step summary and the auto-reply block show the text. The Builder's
  "Set vacation auto-reply" sent its message raw with `html` until 2026-09-25 (the same collapse);
  its build now runs the message through `autoreply_html` too.
- `incomplete_transfers_for` reads `overallTransferStatusCode` (falling back to `status`) and treats
  anything not `"completed"` as pending; a real tenant's status vocabulary is the source of truth.

## Testing / live-verification status
`.venv/bin/python -m pytest -q tests/test_lifecycle.py tests/test_offboard_safety.py` (offline: mock
gam + in-memory Keychain). Covered: step order/keys, the single combined-service transfer + audit
argv, the second-same-user 409 still failing hard, sweep tolerance (own-ACL, not-found, a user
without Calendar) vs. real auth errors and a per-user 403, a mixed multi-user stderr (all-tolerable vs. one real failure), the sweep's long
timeout and a timeout as a clear step failure (`test_offboard_sweep_timeout_is_a_clear_step_failure`),
the transfer's `all` privacy level (and the mock refusing one without Drive), auto-reply substitution, the auto-reply sent as the previewed text (`test_offboard_autoreply_is_sent_as_the_text_the_preview_shows`), the auto-reply not inheriting the leaver's old vacation settings (stateful
mock, `test_offboard_autoreply_does_not_inherit_the_leavers_old_vacation_settings`), reminder invitee (emailed: `sendupdates all`), `incomplete_transfers_for` filtering, the directory check
(unknown/alias/same-account blocked on preview and run, admin/suspended warnings), the frozen preview
(Run's writes = the previewed lines, `test_offboard_run_executes_exactly_the_previewed_commands`; an
edited form, a used/expired token and a directory change are refused), the dependency rules (a failed
reset / delegate / transfer against the mock's `missing` and `CONFLICT409` triggers; a refused
sign-out is a `✗` that stops nothing, `test_offboard_failed_sign_out_is_a_failed_step_that_stops_nothing`,
and the panel then isn't "complete", `test_offboard_a_refused_sign_out_is_a_failed_step_not_a_clean_run`;
forwarding turned off after the revoke, and its failure stopping nothing,
`test_offboard_turns_off_forwarding_and_a_failure_stops_nothing`), the re-run ticks
(`test_offboard_rerun_runs_only_the_steps_not_ticked_done`, the already-a-delegate warning, and the
delegate step against GAM's "already exists" end to end: preview warning from the mock's read, the
run stopping at `✗ Set delegate` with GAM's line, the ticked re-run finishing), the
unreadable-delegates warning (`test_offboard_preview_warns_when_the_leavers_delegates_cannot_be_read`),
one run per leaver (`test_offboard_refuses_a_second_run_for_a_leaver_whose_offboarding_is_running`),
and the preview's commands: each step's exact `gam` line in the page, and the previewed argv = what the mock received
(`test_offboard_preview_commands_are_what_runs`).
**Not proven offline** (the mock lies): a live DTS transfer of a real user's Drive+Calendar, the
actual per-user calendar sweep at domain scale, `deprovision signout` and `forward off`, and
`delete_user` itself. Per CLAUDE.md, these must be run against a **throwaway** account before being trusted.
**First live run (2026-10-07, GAM 7.48.14, a real leaver, plan D8):** all eight steps `ok` in Audit,
"8 of 8". Confirmed: `deprovision signout`, `forward off`, the auto-reply's `start Started end
NotSpecified`, and the single `create datatransfer … drive,calendar … all` call (accepted; completion
not recorded). The sweep visited every user and ended exit 50 on the leaver's own primary calendar,
"Cannot change your own access level" — `all users` includes the still-active leaver, so this happens
on **every** offboarding and is tolerated as `OWN_ACL` (the mock's default sweep now does the same;
`SWEEPCLEAN` keeps the exit-0 path for a leaver suspended first). The operator then worked through
the after-run checks in Google and reported every effect as expected: the transfer completed, the
manager has the mailbox, an outside sender gets the auto-reply, the sweep and the reminder did their
part. The account delete followed live on 2026-10-08 (GAM 7.48.22, from the user page, after the transfer completed): `delete user` ok. Still unproven live: the reminder with an invitee (`sendupdates all`; this run had none).

## First live run checklist
Offboarding a real user is the live test (plan D8; first run 2026-10-07, all eight `ok` — see
"Testing / live-verification status" for what it proved and what is still open). Keep this page open
for the next one: the after-run checks in Google are what remain.

**In the preview, before Run**
- The header names the right person and says "8 steps" (nothing ticked as already done).
- Look at the leaver's Gmail filters (Builder → Users → Gmail - Filters → Show filters): a filter
  that forwards mail keeps forwarding after the routine turns auto-forwarding off. Delete it by hand
  (Gmail settings, or the Admin console) if there is one. Builder → Users → Gmail - Forwarding →
  the **Show** described "Show a user's Gmail forwarding." (`show forward|forwards`; the other
  Show, "…a Gmail forwarding address…", lists the addresses mail *could* go to, whether or not
  forwarding is on) tells you whether auto-forwarding is on now, and to where — note it if so.
- Every warning is dealt with: a super-admin leaver's role revoked first (and another super admin
  exists — GamGUI refuses to offboard the admin it is connected as, since "Revoke access" would delete its own token mid-run); a manager who is already a delegate → tick
  "Set delegate"; "Couldn't read … mail delegates" → fix what it quotes (Gmail off for the leaver, a
  missing Gmail scope) and preview again, or the delegate step fails after the reset.
- Each `gam` line: the leaver everywhere, the manager in the delegate, transfer and reminder;
  `drive,calendar` as one argument, then `all`; the auto-reply block reads as senders should see it (its `gam`
  line carries the same text as HTML: `<br/>` for each line break); the reminder date and invitee.
- Expect the calendar sweep to take minutes (one call that visits every user; up to 1 h), with other
  writes in the app waiting behind it. Don't close the app mid-run: quitting stops the step in
  progress (GamGUI kills its `gam`, and Audit records that step failed, "interrupted … may have done
  part of its work") and the steps after it never run — the panel says "Offboarding interrupted" and
  lists them as "not run: interrupted", never "complete". Left the page or reloaded? The header's
  **Jobs** tray lists the run and links to its panel (or enter the same two addresses and Preview:
  it shows the running offboarding's progress instead). To halt it, use its **Stop**, which ends it
  between steps — never quit the app for that.

**After the run** — the panel should say "Offboarding complete — 8 of 8 steps succeeded"; GamGUI →
Audit shows eight `ok` records, one per step. Then check in Google, not just in GamGUI:
- Sign-in: the leaver's old password no longer works (the Admin console's admin audit log —
  Reporting → Audit and investigation — lists the password change and the sign-out). The user's
  Security panel in the Admin console lists no app passwords and no connected apps. If they sign
  in through a third-party identity provider, disable them there.
- Forwarding: the same `show forward|forwards` Show (Builder → Users → Gmail - Forwarding) says
  forwarding is off.
- Mailbox: the manager's Gmail account switcher offers the leaver's mailbox (delegation can take a
  while to appear); an email to the leaver from an account **outside your domain** (a personal
  address) gets the auto-reply — outside, because a reply limited to the organization would still
  answer a colleague. GamGUI → the user → Vacation responder shows it on, "Domain only" and
  "Contacts only" unticked and no dates.
- Transfer: the Builder's Data Transfers → Print (a read, `gam print datatransfers`, every transfer)
  shows it `completed` after ~10–25 min; the manager's My Drive then has a folder of the leaver's
  files. Then count what the leaver **still owns**: Builder → Users → Drive → Show filecounts, User =
  the leaver (a read, `gam user <leaver> show filecounts`; GAM counts only files the user owns unless
  told otherwise). Expect 0 — private and shared files both moved (`all`). Anything still counted is
  lost when the account is deleted: Print filelist (same place, same user) names it; move it by hand
  or ask before deleting. (Unverified live: whether files in the leaver's trash move.) Also check
  whether their secondary calendars are now the manager's. **Record what you find in the README's
  live-verification status.**
- Calendar sweep: a colleague who had shared a calendar with the leaver no longer lists them
  (Calendar → Settings → Share with specific people).
- Reminder: the all-day event is on the manager's calendar on the date; the invitee got an
  invitation email (`sendupdates all`) and has it on their calendar.

**If a step fails** — the panel names it, its `✗` line says why, and `–` lines were not run (the
"When a step fails" table). Nothing is half-done except a sweep stopped by its timeout.
1. Fix the cause. Auth/scope errors: re-run setup. Reset failed: check the leaver's account — nothing
   else ran. Revoke access failed: the leaver may still be signed in — usually the
   `admin.directory.user.security` scope — a client-access scope on the admin token, not delegation:
   re-run `gam oauth create`, tick "Directory API - User Security", and import again (Setup says
   whether the imported token has it); the user's page has
   "Sign out everywhere" for the sessions alone. Delegate failed: "already exists" means it's done (tick it); "does not exist" or a
   suspended account: fix the manager or leaver. Transfer 409: a transfer is already running — wait
   for `completed` (Data Transfers → Print), then tick it.
2. Tick the steps whose lines are `✓` (and any step you've decided to skip — ticked means "don't run,
   treat as done"), Preview again, check the header says "N of 8 steps", Run.
3. **Don't delete the account** until the transfer shows `completed`.

**Wrong person offboarded?** There is no undo routine. By hand: set a new password in the Admin
console; remove the delegate and turn the auto-reply off on the user's detail page; delete the
reminder event. Calendar shares removed by the sweep are gone — colleagues must re-share. A transfer
can't be reversed by a second transfer (one from the manager back would move *all* the manager's
files): move the leaver's folder back by hand.

## To do common tasks here
- **Add/reorder an offboard step:** edit `build_offboard_steps` in `core/lifecycle.py` (add an
  `OffboardStep` whose lambda calls a connector method), add the connector method + its
  `GAMCommands` argv builder if new, then update `tests/test_lifecycle.py` (order + right-method
  assertions).
- **Change what the sweep tolerates:** edit `SWEEP_TOLERATED` in `gam_connector.py` and, if a
  new stderr phrase is involved, the regex table in `core/gam/errors.py`; extend
  `tests/test_offboard_safety.py`.
- **Change the delete gate:** edit `delete_confirm`/`delete_apply` in `web/routes/users.py` (and the
  Builder's `_pending_transfers`, which warns the same way) and `incomplete_transfers_for` in the
  connector. The type-the-email confirm lives in `guard.enforce` (`typed_emails`) — keep it there, so
  every route that deletes an account gets it — and never let a read-error hard-block deletion.
- **Auto-reply wording/placeholders:** `DEFAULT_SUBJECT` / `DEFAULT_MESSAGE` and `fill_autoreply`
  (`{employee}`, `{manager}`, `{contact}`) in `core/lifecycle.py`; the text is sent through
  `autoreply_html`, so keep it plain text (markup typed there is shown, not rendered).
