# Domain: Reports / insights

**One line:** Read-only directory-insight screen ("stuff the Admin Console buries") — buckets the cached user list into security/activity/completeness findings, plus a lazy per-user storage & mail usage report and, when asked, every account's connected apps and AI agents.

**Owns invariant(s):** none directly (it is read-only; leans on inv. 1 argv-only, inv. 3 only-reads-run, inv. 9 bounded output).
**Enforcement home:** `tests/test_reports.py` (pure bucketing + usage parsing); `tests/test_command_contract.py` guards the `"report users"` grammar token. No route/live test.

## Files
- `gamgui/core/reports.py` — pure logic: `build_reports()`, `parse_usage()`, dataclasses `Report`/`UsageRow`, constants `REPORT_FIELDS`, `USAGE_PARAMS`, `INACTIVE_DAYS`. No GAM calls.
- `gamgui/web/routes/reports.py` — two GET routes: `/reports` (page) and `/reports/usage` (lazy partial).
- `gamgui/core/connectors/gam_connector.py` — `usage_report()` (the only GAM call) + `_csv_from()` helper.
- `gamgui/core/gam/commands.py` — `GAMCommands.report_users(date, params)` argv builder; `CACHE_FIELDS`.
- `gamgui/web/templates/reports.html`, `_usage_report.html` — render (autoescaped text, no `tojson`, inv. 8 not in play).
- `tests/test_reports.py` — unit tests for the pure functions.
- `gamgui/core/mail_review.py` — pure: accounts for every account the two domain-wide mail reads listed (`account_for`), forwarding that is on, delegates. `_mail_review.html`, `tests/test_mail_review.py` (see "Forwarding & mail delegates" below).
- `gamgui/core/connected_apps.py` — pure: grants grouped by app, reach and kinds of broad access, `Summary` and its sentences. Ported from SwiftGamGui's `GamEngine/ConnectedApps.swift`.
- `gamgui/web/templates/_connected_apps.html`, `tests/test_connected_apps.py`, `tests/fixtures/tokens.csv` — the panel, its tests, the mock's grants.

## How it works
`/reports` pulls the shared user cache via `st.users(stale_ok=True)` — past the 5-min TTL it renders the old list while one refresh runs behind it, and the header's "Directory as of … · Refresh" (`/reports?refresh=1`, a forced re-read) makes that visible (plan U12b) (one `gam print users` with `CACHE_FIELDS`, a superset of `REPORT_FIELDS`) and calls `build_reports(users)`, which loops once and buckets **active** users into 9 `Report`s: `no_2sv`, `inactive`, `admins`, `no_recovery`, `suspended`, plus directory-completeness `no_title`/`no_department`/`no_phone`/`no_location`. Suspended users `continue` early so they only land in the `suspended` bucket. `_parse_dt()` normalizes `lastLoginTime` (a `None`/unparseable/old time => inactive). `/reports/usage` is loaded separately (slower): the connector's `usage_report()` runs `report users date <D> parameters <p1,p2,...>` and, because Reports-API data lags ~2-3 days, walks back `date = today-2 ... today-7` (default `max_lookback=6`) until a date returns rows; `_csv_from()` strips GAM's leading progress line, `parse_usage()` converts MB->GB and sorts by quota desc, and the route caps at `[:25]`.

- **A card lists its first `REPORT_SHOWN` (50) members; `/reports/list.csv?key=<card>` has all of them** (email, name, org
  unit, suspended; formula-safe; any card's key; an unknown one is 400). Every member of every card was on the page:
  12.5 MB of HTML at 20,000 people (docs/scale.md, `tests/test_scale_invariants.py`).

## Invariants & the failure history
- **Read-only only (inv. 3):** `report users` is a usage read; nothing here mutates, so no guard/`ChangePreview` path. Do not add a write here — it would need the chokepoint (inv. 2).
- **argv-only (inv. 1):** `report_users` puts `params` as one comma-joined argv element; never shell-spliced.
- **Bounded output (inv. 9 / scale memory):** usage is truncated to 25 rows in the route; the whole page rides the in-memory user cache (added in `f7ab17b` to scale the Users list to tens of thousands) rather than re-querying.
- History: screen introduced in `8ad3047`; storage/mail usage in `b241913`; directory-completeness buckets in `b30eeb6`; `no_location` in `4a2c274`. `convertmbtogb` is intentionally **not** passed — GB is computed in `parse_usage` (`round(mb/1024,1)`), so the builder stays MB.

- **The usage date is the rows' own (failure log 2026-11-04).** GAM walks back to the newest day with data by itself, so `usage_report` reads the day from the rows' `date` column rather than naming the day it asked for.

## Connected apps and agents
A check of the whole tenant: each active person's `user <u> print tokens`, one Directory API call each, ten at once (`GAMCommands.parallel_print_tokens`, GAM's own parallel loop as the mail review uses, docs/scale.md), the people from a fresh directory read. Until 2026-11-28 it was one `print tokens` visiting each account in turn: ~2.6 hours at 20,000 people, cut off at its hour. So:
- **It reads only when asked.** `POST /reports/connected-apps/read` starts a background job (kind `connected_apps`, no Stop: one subprocess, no loop) and a second press joins the first. Loading Reports runs nothing. `tests/test_write_routes_guarded.py` lists the route as local: it reads, and keeps the result in memory.
- **It's kept in memory, for one connector.** `AppState.connected_apps` is `(apps, when)`. `activate()` drops it, and a read that ends after a switch isn't kept, so one tenant's apps can't show on another. Quitting forgets it.
- **Bounded (inv. 9).** The poll is a spinner. The finished panel renders once, naming six people per app, then "and N more". A failed read again leaves the last read showing.
- **An app's name is its maker's words**, and so can be an attacker's. It stays autoescaped, and AI is judged by whole words of the name alone: say "by name", never "is AI".
- **One person can't sink the read, and nobody read is never "no apps".** `GAMConnector._parallel_read` decides from GAM's showcmds End line for each person (`parallel_ends`): the parent exits 0 whatever its workers did, so another exit is its own failure and raises. Anyone whose worker didn't end with 0, or never ended (cut off), makes the read incomplete, kept and said so. If nobody ended with 0 and workers failed (the admin's token refused, exit 12), it raises GAM's own error with that code, never an empty read. People read but no table is `Incomplete`.
- **Its limit grows with the domain** (`parallel_timeout`, ~3 s a person a worker): about 33 minutes at 20,000 people. A cut-off stops every worker (#197) and keeps nothing; the panel says so.
- **A read that outlives its connection** says "Not kept" in the tray instead of "Done".
- **Announced only when asked.** The panel arrives by htmx after the page, so anything marked `data-announce` would be spoken on every visit. Only a poll or the press that started the read marks it.
- Not ported: the on-device model's wording. Per person (Incident's Check Account) comes with plan E1.

## Gotchas / mock-lies traps
`tests/fixtures/mock_gam.sh` matches only `report users` and dumps a **fixed 3-row CSV, ignoring `date` and `parameters`**. So live-untested here:
- The **lookback loop** in `usage_report` — the mock returns data on the first date, so the "recent dates lag, walk back" logic and the empty `{"date":"","rows":[]}` fallback never run in tests.
- A **typo'd parameter name** in `USAGE_PARAMS` still passes green (the mock never reads what you asked for). Verify names against the vendored grammar `report users ... [(fields|parameters <String>)]` in `gamgui/resources/gam7/GamCommands.txt:4781`.
- `parse_usage` keys by column **name**, so the mock's column order (which differs from `USAGE_PARAMS`) doesn't catch an ordering bug — real GAM also keys by header, so that's fine, but don't rely on the mock to prove field wiring.

## Testing / live-verification status
Connected apps: offline only, and not yet live in either app. `scripts/acceptance.py` runs it. Its live check: the apps should match the Admin console's Security → API controls → App access control (Accessed apps), and the summary's counts the list beneath it.

`.venv/bin/python -m pytest -q tests/test_reports.py` covers bucketing, suspended exclusion, never-logged-in=>inactive, and usage sort/GB conversion — all pure, offline. `test_command_contract.py` fails if a GAM bump renames a word the `report users` builder emits. The routes render against the mock (`test_users_web.py` `test_reports_page_renders` / `test_usage_report_renders` / `test_reports_requires_connection`, `test_polish.py` `test_reports_page_renders_with_mock_fixtures`). **Not covered by any test:** the connector `usage_report()` date-walk against real lag, and empty-data behavior — these need a real tenant (`report users` is read-only, so it's safe to run under `scripts/acceptance.py`).

## To do common tasks here
- **Add a directory-insight bucket:** append a list + condition in `build_reports()` (`gamgui/core/reports.py`), add its `Report(...)` to the returned list, ensure its source field is in `CACHE_FIELDS`/`REPORT_FIELDS` and on `GAMUser` (`core/gam/models.py`), then add a case to `tests/test_reports.py`; the card loop in `reports.html` is already generic.
- **Add a usage parameter:** add the `service:metric` string to `USAGE_PARAMS`, a field on `UsageRow` + its `_int(...)` in `parse_usage`, a column in `_usage_report.html`, and — because the mock won't catch a bad name — confirm the parameter exists in the vendored grammar and run it live once.
- **Change the inactivity window:** `INACTIVE_DAYS` in `core/reports.py` (threaded through as `inactive_days`).
- **Add a named report:** a `NamedReport` in `NAMED_REPORTS` with its syntax up to the first option, and the token and scope
  from GAM's glapi tables (not a guess); `tests/test_named_reports.py` checks it is one runnable read.

## More reports (roadmap 3.1)
Nine domain-wide reads the Builder already runs, named on the Reports page (`core/reports.py` `NAMED_REPORTS`): licences,
shared drives, their permissions and organizers, org units, mobile devices, group memberships, data transfers and Google's
alerts. No new parser and no new route: each row links to `/builder?cid=<id>`, which opens that command's form (the Builder
page's `cid`; an id the catalog doesn't hold opens none), where it runs, filters and exports like any read.
- **Named by syntax, not `raw.N`.** The ids move with each GAM bump, so `named_report_command` matches the command's syntax
  up to its first option and wants exactly one runnable read; `test_every_named_report_is_one_read` fails a bump that renames
  one or makes it ambiguous, and the page says "this GAM version has no single command for it" rather than open another.
- **The access each needs, from GAM's own tables** (gamlib glapi, read statically from the vendored 7.52.03 build):
  licences, org units, mobile devices, group memberships and data transfers use the **admin token** (`_CLIENT_SCOPES`, picked
  when the admin token is created); shared drives and alerts use the **service account** (`_SVCACCT_SCOPES`). For an
  admin-token read the row says whether `oauth2.txt` records the scope (`admin_scope_held`: its `.readonly` form counts; a
  token whose scopes can't be read is unknown, never "held"). Delegation can only be seen by GAM's service-account check, so a
  service-account row names its scope and says Setup lists it. Drive was already delegated; the Alert Center's `apps.alerts`
  is offered beside the devices scope (`setup.OPTIONAL_DWD_SCOPES`), never asked of verify, so only that read is refused
  without it.
- **Run here too, so it can be scheduled (plan F7a).** Each is also a one-step run on Audit runs (`audit_runs.named_run`):
  the same catalog read built bare (`print licenses`, `print orgs`, …), through `audit_read`, recorded as `read` of origin
  `named_report` with `command` = the report's key. Its one table (`NAMED_TABLE`) is the read's rows, columns in the order
  they first appear; the table's CSV is the whole read. A report is offered only with an entry in `NAMED_READS`, which holds
  what GAM's source (7.52.04) says of that read: a title always written (`key_column`), the exits that are its answer, the
  ones at which no row is an answer (`empty_rcs`: 60 for the shared drive reads, since a token Google refuses silently
  writes titles alone at 0), when no row is never an answer (`empty_why`: licences, drive members, organizers), the
  partial exits (group members: "Group: <g>, Does not exist (i/N)", 56/73, the group named and the table partial), and
  what a change since an earlier run can't tell (`change_note`: a product, a drive, an owner's name or an aged-out alert
  passed over silently), and the columns that move on their own, left out of changed-since and said beside it
  (`compare_without`: mobile's `lastSync`, alerts' `updateTime` and `metadata.updateTime`; review of #178: every phone that
  synced read as gone and new). Reports links each to its panel ("Run or schedule it"). The named `shared_drive_acls` is
  "Shared drive members", never the audit run's "Shared drive permissions": the notes that point to that run name it.
- **The mock** models each bare read as GAM prints it: `print orgs` (four titles, the root never a row; `orgs_failed` 50
  with no CSV), `print mobile` (`email` the first owner, sort titles first; `no_mobile`, `denied/mobile` 12), `print
  group-members` (six titles; `members_gone/<group>` 56), `print alerts` (`no_alerts`, `denied/alerts` 73 with no CSV,
  `alerts_token_silent` nothing at all), `print shareddrives` (with `orgUnit`, which GAM reads the org units for:
  `orgs_failed` is a traceback, no CSV), `print shareddriveacls` (the `permissions` count, then each member; a drive with no
  member left out), `print shareddriveorganizers` (every drive, its FIRST user organizer in the primary domain: GAM's
  `oneOrganizer` default, so the panel says a second one never shows); all three with `drive_token_silent`, `nodrives`,
  `acl_dropped`. `print alerts` also writes `metadata.*` and `updateTime` (`alerts_edited` moves the times alone,
  `alerts_closed` closes one). Bare `print datatransfers` lists `datatransfers_all.csv` (a row an application of a
  transfer, GAM's sort titles); no transfer is the `id` title alone (`no_transfers`, and `olduser` with none),
  `denied/datatransfers` 50 and `denied/transferapps` 61 with no CSV (review of #178: it once answered through the olduser
  branch, with titles GAM never writes alone).
- **Not run on a real domain yet**; check each by eye on its first live run.

## Inactive → suspend (roadmap 3.3, D3)
The one write on this screen. The Inactive card's **Suspend these…** posts `/reports/inactive/preview`, which:
- **reads the directory again** (`st.users(force=True)`): the card counted a cached list, and the people a suspend acts on
  are the ones this read found (`reports.inactive_to_suspend`), held under a single-use token (flow `suspend_inactive`,
  keyed on the window the preview used, posted back as `days`: the card posts none, which is 90; an audit run posts its
  own, one of `INACTIVE_WINDOWS`). Apply suspends exactly that held list, never a rebuilt one
  (`test_someone_who_went_inactive_since_the_preview_isnt_suspended`);
- **flags new hires**: Inactive includes accounts that never signed in, so anyone made inside the window, or when isn't
  known, is marked *new* and the list opens. `creationTime` is in `CACHE_FIELDS` for this (`GAMUser.creation_time`);
- **leaves the connected admin out by name**, matched by Google account ID as well as address (`connector.connected_admin`).
  The ID match needs the read to ask for `id` (`CACHE_FIELDS`; the API returns only what's named, failure-log 2026-11-19).
  An admin GamGUI can't confirm offers nothing. The chokepoint's own refusal (`cut_off_refusal` in `_run_write`) still holds
  for every write.

`/reports/inactive/apply` takes the token, then `guard.enforce(plan_suspend(held), confirm_step=True,
typed_count_above=COUNT_CONFIRM_ABOVE)`: ten or more need `confirm` typed (destructive and bulk), more than 25 the count
too. The job (`suspend_inactive`, stoppable) runs `bulk.suspend_users`: `plan_suspend` → `apply` → `_run_write` per account,
stopping at an account-wide failure (`stop_reason`); each accepted suspend is patched into the cache, and any failure drops
the cached list (a failed write's outcome isn't known). GATED in `tests/test_write_routes_guarded.py`; tests in
`tests/test_inactive_suspend.py`. **Not run on a real domain yet:** suspend itself is "not yet" in the README.

## No 2SV / No recovery → a reminder email (roadmap 3.3, D3)
The fix is the person's to make, so these two cards each carry **Email them a reminder…**: a form with a subject and a
message, starting from `reports.REMINDERS` (plain words and a link to the person's Google Security page). **Preview** posts
`/reports/remind/preview`, which reads the directory again (`st.users(force=True)`), lists the bucket's people as that read
found them (`reports.to_remind`), and holds them under a single-use token keyed on the bucket and the exact text (flow
`remind_bucket`). **Send** posts the card's live form with the token (`/reports/remind/apply`), so text edited since the
preview is refused ("The message changed after the preview"), never sent. The guard needs `confirmed=1`, and the count
typed past 25 (`COUNT_CONFIRM_ABOVE`). The job (`remind`, stoppable; the bucket rides on `job.bucket` for the panel and the
jobs tray) runs `bulk.send_reminders`: one `sendemail` per person through `_run_write` (`send_reminder_email`, audited),
from the admin GamGUI is connected as. The operator's text becomes HTML only by escaping it and keeping its line breaks
(`reminder_html`): nothing they type is markup. GATED in the tripwire; tests in `tests/test_remind_buckets.py`. **Not run on
a real domain yet:** the same `sendemail` as onboarding's confirmed welcome email, but this route hasn't sent one.

## The completeness buckets as sheets to fill in (roadmap 3.3, D3)
No title, department, phone or location: the fix is data only the organisation has, so each of those cards (when it lists
anyone) links to `/reports/fill-in.csv?key=<bucket>`, a `download` link (the app window would show a CSV as a page,
`tests/test_app_window_downloads.py`). The sheet is the card's own people, from the same cached directory, by address, in
`FILL_IN_COLUMNS`: `email`, `name` (for whoever fills it in), then `title`, `department`, `phone`, `location`, `org_unit`,
the columns bulk apply from CSV (roadmap 4.6) reads back by name. Every value goes through `csv_safe`. Only those four
buckets download (400 otherwise), and a directory that couldn't be read answers in plain text (502), never a sheet holding
only its titles, which would read as "everyone has one" (invariant 10). Tests: `tests/test_fill_in_csv.py`.

## Forwarding & mail delegates (roadmap 3.2)
Reports' panel for every active account's forwarding that is on, and every mail delegate. Since the scale work
(docs/scale.md) each is one GAM call that reads every active person in parallel: `GAMCommands.parallel_print_forward` and
`parallel_print_delegates` (`config num_threads 10 redirect csv - multiprocess csv - showcmds true gam user ~primaryEmail
print forward enabledonly` / `print delegates shownames`), the people from a fresh directory read on stdin
(`people_csv`), the limit `parallel_timeout` (~3 s a person a worker). One process visiting each in turn (`all users …`,
the old form) took ~5 hours for both at 20,000 people and was cut off at its hour, keeping nothing. Neither read takes
`formatjson` (the old trap). Each person is accounted for by `mail_review.account_for_parallel`: their worker's "Getting"
line and an End code of 0 is read; a Gmail-off warning or another code is unread; no End line, or an End with no word,
is skipped. A parent exit other than 0 is the parent's own failure (a usage error, its sign-in) and raises. The output
forms are read from GAM 7.52.05's source (MultiprocessGAMCommands, poolCallback, CSVFileQueueHandler) and modelled by
`tests/fixtures/mock_gam_loops.py`; confirmed live 2026-11-28 (every active account read in both, none skipped). One Gmail call per account each, so like connected apps it reads only when asked, as a
background job (`mail_review`, unstoppable: one read, no "between targets"), kept per connector (`AppState.mail_review`,
dropped on a switch, and not kept when the connection changed mid-read). Each row opens the person.
- **Every person the read was given is accounted for** (`mail_review.account_for_parallel`). The panel says "read X of N",
  names the unread, counts the skipped, and only says "none of the accounts read forwards" when some were.
- **The connector runs both through `run_any_exit`** (`_mail_read`) with the people on stdin: the parent exits 0 whatever
  its workers did, so any other exit is its own failure and raises. People read but no table (GAM writes the merged CSV's
  titles once anyone was read) is `Incomplete`, said in fixed words (`unread_why`), never "none".
- **Not covered, and the panel says so:** Gmail filters that forward, which `forward off` doesn't stop either; a person's
  filters are on their page.
- **The mock** answers both as GAM does: `mock_gam_loops.py` reads the `config` and `redirect` prefix in GAM's order, runs the
  strict one-person handler (`user <u> print forward enabledonly` / `print delegates shownames`) a row at a time with GAM's
  Start and End lines, and merges the rows into one CSV. Each one-person handler gives "Getting" on stderr, Gmail off by name
  (`GAM_MOCK_STATE/nogmail/<u>`, exit 73), the silent skip (`quiet/<u>`, titles alone, exit 0).
- **Confirmed live** (2026-11-28, GAM 7.52.05, the parallel form): every active account read in both reads.

## Audit runs (plan F3)
`/reports/runs` (linked from Reports): ready-made lists of reads, run when the operator asks: inactive users, shared drive
permissions, license usage, Classroom and the admin token review.
- **Files.** `core/audit_runs.py` (pure: `RUNS`, each step's argv `step_argv`, the joins and flags), `GAMConnector.audit_read`
  (the one read path), `web/routes/audit_runs.py` (page, `/start`, `/status`, `/table.csv`), `_audit_run.html`,
  `audit_runs.html`, `tests/test_audit_runs.py`, `tests/fixtures/licenses.csv`.
- **A run never writes.** Each step is a `print` read without `todrive` (`audit_read` refuses anything else before GAM runs)
  and leaves F1's record: action `read`, `extra` = `command` (`<run>/<step>`, e.g. `license_usage/licenses`), `origin`
  `audit_run`, `domain`, and `rows` or `error`, never the output. `/reports/runs/start` is LOCAL_ONLY in the guard tripwire.
  Inactive users' **Suspend these…** posts Reports' own `/reports/inactive/preview` with the run's `days` (one of
  `INACTIVE_WINDOWS`; none posted is the card's 90): the directory is read again for that window and the token is keyed on
  it, so Apply with another window is refused.
- **The job.** Kind `audit_run`, the run's key in `job.bucket`, one step per `job.record`. Stop is checked before each step:
  the step in flight finishes, the rest are `not_run`. A failed step is `unknown` and the run goes on. One of each run at a
  time (a second press joins it). Kept per connector in `AppState.audit_runs` (dropped on `activate`); a run that ends
  after a switch isn't kept.
- **Unknown, never none (invariant 10).** Any exit but 0 is unknown: `print users` that loses a page warns, writes the rows
  it had and exits 50 (doPrintUsers), and that partial table is never used. Output without the step's key column
  (`primaryEmail`, `userId`) is unknown. A directory with no account, or no seat at all, is unknown: with no product named,
  `print licenses` passes over a product Google refuses without a word or a code (doPrintLicenses, `suppressErrorMsg`).
  Every table says which step it needs and why it's unknown; its CSV answers 409 in words, never a sheet of titles.
- **Bounded (invariant 9).** The poll draws the steps only. A finished table draws `ROWS_SHOWN` (100) rows; its CSV
  (`download` link, formula-safe) is the whole of it. Each step's table is kept whole in memory for the run.
- **Joins, on Google's fields** (cited in the module docstring): Inactive is `build_reports`' bucket for the window, never
  signed in first; `new account` when `creationTime` is inside the window or missing, `admin` for `isAdmin` or
  `isDelegatedAdmin`. License usage joins `userId` (lowercased by GAM; Google: "the user's current primary email address")
  to `primaryEmail`, lowercased: seats per SKU, seats held by a `suspended` account, seats on an address the directory
  read didn't list. A directory that's unknown leaves the per-SKU counts with "unknown" in the last two columns.
- **The mock.** `print licenses` (bare only) prints `licenses.csv`; `GAM_MOCK_STATE/nolicensing` exits 15 as a token without
  the License Manager scope; `licenses_silent` is titles alone, exit 0; `licenses_partial` drops one product, exit 0 (a
  clean-looking partial read, so every license table carries the caveat). `print users` with `directory_fails` writes one
  row and exits 50.
- **Not run on a real domain yet.** `print licenses` has never run live: check the counts against Billing → Licenses on
  its first run. The directory read is the cache's own, which has.

### Shared drive permissions, Classroom, admin token review (F3, second half)
Each step says which exits are its answer (`Step.ok_rcs`) and which keep the rows with accounts GAM named as unread
(`Step.partial_rcs`; state `partial`, F1 record `partial: true`); `audit_read` takes both and returns `(rows, unread)`.
A step that reads for what an earlier step found (`step_argv(step, tables)` is None) doesn't run and is unknown.
- **Shared drive permissions:** `print shareddrives noorgunits formatjson`, `print shareddriveacls oneitemperrow
  shownopermissionsdrives true formatjson` (both as the admin, admin access; exit 60 is GAM's "no drive"), `print domains
  formatjson`, the directory. The ACL read is each drive's OWN permissions: its members, which Google's sharing guide says
  are users and groups only ("Applies to `user` or `group` only (not domains)"). So the run flags a member from outside
  the domain (an address not in `print domains`' own domains or aliases) and claims nothing about "anyone with the link"
  or a whole domain: that is the sharing of files inside a drive, which it doesn't read (review of #172, 2026-11-21; the
  first fixture invented such members). printShowSharedDriveACLs drops a drive whose permissions Google refused WITHOUT a
  word or a code, so a listed drive missing from the ACL table goes in "Drives whose members weren't read" (every drive
  dropped is GAM's 60, as for none). No row is "no drive" only at 60 (`Step.empty_rcs`): a service-account token Google
  refuses silently (`REFRESH_PERM_ERRORS`) writes the titles alone at exit 0, and `audit_read` raises `NoRowUnsaid`
  (failure-log 2026-11-21, a refused token read as no shared drive). A drive is
  flagged when every organizer is a user who is suspended, gone from the directory (or `deleted`), or being offboarded
  here ("leaving" = a key of `AppState.offboard_jobs`, an offboarding started since GamGUI opened); a group organizer isn't
  flagged; a drive with no organizer is.
- **Classroom:** `print courses states <every state> show all countsonly fields … formatjson` (owners joined by `ownerId` to
  the directory's `id`, no `owneremail`). `_getCourseAliasesMembers` counts a roster Google won't return as 0, without a
  word, so no table reads a 0 as an empty class. Stale: ACTIVE or PROVISIONED, `updateTime` over 365 days old. Read only.
- **Admin token review:** `print admins recursive` (not `types user`: with `recursive` it drops a group's row and its
  members), the directory, then `print tokens users <every holder, one comma-joined element>`: `users` is
  convertEntityToList, so suspended admins are read. A holder GAM couldn't name (its user lookup passed over forbidden,
  badRequest, backendError, systemError or serviceNotAvailable) is a row with `assignedToUnknown` True, `assignedTo` alone,
  and exit 0, a group's expanded member included: `holder_of` joins `assignedTo` to the directory's `id`, and one neither
  can name stays in "Every admin" as `ID <id>` with everything unknown, and the run isn't complete (`Finding.partial`).
  56/73 keep the rows and name the unread admin, whose apps say unknown; a 56/73 that names nobody is unknown whole.
  Flags reuse `core/connected_apps` (AI by name, broad reach). Revoking stays in Incident's previewed flow.
- **The mock:** `shared_drives.json`, `shared_drive_acls.tsv` (`nodrives` 60, `denied/drives` 50, `acl_dropped/<id>` the
  silent drop; users and groups only); `print admins recursive` (alice direct, bob through it-admins@, a service account
  row; `admin_unnamed` adds two `assignedToUnknown` rows, carol's ID and one no read names; `denied/admins` 12);
  `print tokens users` (unknown or `tokens_gone/<u>` 56, `denied/tokens` 12); `print courses … show all countsonly`
  (counts from course_participants.tsv; `roster_gone/<id>` the silent 0).
- **Not run on a real domain yet**, none of them; the Classroom run can't be until an Education domain is there.

### Schedules (plan F7a)
A run, or a named report run here, can be given a cadence per domain: it then says when it's due, on Home and on its own
panel. **Nothing runs on its own**: there is no background runner, and the run is the operator's Run button, recorded as
ever (`read`, origin `audit_run`, or `named_report` for a named report). No write, no sensitive read, no Sheet export.
- **Files.** `core/schedules.py` (cadence, due, `ScheduleStore`, `KeptRuns`, `changes_since`, `after_run`), the panel's
  `/reports/runs/schedule` and `/reports/runs/kept/delete` (both LOCAL_ONLY), `_audit_run_schedule.html`,
  `_audit_run_changes.html`, Home's "Scheduled audit runs" (`routes/home._schedules`), Setup's Remove
  (`routes/setup._forget_schedules`), `tests/test_schedules.py`.
- **Cadence and due.** `daily`, `weekly`, `monthly`. A run *counts* when every step has an answer, `partial` included
  (`RunResult.answered`); stopped, or a step unknown, doesn't. Due now when none has counted since the cadence was set;
  else due from the local day 1 day, 7 days or one calendar month (clamped to the month's last day) after the day it last
  counted. Changing the cadence keeps when it last counted. Counting records this run's time, never a later one kept: a
  time still to come (the clock was ahead) makes it due now and says to check the Mac's clock. Words: `<Title> is due` + `<Cadence>; no run of it has read every
  step since it was scheduled.` / `<Cadence>; its last run that read every step was on <Wed 18 Nov 2026>.`; not due:
  `<Cadence>, next due <day>`.
- **Kept runs.** Only a scheduled run that counts is kept: its findings (what the panel shows, never the steps' raw reads),
  in `<app data>/schedules/kept/<sha256(domain)[:24]>/<run>/<seq>-<hex>.jsonl`, a header line (each table's key, title,
  known, partial, count, kept: never its columns) then one line per kept table of its columns and rows, written under a
  temp name and renamed. Version 2: version 1 kept the columns in the header, which a flattened read (13 columns a member
  of the largest shared drive) could push past the 1 MB a header may take, and every such kept run read as broken; a
  version 1 run is still read. Named by a sequence, so the newest is the last kept whatever the
  clock said (a run kept with the clock a year ahead once sorted first forever, and survived prunes). `keep` per run: default 5, 1 to 12; a table over 50,000 rows isn't
  kept (its header says so). The oldest beyond `keep` go after each kept run and when the count is lowered; all go when the
  run is unscheduled, on Delete the kept runs, or when Setup removes the domain (unless another spelling is still listed).
- **Changed since.** Each table against the newest earlier kept run that holds it whole (known, not partial, kept) with the
  same window (`days`; 0 for every run but Inactive users). A kept run that can't be read, met before that one, stops the
  walk and says so: it may be the run to compare with. A run with any step unanswered compares nothing: a table built on
  that step can hold "unknown" cells without a partial flag (Seats per license with the directory unread). Rows compared
  whole, as a multiset: a row with any cell changed is gone and new. A table unknown or partial now, or no earlier run to
  compare with, says why and is never "no change". Each list draws 100 rows. A read whose JSON GAM flattens can grow or
  shed columns between runs (`permissions.1.*` once a drive has a second member): both tables are compared on the union
  of their columns, a cell a table lacks being "" (`_aligned`). Shared drive members and unlooked-after
  drives leave out a drive whose members GAM dropped without a word, so with any such drive (or the drive list unknown)
  both are `partial` and never compared (review of #176: a dropped drive's members read as "gone"). GAM's other silent
  skips can't be seen at all, so the licence tables and Classroom's class list carry `Finding.change_note`, shown beside
  every change: a gone seat, or a count fallen to 0, may be one it couldn't read this time. A column in
  `Finding.compare_without` is left out of both sides before the compare (`Change.left_out`), and the panel says so.
- **A schedule that can't run any more.** A schedule, or kept runs, under a key nothing here runs (a GAM bump renamed a
  named report's read, or a report was dropped) is never due: Home says "<Title> can't run here any more" and links the
  runs page's "Can't run here any more" section (`_audit_run_stranded.html`), where it can be unscheduled (its kept runs
  deleted) or, kept runs alone, deleted. `/schedule` and `/kept/delete` take such a key only when it has a schedule or
  kept runs on the active domain, checked as a whole run key (`is_run_key`) before either store is touched; giving it a
  cadence is refused. (Review of #178: it was "due" forever, and "That isn't one of the audit runs." refused both.)
- **Store rules.** `schedules.json` is read again on every look and change, its folder held by a descriptor opened
  `O_NOFOLLOW | O_DIRECTORY` (a linked `schedules/` is refused, never followed), the file opened `O_NOFOLLOW | O_NONBLOCK`
  and read only if it is a regular file of at most 1 MB (a FIFO there once would have hung the page), its temp file and
  rename made in that held folder. A kept run that isn't a regular file is listed as "It isn't a file." No file is the empty store; a read the disk
  failed is unknown, said (Home never says "Nothing is due" then) and never saved over; a file that isn't a store (not
  UTF-8, not JSON, not this shape) is moved to `schedules.json.unreadable-<time>` before an empty one starts, said on Home
  and the runs page; one that can't be moved stays, unknown, never saved over. A stored time must be finite and before
  1e11 seconds (a date can be made of it), and a kept window an int from 0 to 10,000: else not a store / not whole, never a
  crashed page. A kept run that can't be read is listed as such, never dropped. A link anywhere from the schedules folder
  down to a run's folder is refused (`StoreProblem`), never followed. One lock (`_KEEP_LOCK`) spans "still scheduled? keep,
  prune, count" in `after_run` and `set_schedule`, `delete_kept`, `forget_domain`: a run finishing as it is unscheduled, or
  its domain removed, keeps nothing. It is per process, like the other stores' locks.
- **Per domain.** Everything is keyed by the active connector's domain, lowercased: a switch shows that domain's. A run
  that ends after a switch isn't kept, as before. The poll of a running run reads no schedule. Saving a schedule or
  deleting the kept runs drops what the run on screen said of its keep; the notice says what happened instead.
- **Not run on a real domain yet**, and not seen in the app window (WKWebView): headless Chrome only. Its Delete asks
  through `hx-confirm`, as Stop does.
