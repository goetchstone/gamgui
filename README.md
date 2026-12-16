# GamGUI

[![CI](https://github.com/goetchstone/gamgui/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/goetchstone/gamgui/actions/workflows/ci.yml)
[![CodeQL](https://github.com/goetchstone/gamgui/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/goetchstone/gamgui/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/goetchstone/gamgui/badge)](https://scorecard.dev/viewer/?uri=github.com/goetchstone/gamgui)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> [!NOTE]
> A native SwiftUI version, [SwiftGamGui](https://github.com/goetchstone/SwiftGamGui), runs the same `gam` commands.

A free, local, open-source **macOS app for [GAM7](https://github.com/GAM-team/GAM)**, the Google
Workspace admin command line. The recurring admin chores get a screen, the big changes show a
preview and wait for your confirm, and every change lands in an audit log — with GAM's full reach
still underneath and your credentials in the macOS **Keychain**. Nothing runs in the cloud.

**Who it's for:** the Google Workspace admin on a Mac — often the one person who runs Workspace for
the company — who knows GAM can do it but would rather not type it, or rebuild it from memory, every
time.

**What it does** — the everyday tasks, one screen each:

- **Onboard** a hire: the account, OU, signature, groups, shared calendars, a setup checklist and a
  welcome email — one person, or a CSV of them.
- **Offboard** a leaver: reset the password, revoke access and sign out, turn off forwarding, hand the
  mailbox to a delegate, set an auto-reply, transfer Drive and calendars, remind the manager. Once the
  transfer has finished, **Close out** takes away what's left, each step picked: groups, admin roles, the
  org unit, suspend or archive, licenses, aliases to the manager, then the delete.
- **Roll out a signature** to one person, a group, an OU, a department or everyone, with a live
  preview.
- **Find anyone** in the directory; edit title and department (one person or in bulk), delegates,
  auto-replies and groups; sign out or suspend.
- **Share a calendar** so it actually appears, and see who has access to any shared calendar.
- **Groups and shared drives**: members and roles, a group's settings, and who manages each shared drive, each change
  previewed; move a folder of mixed ownership into a shared drive.
- **Respond to an incident**: check a compromised account for what an attacker changed and lock it from one preview,
  pull the logs, see who a phishing email reached and take its copies out of every mailbox, and keep the incident's
  report.
- **Audit**: 2SV gaps, inactive accounts, admins and storage in Reports, with the fix a click away; audit runs you
  can schedule (inactive users, shared drive members, license seats, admin tokens); in the Builder, any of GAM's read
  commands, filtered down to the rows that reach outside your domains.
- **Classroom**, for school domains: find a class and who is in it, and plan a roster import from your
  SIS's export (OneRoster, Clever, or any spreadsheet) as a change list you review and run with GAM
  yourself. Read only, and **untested on a real school domain**: if you run one,
  [tell us how it went](https://github.com/goetchstone/gamgui/issues/new?template=live_verification.yml).

**How to get it:** GamGUI runs on macOS, and there is an experimental Windows build. Each
[release](https://github.com/goetchstone/gamgui/releases/latest) carries a download for both. There is no release
download yet; until the first one is out, build it from source (below).

- **Mac:** `GamGUI-<version>-arm64.zip`, signed with a Developer ID and notarized by Apple, for Apple silicon Macs on
  macOS 26.6 or later (the bundled GAM's floor). Unzip it and move GamGUI.app to Applications. Check the zip against
  the `.sha256` beside it: `shasum -a 256 -c GamGUI-<version>-arm64.zip.sha256`.
- **Windows (experimental):** `GamGUI-<version>-windows-x86_64.zip`, unsigned, for Windows 10 and 11. Unzip it
  anywhere and run `GamGUI.exe`. Windows will warn that the publisher is unknown (More info, then Run anyway). Check
  the zip with `certutil -hashfile GamGUI-<version>-windows-x86_64.zip SHA256` against the `.sha256` beside it. A
  release's zip also has a GitHub build attestation, which shows the release workflow built it from the tag:
  `gh attestation verify GamGUI-<version>-windows-x86_64.zip --repo goetchstone/gamgui --signer-workflow goetchstone/gamgui/.github/workflows/release.yml --source-ref refs/tags/v<version>`.
  CI builds and tests it on every change, and each `windows-build (experimental)` run keeps one as an artifact for 14
  days (with no attestation). No one maintains it on a real Windows machine, and credentials there are protected
  less well than on a Mac (see [Security model](#security-model)). Help is welcome.

Or build it from source on your own Mac. It takes a few minutes and Python 3.10+ (macOS ships 3.9:
`brew install python@3.13` first); no Google credentials are needed to build:

```bash
git clone https://github.com/goetchstone/gamgui.git && cd gamgui
make setup && make gam && make run      # `make app` builds a standalone GamGUI.app
```

Details in [Build from source](#build-from-source).

**Your first five minutes:**

1. **Setup** imports an existing GAM install into the Keychain (on Windows, an encrypted vault) or walks you through a new one, then
   shows the one step Google makes you do by hand — domain-wide delegation, with a pre-filled
   Admin-console link — and a **Verify**.
2. Look around **Home**, **Users** and **Reports**. Reading never changes anything, and nothing in
   your domain changes until you start a change yourself; the big ones — onboarding, offboarding,
   bulk runs, deletes — show a preview first and wait for your confirm.
3. Before you rely on a write, check [Live verification status](#live-verification-status) — some
   writes have run against a real domain, others only offline.
4. Read the **[user guide](docs/guide.md)**: setup and each everyday task, with what to check before
   and after.

![Home — the connected domain, directory health at a glance, running jobs and recent failures](docs/screenshots/home.png)

![Users — fast directory search, with title and status](docs/screenshots/users.png)

![Signature designer — variables with a live preview](docs/screenshots/signatures.png)

![Calendars — find any shared calendar and manage who has access](docs/screenshots/calendars.png)

![Offboarding — a guided routine with a rendered auto-reply preview](docs/screenshots/lifecycle.png)

![Classroom — find a class and see its teachers and students, read only](docs/screenshots/classroom.png)

![Reports — the gaps at a glance, each with its fix: suspend the inactive, email a reminder, take back a suspended account's licenses](docs/screenshots/reports.png)

![Groups — a group's members and roles, and its settings, each change previewed](docs/screenshots/groups.png)

![Incident — what an attacker commonly changes on an account, and the lock, run from one preview](docs/screenshots/incident.png)

![Builder — a folder of mixed ownership into a shared drive, its files counted by owner before anything runs](docs/screenshots/builder.png)

## Status

In use against live Google Workspace tenants and kept current with GAM. The incident screens are new
and have only run offline: see
[Live verification status](#live-verification-status). Working today:

- **Setup wizard** — either **import an existing GAM install** (it auto-detects `$GAMCFGDIR`,
  `~/.gam`, and its own setup dir, shows which credential files each one holds, and moves them into
  the Keychain, or on Windows the encrypted vault) or follow the guided fresh GAM project / OAuth flow; then the manual
  domain-wide-delegation step — the scopes GamGUI uses and an Admin-console link with the client ID
  and scopes filled in, shown up front — and a verify. The domain is filled in from the admin email.
- **Users** — a fast, cached list (search name, email, title, department or org unit; sort any
  column; 15–50 a page; opening a person and coming back keeps your place) and detail, profile
  editing (title/department and the phone a signature shows — location is shown but not editable) with a bulk "set department"
  tool and **changes from a CSV** (title, department, phone and org unit for many people, each change previewed, a blank cell
  left alone, the "before" file kept as the undo), mailbox **delegates**, **vacation responders**, group membership, per-user calendar sharing
  (grant/revoke access to that person's own calendar), **sign out everywhere**, a guarded
  **suspend**, and a **move to another org unit** (the tree read when asked, from and to previewed) — one person from
  their page, or many from a group or a pasted list as a job with Stop and a retry of the ones that failed.
- **A person's licenses** — the paid seats they hold, read when asked; add one the domain holds, change one to another
  license of the same product, or remove one (typed address, refused while a data transfer from them is unfinished).
  Or take back every seat held by a suspended account as a job from Reports, each person's transfers checked first.
- **A person's Security tab** — the Chrome profiles, phones and tablets, and computers signed in with their account,
  a virtual machine marked, and a **temporary password** to hand over, shown once and changed at their next sign-in.
- **Respond to an incident** — where each account stands, what's still to do with a button on each item, and what's done, from the logs, this app's audit log or your own word.
- **The incident's report** — each number with the list behind it, every step beside the record that shows it, and the review, exported as a PDF, Markdown, text and CSVs with the evidence and its SHA-256.
- **What was left on the account** — computers, phones, apps and Apps Script projects in Check Account, with a computer blocked or the account taken off it from the same preview as the lock.
- **Who it reached and where it started** — every address an attacker's email went to, who bounced and who's still to warn, with a CSV, read from the Gmail log; and the emails from outside before the attack, for you to say which started it.
- **Kept incidents** — an incident's details, notes and every pull of the logs, kept on this computer in private files, so it opens again after a restart without reading Google.
- **Incident logs** — pull every activity log an incident needs, by account and by the attacker's address, each read whole, oldest first, with CSV exports. **Read the logs** then says where each account stands, what's still to do and what the logs show, by rules in code.
- **Incident** — check a compromised account for what an attacker changed (forwarding, filters, delegates, send-as addresses, the auto-reply,
  drafts, scheduled emails, recovery details, admin roles), and lock it from one preview with the address typed.
- **Phishing** — find every copy of an email by its Message-ID, Spam included, see who it went to, and trash the copies from
  one preview, one guarded step per mailbox with the count typed. The sender's Sent copy is kept.
- **Gmail signatures** — a scoped designer with variables, saved templates, a live preview, and
  bulk apply with a live per-user ✓/✗ feed as each signature gets set.
- **Groups** — find a group, see its members and their roles, add someone with a role, remove a member after a confirm step;
  and seven of its settings (who can post, join and see the members, outside members, moderation, web posting, history),
  each change previewed as it is and as it would be.
- **Shared drives** — find a shared drive, see its members and their roles, add a person or group with a role, change a
  member's role, or remove one, each change previewed and run only if the members haven't changed since; a drive is never
  left without a manager. Deleting someone, and Close Out, warn about each shared drive they're the only active manager of.
  The Builder moves a folder of mixed ownership into a shared drive in two steps: a move, then a copy of the files owned
  outside the domain, which Google won't move. The preview counts the files by owner first.
- **Classroom** (school domains, read only) — find any class and see its teachers and students, a person's classes
  (with a warning at offboarding when a leaver owns some), and who may create classes. **Plan an import** reads your
  SIS's roster export on this computer (OneRoster 1.1 or 1.2, Clever's CSV files, or one spreadsheet you map by its
  columns), compares it with Classroom, and hands the change list over as a review sheet and numbered CSVs for
  `gam csv`. GamGUI itself never changes Classroom. Nothing here has run on a real school domain yet.
- **Calendars** — find any shared calendar by name. The first time, click **Build index** on the
  Calendars screen: a one-time background scan of every user's calendars (minutes on a large tenant,
  with live progress). After that, name search is instant and served entirely from the local index —
  no live domain scan — and a **Rebuild** button refreshes it (deleting a calendar in the app drops
  it from the index immediately). From there: list every room/resource in the domain, list one
  person's calendars with their access role on each, see who has access and **grant or revoke it** at
  a chosen role. **Sharing also makes the calendar actually appear**, which an ACL alone does not do:
  a person is auto-subscribed, and a **group is expanded and subscribed member by member** as a
  background job with live per-member progress (a group of ten or more asks first, naming the
  count) — so nobody is left saying "you shared it but I can't see it", and you get the list of
  anyone it couldn't be added for. Also: search a calendar's events, and remove a stray event or an
  entire orphaned secondary calendar.
- **Lifecycle** — a guided **offboarding** routine (reset password → revoke access & sign out →
  turn off forwarding → delegate → auto-responder → transfer Drive & calendars → remove from
  everyone's calendars → reminder on the manager), with a live preview of the generated auto-reply
  and the exact `gam` command each step will run, optional added steps, and saved templates. Both addresses are checked against the directory,
  Run executes exactly what was previewed, a failed step stops the steps that rely on it, and a
  re-run can skip the steps that already succeeded.
- **Onboarding** — editable role templates that set up a new hire: create the account (its one-time
  password goes on a copyable, printable sheet, or Google emails it via GAM's `notify`), the role's
  OU and signature, its groups and shared calendars, a Google Tasks checklist for whoever does the
  setup, and a templated welcome email — for one person, or a CSV of hires as a background job.
- **Command Builder** — browse/search the full categorized GAM catalog (1,087 commands, 550 of them
  runnable: 35 hand-curated, the only ones that can change anything, plus 515 read-only commands
  derived from GAM's grammar); curated commands get typed slots, drag-a-user targeting, a guarded
  preview → run, sequencing (a later step can run once for each row of an earlier read; a sequence can also be saved as a `gam batch` file, audited), and results export (CSV download or straight to a Google
  Sheet). Result tables slice like grep — a live row filter plus an **External only** toggle that
  keeps just the rows referencing addresses outside your domains (primary, secondaries, aliases), both over every row of the result
  and downloadable as CSV — and clicking any address in a result offers pre-filled follow-ups
  (delegates, forwarding, vacation, signature, title/dept, reset password, suspend, delete, group
  add/remove).
- **Reports** — 2SV gaps and missing recovery (email those people a reminder, previewed first), inactive accounts
  (suspend them from there: the directory is read again, new hires are flagged, the confirm step holds exactly who it
  showed), admins, suspended accounts, and directory completeness (missing title/department/phone/location), plus a
  **storage & mail usage** panel: top users by Drive/Gmail storage with that day's sent/received counts, from the Reports API
  (which lags a few days). **Connected apps and AI agents**: every account's grants, read when you ask,
  as a summary counted by code and each app with what it may do in words and who granted it. **Audit runs**: ready-made
  reads with Stop between steps, each step's table kept and exported as CSV: inactive users for a window you pick (new
  accounts and admins flagged, then the same suspend preview), shared drive members (outside members first, drives no
  active organizer looks after), license usage (seats per license, seats on suspended accounts), Classroom (read only)
  and every admin's connected apps, suspended admins included. A run, or any of the named reports (run there too), can be
  given a **schedule** (daily, weekly or monthly,
  per domain): it then says when it's due, on Home and on its own page, and keeps its last runs' tables on this computer (a
  count you pick, at most 12) to show what's new and what's gone since. Nothing runs on its own: you press Run.
- **Audit viewer** — every guarded write, searchable with a failures-only filter and CSV export.
- **Jobs tray** — every one-step change since launch, and every background run (signatures, bulk department, onboarding CSV, offboarding,
  calendar fan-out, Builder sequence, calendar index) is listed in the header from any page, with
  its progress, its result and a link back to its panel. A running loop has a **Stop**: it finishes
  the one in hand, then ends, saying how many it didn't attempt (an offboarding asks first, and marks
  the steps after it "not run: stopped"). A signature apply or bulk department run that failed for
  some people offers **Retry the N that failed**: the same preview and confirm step, for just them
  (not past the 200 failures a job keeps). Jobs live in memory: quitting the app ends them.

> **Destructive actions are guarded — but check what has actually been proven live.** Suspend,
> account delete, calendar/event delete, a Builder data transfer, the offboarding routine, and the
> bulk jobs (department, signatures, onboarding — one hire or a CSV) all run behind a *preview →
> confirmation → audit-logged* path (typed for account and calendar delete, a destructive bulk run,
> and a signature apply to more than 25 people). The server refuses a request that skipped the
> confirmation — the page asking is not enough — and runs what the preview showed: a form edited
> after its preview has to be previewed again. Every Builder write runs only from its preview, too.
> Single-target changes on the Users, Groups and Calendars screens (a delegate, a group member, a
> calendar share) need no server-checked confirmation — a few, like removing a delegate, ask in the
> page; a calendar share to a group of ten or more, which subscribes each member, shows the member
> count and asks first. That guard is well covered by tests; what tests cannot prove is that a
> given GAM command behaves as expected against a real tenant. See
> [Live verification status](#live-verification-status) for which writes have been confirmed
> against a production domain and which have not — and run anything marked *not yet* once on a
> **throwaway user/event/calendar** before you rely on it. Account deletion is reversible
> only within Google's ~20-day window. GamGUI is provided **as-is under the MIT License, with no
> warranty — use at your own risk**; you are responsible for what you run against your own tenant.

### Live verification status

Every write is audited, so this table comes from real audit logs rather than memory. **Confirmed**
means the operation has succeeded at least once against a production Google Workspace domain. **Not
yet** means unproven: the offline suite shows the command matches GAM's grammar and the mock accepts
it, nothing more — run it once on a **throwaway** user, group or calendar before you rely on it. All
reads are confirmed but those new since (a read-only pass over the parsers ships as `scripts/acceptance.py`; last run
2026-11-12 on GAM 7.52.01, all twelve checks passing). The 2026-11-10 run was the first live one for Reports' connected
apps (`print tokens`) and a person's Security tab (Chrome profiles, phones, computers): their output parsed, but it has
not yet been compared with the Admin console. Three reads the pass doesn't
run were last confirmed separately: setup's scoped `check serviceaccount scopes …` (2026-10-02, GAM
7.48.14), and `print domains` for the Builder's External-only filter and reading the connected admin and
its granted scopes from `oauth2.txt` (2026-09-25, GAM 7.48.11). The Google Classroom reads (`print courses`, `print
course-participants`) have **never run live**: their output shapes were read from the vendored GAM build, and the
maintainer has no Workspace for Education domain to check them on. GamGUI doesn't write to Classroom at all. The audit
runs' new reads (`print licenses`, `print shareddrives`, `print shareddriveacls`, `print admins recursive`, `print tokens
users …`, `print courses … show all countsonly`) have never run live either: their columns, and the failures they pass over
without a word, were read from GAM's source at the pinned tag. The
Builder's automatic reads aren't in the pass: since #132 (2026-11-17), 32 of them build a fuller command from GAM's
grammar, and none of those 32 has run on a real domain yet. The header's domain menu (2026-11-21) runs setup's
check above and adds no GAM command, but it hasn't switched between two real domains yet. Reports' mail review, read in
parallel (`config num_threads 10 redirect csv - multiprocess csv - showcmds true gam user ~primaryEmail print forward
enabledonly`, and `print delegates shownames`), is **confirmed** (2026-11-28, GAM 7.52.05): on a real domain every active
account was read in both, none skipped or unread, so GAM's per-person End lines, each worker's "Getting" line and the
merged CSV are as the code reads them.

**Tried something on a real domain?** Tell us with the two-minute
[I tried it form](https://github.com/goetchstone/gamgui/issues/new?template=live_verification.yml): what you tried,
whether it worked, and nothing private. That is how a row below turns **confirmed**, and a Classroom report from a
school domain is the most useful one of all.

| Write | Where | Live |
|---|---|---|
| Create an account | Onboard (one hire or a CSV) | **confirmed** |
| Tasks checklist (a task list, one task per step) | Onboard | **confirmed** |
| Welcome email | Onboard | **confirmed** |
| Reminder email (No 2SV, No recovery) | Reports | not yet; the same `sendemail` as the welcome email, one per person |
| Set signature | Signatures (bulk), Users, Onboard | **confirmed** (the Builder no longer sets one: roadmap 4.1) |
| Set signatures in one call (`csv -` with the rows on stdin, after one `file - print signature` backup read) | Signatures (opt-in) | not yet: set two throwaway accounts' signatures, then Put Back |
| Keep each signature before a Signatures run replaces it (`print signature`) | Signatures | not yet: a read, run first on a throwaway |
| Put Back a kept run's signatures | Signatures | not yet: the same `signature` write, run first on a throwaway |
| Set title / department | Users (one person, or bulk *set department*), Builder | **confirmed** |
| Change from a CSV: a person's whole organizations list and phones in one `update user` | Users (bulk *change from a CSV*) | not yet: run on a throwaway account with a second organization first |
| Move to an org unit (`update org <ou> move user <email>`) | Users (one person, or many as a job) | not yet: the tenant has no org units, so the check creates one first |
| Create, rename, delete an org unit | Builder | not yet: the check creates a throwaway unit, renames it, then deletes it |
| Add, change, remove a license (`user <email> add\|update\|delete license nv:<product>:<sku>`) | Users; removal from suspended accounts as a job on Reports | not yet: needs a spare seat (`print licenses countsonly` first), run on a throwaway |
| Add group member | Groups, Users, Onboard, Builder | **confirmed** (as a member) |
| Remove group member | Groups, Users, Builder | **confirmed**; several at once (Groups, a job) is the same command, not yet run as one |
| Add delegate | Users, Offboarding, Builder | **confirmed** |
| Remove delegate | Users, Builder | **confirmed** |
| Set vacation (auto-reply) | Users, Offboarding, Builder | **confirmed**, including the explicit `contactsonly false domainonly false` and dated `start`/`end` the user page sends; and offboarding's "starts now, no end" `start Started end NotSpecified` (the first live offboarding, 2026-10-07, GAM 7.48.14) |
| Clear vacation | Users, Builder | **confirmed** |
| Reset password (it runs no sign-out: offboarding's next step does, or *Sign out everywhere*) | Offboarding, Builder | **confirmed** |
| Sign out everywhere | Users, Builder | not yet |
| Revoke access: app passwords, backup codes, OAuth tokens, and sign out (`deprovision signout`) | Offboarding | **confirmed** (the first live offboarding, 2026-10-07, GAM 7.48.14) |
| Suspend / unsuspend | Users (both), Builder (suspend), Reports (Inactive, many at once) | not yet |
| Offboarding's added steps: clear recovery, hide from the directory, IMAP off, POP off | Lifecycle | argv-identical to SwiftGamGui's confirmed runs (2026-10-16) |
| Offboarding's added steps: hand over secondary calendars, remove filters that forward | Lifecycle | not yet — not live in either app |
| Block a computer, or take an account off it | Incident | not yet — not live in either app |
| Secure an account: reset, sign-out, forwarding, IMAP and POP off, clear recovery | Incident | argv-identical to SwiftGamGui's confirmed runs |
| Secure an account: delete filters, send-as addresses, drafts and scheduled emails | Incident | not yet — not live in either app |
| Trash an email's copies, by Message-ID | Phishing | argv-identical to SwiftGamGui's confirmed runs (2026-10-19, 2026-10-23) |
| Trash an email's copies in Spam, by ID | Phishing | not yet — not live in either app |
| Set a temporary password | Users | not yet — new to both apps |
| Set the phone a signature shows | Users | argv-identical to SwiftGamGui's confirmed run (2026-10-24); changing or removing one is not yet, in either app |
| Delete an account | Users, Builder | **confirmed** (2026-10-08, GAM 7.48.22, from the user page: the offboarded leaver, after the transfer completed) |
| Undelete an account | Builder | not yet |
| Transfer Drive + calendar data | Offboarding, Builder | **confirmed**: as two calls, and the single call offboarding makes (`drive,calendar … all`) ran (the first live offboarding, 2026-10-07, GAM 7.48.14), and the operator checked the effects in Google afterwards: the transfer completed |
| Remove the leaver from everyone's calendars | Offboarding | **confirmed** the shape (the first live offboarding, 2026-10-07, GAM 7.48.14): GAM visited every user and ended, as expected, on the leaver's own calendar ("Cannot change your own access level", exit 50, tolerated); the operator checked the effects in Google afterwards |
| Add a calendar event (the manager's reminder) | Offboarding | **confirmed**; with an invitee it now adds `sendupdates all` (so they get the invitation email), not yet run live |
| Share a calendar (add an ACL) | Calendars, Users (their own calendar) | **confirmed** |
| Subscribe someone, so a shared calendar appears | Calendars, Onboard | **confirmed** |
| Share with a group, subscribing each member | Calendars | not yet — each call it makes is confirmed, the expansion is not |
| Unshare a calendar (remove an ACL) | Calendars, Users | not yet |
| Delete an event | Calendars | not yet |
| Delete a secondary calendar | Calendars | **confirmed** |
| Forwarding: add an address, forward on / off | Builder (forward off also Offboarding) | forward off **confirmed** (the first live offboarding, 2026-10-07, GAM 7.48.14); adding an address and forward on, not yet |
| Create / delete an alias | Builder | not yet |
| Create a group | Builder | not yet |
| Change a group's settings (`update group <group> <setting> <value>`) | Groups | not yet: run on a throwaway group |
| Add, re-role, remove a shared drive member (`create\|update\|delete drivefileacl shareddriveid <id> …`) | Shared drives | not yet: run on a throwaway shared drive |
| Move a folder into a shared drive, then copy what didn't move (`move drivefile` / `copy drivefile … teamdriveparentid <drive>`) | Builder | not yet: run on a throwaway folder holding a file owned outside the domain, including whether Google moves a file another person in the domain owns |
| Rename a user (`update user <u> primaryemail <new> noactionifalias`) | Builder | not yet: rename a throwaway account, confirm the old address stays as its alias, and try an alias as the account (GAM should refuse) |
| Delete a group (`delete group <g> noactionifalias`) | Builder | not yet: delete a throwaway group, after trying one of its aliases (GAM should refuse) |
| Add an admin role (`create admin <u> <role> customer\|org_unit <ou>`) | Builder | not yet: give a throwaway account a low role, read the assignment ID GAM prints, then remove it in the Admin console |
| Create and rename a shared drive (`user <u> create shareddrive <name>`, `update shareddrive shareddriveid <id> name <name>`) | Builder | not yet: create a throwaway drive, rename it, then delete it |
| Close Out: remove an admin role (`delete admin <id>`), archive (`update user <u> archived on`), move an alias to the manager (`update alias <a> user <manager>`); its group, org unit, suspend and license steps reuse those screens' writes | Lifecycle | not yet: run on a throwaway account after its transfer |
| Export a result to a Google Sheet (a new Sheet in the admin's Drive, shared with nobody) | Builder | not yet: modelled from GAM's source; needs the delegated Drive and Sheets scopes |
| A sequence exported as a batch file (`commit-batch` between steps), run by GAM's batch command | Builder (the file runs outside the app) | not yet: export two harmless reads and run the file by hand |

**A new account isn't ready at once.** On the first live onboarding (2026-09-30) the account,
groups, checklist and welcome email went through, but the signature (1 s after the create) and a
shared calendar (7 s after) were refused because Google hadn't finished setting the account up.
Onboarding now keeps those steps and retries them for about seven minutes; that retry has not yet
run live. A create refused for want of a license now says so.

**Offboarding: what is still unproven live.** The first live offboarding (2026-10-07) confirmed the
single Drive-and-calendar transfer call, the sweep of everyone's calendars, revoking access and
turning off forwarding (the table above). Still unmeasured: how long that sweep, one domain-wide call
under a 1-hour timeout, takes on a large tenant. How the routine runs — Run executes exactly the
previewed steps, a failed step stops the ones that rely on it, a re-run skips the steps ticked as
done — is proven offline only. The
[first live run checklist](docs/domains/lifecycle-offboarding.md#first-live-run-checklist) says
what to check in the preview, what to verify in Google afterwards, and how to recover from a failed
step.

## Design goals

- **Local & native** — a single bundled `.app`; no cloud service, nothing leaves your machine except
  GAM's own calls to Google (the fonts and scripts are bundled too). The
  UI is served by a loopback-only local server on a random port, gated by a per-launch token (see
  [Security model](#security-model)).
- **Secure** — secrets live in the macOS Keychain (on Windows, DPAPI-encrypted files); GAM's plaintext credential files are
  materialized into a locked-down temporary directory only for the duration of each `gam`
  invocation, then wiped. ([details](#security-model))
- **Easy but powerful** — form/table UI for the common painful tasks, full GAM power underneath.
- **Built for large domains** — one cached directory read serves every screen, tables page on the server, and every
  bulk run's live feed stays the same size however many people it touches. [docs/scale.md](docs/scale.md) has the
  numbers at 1,000, 5,000 and 20,000 people, measured offline by `scripts/scale_bench.py`, and says what still grows
  with the domain.
- **Connector-ready** — built around a connector protocol, so the Google Workspace connector is
  cleanly isolated and other systems could be added later without touching the UI.

## Architecture

```
HTMX views → FastAPI routes → Services → Connector protocol → GAMConnector
                                              → GAMRunner (subprocess)
                                              → SecretsVault (Keychain) + EphemeralConfig (temp GAMCFGDIR)
```

Wrapped in a `pywebview` native window (WKWebView on macOS, WebView2 on Windows). See [CONTRIBUTING.md](CONTRIBUTING.md) for the
layout and conventions, and [docs/builder-commands.md](docs/builder-commands.md) for the Builder
catalog.

## Security model

GAM stores credentials as plaintext files (`client_secrets.json`, `oauth2.txt`,
`oauth2service.json`) in its config dir. `oauth2service.json` can impersonate **any** user in the
domain and `oauth2.txt` is effectively an admin password, so GamGUI:

1. keeps the canonical copies in your login **Keychain** (`keyring`; not synced to iCloud);
2. materializes them into a `chmod 700` temp dir (files `chmod 600`) set as `GAMCFGDIR` only for
   each `gam` call;
3. wipes that dir on completion (success or failure) — and, because "the app quit mid-call" is the
   case that actually strands plaintext credentials, also via an `atexit` hook, a graceful-shutdown
   timeout that lets in-flight calls unwind (stopping their `gam` process, and auditing an
   interrupted write as such), and an owner-PID marker so a later run can collect a
   directory whose owning process is gone;
4. writes refreshed OAuth tokens back to the Keychain.

On Windows there is no Keychain, and Credential Manager can't hold a service-account key, so the credentials are
encrypted with DPAPI to your Windows account and kept under `%LOCALAPPDATA%\GamGUI\vault`. Another Windows user can't
read them, but any program running as you can, without a prompt. Windows has no mode bits either, so the temporary
plaintext folder is protected only by your user folder's permissions.

### Recommended setup

The standard GAM setup works, and it's what most people run. If you want a stolen laptop or a compromised account to
cost less:

- **Keep the service-account key on a YubiKey.** GAM can create the key on the device, so it never exists as a file
  (`gam yubikey resetpiv`, then `gam rotate sakey yubikey ...`). Delete the old key afterwards with
  `gam delete sakeys`.
- **Use a dedicated admin account for GAM**, with only the admin roles you need.
- **Keep the delegated scopes to the ones the setup screen lists**, and delete service-account keys you no longer
  use (`gam show sakeys` lists them).
- **Know the kill switch:** delete the service-account key in Google Cloud and revoke GAM's token for the admin
  account. That cuts off a stolen copy within minutes.

The YubiKey setup hasn't been tried with GamGUI yet; try it on your own domain before relying on it.

Beyond the credentials themselves:

- **The local server is not open to other local processes.** It binds loopback on a random port and
  requires a per-launch token — and because cookies are *not* port-scoped (so `SameSite` alone would
  treat every port on `127.0.0.1` as the same site), it also rejects cross-origin callers outright,
  and any request whose `Host` is not its own loopback port (DNS rebinding). The browser fallback
  and the length of a `gam` call have limits — see
  [SECURITY.md → Known limitations](SECURITY.md#known-limitations).
- **GAM is never invoked through a shell.** Every command is an explicit argv list built by
  `GAMCommands`; user input is always a single list element, never string-interpolated.
- **Every mutation is guarded and audited** — `guard.evaluate()` classifies risk and resolves the
  concrete affected set for a preview, `guard.enforce()` re-checks the confirmation server-side
  before the write, and the write is appended to a local audit log.
- **The vendored `gam` binary is checksum-pinned and verified fail-closed.** A release asset with no
  committed pin is refused rather than installed, since a swapped binary would inherit
  domain-wide impersonation.

## Build from source

Requirements: **Python 3.10+** and **macOS** (to run the native window; the test suite itself runs on
Linux too). No Google credentials are needed to build or test. For the experimental Windows zip, see
[Build the Windows zip](#build-the-windows-zip-experimental).

```bash
git clone <repo-url> && cd gamgui
make setup     # create .venv, install the hash-locked dev + native-window deps
make gam       # vendor the pinned GAM7 binary into gamgui/resources/gam7 (needs network)
make test      # offline test suite — uses a mock gam, no binary/credentials required
make lint      # ruff (the bug-catching rule set), mypy (core + web) and app.css freshness, as CI enforces
make css       # rebuild the UI's Tailwind CSS after a template adds a class (pinned CLI, needs network once)
make run       # launch the app (native window; without pywebview, a browser URL — dev only)
```

`make setup` builds the venv with the newest Python 3.10+ on your PATH (`python3.14` down to
`python3.10`, then `python3`). macOS's bundled `python3` is 3.9, which cannot install GamGUI; with
nothing newer, `make setup` stops and says how to get one (`brew install python@3.13` or the
python.org installer). Point it at a specific interpreter with `make setup PYTHON=python3.13`.

The venv `make setup` builds holds exactly what CI tests: it installs `requirements/dev.txt` and
`requirements/app.txt` with `pip install --require-hashes` (first a locked pip, since Python
3.10–3.12 bundle one too old for the install's `--build-constraint`), then the project itself with
`--no-deps`. That is the venv `make run` starts the app from, credentials and all, so a package
swapped on the index fails the install instead. `make setup-latest` builds the same venv from
`pyproject.toml`'s flexible ranges at their newest, with no hash checks — for trying a dependency
ahead of `make lock`, not for running against a real domain. To start from nothing, `make clean`
first: pip leaves a package that is already installed at the pinned version alone.

`make help` lists all targets. Prefer raw commands? See the `setup` target in the `Makefile` for the
locked install, then `scripts/fetch_gam.sh`, `pytest`, `python -m gamgui.app`.

The GAM7 binary is **not committed** (platform-specific, large) — `make gam` / `scripts/fetch_gam.sh`
fetches the pinned, tested version from the official releases and verifies it against the committed
checksum (the pin's source of truth is `EXPECTED_GAM_VERSION` — see "Staying current with GAM").

### Build a standalone `.app` (macOS)

```bash
make app       # PyInstaller -> dist/GamGUI.app (bundles Python + the GAM7 binary; needs network)
build/venv/bin/python scripts/check_app.py dist/GamGUI.app   # optional: CI's smoke check of the bundle
```

Running it yourself needs no Apple account. A release for other Macs is `make release`
(`scripts/release_app.sh`): from a clean tree whose app code matches the version's tag, it builds with your
**Developer ID Application** identity (secure timestamp on every binary, `gam` included), checks each binary's
signature, notarizes with a stored `notarytool` profile, staples, and writes
`dist/GamGUI-<version>-<arch>.zip` and its `.sha256` for the release. The script's header has the one-time setup.

### Build the Windows zip (experimental)

On Windows 10 or 11, with Python 3.14 from python.org and network access, run this from the repo folder in a Command
Prompt:

```bat
py -3.14 scripts\build_windows.py
```

It fetches the pinned GAM for Windows and checks its hash, installs the hash-locked dependencies into
`build\venv-windows`, freezes the app with PyInstaller, smoke-checks the result and writes
`dist\GamGUI-<version>-windows-x86_64.zip` and its `.sha256`. The zip is unsigned. CI's `windows-build` job runs the
same script on every change. When a release is published, [`release.yml`](.github/workflows/release.yml) builds the
zip from the release's tag and attaches it and its `.sha256`, with a build attestation; the Mac zip is uploaded by
hand.

### Stop the Keychain prompts

Every build is signed with the **hardened runtime** (`scripts/sign_app.sh`), so launch-time `DYLD_*`
variables can't inject code into the app or its bundled `gam`. Without a stable identity, though, the
signature is **ad-hoc**, so macOS treats each rebuild as a new identity and
re-prompts for the Keychain on every launch — and "Always Allow" never sticks. The fix (no Apple
Developer account needed — that's only for shipping the app to *other* people's Macs) is a **stable
self-signed code-signing cert** named `GamGUI Local`. Once it exists in your login keychain,
`scripts/build_app.sh` signs with it **automatically**, so your one-time **Always Allow** persists
across launches *and* rebuilds.

A downloaded release is already signed with a stable Developer ID, so this is only for a build of your
own. Switching between a download and your own build asks once per credential again: the Keychain
remembers "Always Allow" per signer.

Create it once, either way:

- **GUI:** Keychain Access → *Certificate Assistant → Create a Certificate…* → name it `GamGUI
  Local`, Identity Type **Self-Signed Root**, Certificate Type **Code Signing**.
- **CLI:**
  ```bash
  D=$(mktemp -d)
  printf '[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=GamGUI Local\n[v3]\nbasicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=critical,codeSigning\n' > "$D/c.cnf"
  openssl req -x509 -newkey rsa:2048 -keyout "$D/k.pem" -out "$D/c.pem" -days 3650 -nodes -config "$D/c.cnf"
  openssl pkcs12 -export -inkey "$D/k.pem" -in "$D/c.pem" -out "$D/id.p12" -passout pass:gamgui-local -name "GamGUI Local"
  security import "$D/id.p12" -P gamgui-local -T /usr/bin/codesign && rm -rf "$D"
  ```

Then rebuild (`make app`). The first launch still asks once **per credential** — click **Always
Allow** on each — and you won't be prompted again, even after future rebuilds. (Override the cert
name with `CODESIGN_IDENTITY=…`. The cert is local and not trusted for distribution by design — it
only quiets your own Keychain.)

The app also caches the three secrets in-process for a sliding window (default 5 min) so a burst of
actions doesn't re-prompt; tune with `GAMGUI_SECRET_CACHE_TTL` (seconds; `0` disables).

### Staying current with GAM (and not breaking on updates)

GamGUI pins a tested GAM7 version — `EXPECTED_GAM_VERSION` in `gamgui/core/gam/commands.py`, matched by
`scripts/fetch_gam.sh`. It never auto-upgrades; you bump deliberately, and three guards keep that safe:

- **Release-watch** (`.github/workflows/gam-watch.yml`, weekly) does the mechanical bump when GAM
  ships a newer version and **opens a PR** — the asset's GitHub build attestation verified (signed
  by GAM-team's release workflow on `main`, nothing else in their repo), pinned, vendored, catalog
  regenerated, suite run — in a job with a read-only token; a second job only pushes the branch and
  opens the PR. It never merges: you approve its CI runs (a PR opened by the workflow's own token
  doesn't start them), review the changelog, run the live acceptance pass, and merge once branch
  protection's required checks are green. Automatic pinning is safe *because* the attestation check gates it — no
  verified provenance, no PR — so it isn't trust-on-first-use.
- **Compat check** (`gam-compat` CI job + `tests/test_command_contract.py`) asserts every GAM
  sub-command our builders use still exists in the vendored command reference, so a renamed/removed
  command fails CI rather than your tenant; the same job runs the whole suite, which ends by checking
  every argv it sent the mock `gam` against that reference. A non-blocking `gam-latest-preview` job
  runs the sub-command check against the *newest* GAM as an early warning.
- **Runtime self-check** — if the running `gam` differs from the tested version (e.g. a
  `GAMGUI_GAM_BINARY` override in a source checkout; the packaged app ignores it), the setup
  screen shows a soft warning. It never blocks.

**To bump GAM:** the weekly workflow usually opens the PR for you. To do it by hand — or to understand
what that PR contains — `python scripts/bump_gam.py vX.Y.Z` runs steps 1–4 below as one command
(attestation-verify → pin → vendor → bump → regenerate). The manual steps, for when you want them:

1. `make gam TAG=vX.Y.Z` (or `./scripts/fetch_gam.sh --tag vX.Y.Z`) — **this first run fails by
   design.** The new release asset has no committed pin yet, so the script downloads it, prints its
   SHA-256, and exits without extracting or installing anything.
2. Add that `<sha>  <asset-name>` line to `scripts/gam_checksums.txt` — exactly as the script prints
   it. Verify the download yourself first; this line is the pin every future fetch is checked
   against, and a swapped `gam` inherits domain-wide impersonation.
3. `make gam TAG=vX.Y.Z` again — now the checksum matches the committed pin, and the binary +
   command reference are vendored into `gamgui/resources/gam7`.
4. Update `EXPECTED_GAM_VERSION` (`gamgui/core/gam/commands.py`) and `TAG` (`scripts/fetch_gam.sh`);
   `.venv/bin/python scripts/build_command_catalog.py` to regenerate the browse catalog.
5. `make test` — the command-contract, catalog-matches-grammar, and pinned-version-consistent tests
   flag any sub-command that changed or any version string left behind.
6. Skim `gamgui/resources/gam7/GamUpdate.txt` for breaking changes.
7. `.venv/bin/python scripts/acceptance.py` against a tenant — read-only; the true output-shape check.
8. Commit.

Steps 1–3 are not busywork: the fetch is fail-closed precisely so "no pin for this asset name" can
never be silently upgraded to trust-on-first-use. There is an escape hatch —
`./scripts/fetch_gam.sh --tag vX.Y.Z --allow-unpinned` installs without verifying (it isn't reachable
through `make gam`) — and it exists for CI's throwaway `gam-latest-preview` job. Never use it for a
build you intend to run against a real domain.

### Tests & CI

`pytest` is fully offline (mock gam + in-memory Keychain). CI runs it on Ubuntu and macOS across
Python 3.10, 3.12, and 3.14 — the macOS 3.14 run under a line-coverage floor (90%, `make cov`) — and
runs `ruff check` and `mypy` once. It also builds the `.app` from the pinned GAM (ad-hoc signed) and
smoke-checks the bundle without launching it, and on Windows runs the Windows-specific tests and builds the
experimental zip; see [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

**Static analysis.** CodeQL runs on every push and PR to `main`, plus weekly, over both the Python
code and the workflows themselves — configured in-tree so it is reviewable rather than hidden in
repository settings: [`.github/workflows/codeql.yml`](.github/workflows/codeql.yml) with
[`.github/codeql/codeql-config.yml`](.github/codeql/codeql-config.yml). It uses the broader
`security-extended` suite, and skips `tests/`, the vendored GAM release, and vendored browser
libraries — the config explains why for each.

**Dependencies.** CI, `make setup` and the `.app` build install Python packages only from
hash-locked files (`requirements/dev.txt`, `requirements/app.txt` and the pip that installs them,
`requirements/pip.txt`, with `pip install --require-hashes`), so a package
swapped on the index fails the install instead of shipping.
[`.github/dependabot.yml`](.github/dependabot.yml) watches those locks and the GitHub Actions weekly
and — with the dependency graph enabled — opens PRs for known CVEs. The actions are pinned by commit
SHA, not by tag, so nobody can change what CI runs by moving a tag. The vendored GAM binary is
intentionally excluded: it is pinned by SHA-256 and bumped through its own fail-closed runbook, not by
a bot. So is the Tailwind CLI that builds the UI's CSS (`scripts/tailwind_checksums.txt`).

## Email signatures

The **Signatures** screen designs one HTML signature with variables, previews it rendered for a real
person, and applies it in bulk — scoped to a single user (for testing), a group, an org unit, a
department, a location, or the whole company. It opens on a single user — the admin account GamGUI
is connected as when that is an active user, otherwise nobody chosen — so the first apply is a test
on your own signature; applying to more than 25 people asks you to type how many, and the
server checks that count too. Apply writes exactly the people and template the preview showed.
Each user's current signature is also shown *rendered* on their detail page.

**Template variables** (filled per user from the directory):
`{name}` `{first}` `{last}` `{email}` `{title}` (`{role}` is an alias) `{phone}` `{department}`
`{location}` `{ou}`. Wrap a fragment in `[[ … ]]` to drop it when a variable inside is empty — e.g.
`[[{title} · ]]` vanishes for people with no title, so one template can roll out before every profile
is filled in.

### Hosting signature images (logo, social icons)

Gmail does **not** allow inline/base64 images or Google Drive links in signatures — every image must
be a file at a **public HTTPS URL**. GamGUI is a local app and doesn't host images itself; you point
the template's `<img src="…">` at wherever you host them. Whatever host you choose, the URL must be:

- **HTTPS** and **anonymously reachable** — Gmail fetches images through its own proxy (no
  cookies/referer) and caches them. Test a URL in a private/incognito window; if it loads there,
  Gmail can fetch it.
- served with the correct **`Content-Type`** (`image/png`, …) and **no hotlink/referer protection**
  — referer-based protection is the usual cause of "the logo shows for me but not for recipients."
- **versioned by filename** when an image changes (`logo-2026.png`) — Gmail caches by URL, so
  overwriting the same name can keep serving the old one.

Size icons ~2× their display size and set explicit `width`/`height` on each `<img>`.

**Where to host — pick one:**

- **A web host you already have (simplest).** Drop the files in a public folder, e.g.
  `https://yourdomain.com/email/logo.png`. Done.
- **Google Cloud Storage** (Google-native; reuse the GCP project GAM created). Requires a **billing
  account** linked to the project — but small signature assets fall under the Always-Free tier, so
  the bill rounds to **$0**:
  1. Cloud Console → **Billing** → link a billing account to the project (if not already).
  2. **Cloud Storage → Create bucket** — globally-unique name, a US region, Standard class, Uniform
     bucket-level access.
  3. Make objects public: bucket **Permissions → Grant access → principal `allUsers` → role
     `Storage Object Viewer`**. (If your org enforces *Public access prevention*, allow it on this
     bucket.)
  4. Upload the images.
  5. Reference them at `https://storage.googleapis.com/<bucket>/<path>/logo.png`.
  (Pricing changes — confirm the current free-tier limits, but for a handful of small PNGs it is
  effectively free.)
- **GitHub + jsDelivr (free, no billing).** Commit the images to a public repo and serve them via the
  jsDelivr CDN: `https://cdn.jsdelivr.net/gh/<user>/<repo>@<branch>/path/logo.png`. CDN-fast, no card.
- **Cloudflare R2 / Amazon S3** — or any public-object store — also work.

## License

MIT — see [LICENSE](LICENSE). GamGUI drives [GAM7](https://github.com/GAM-team/GAM) (GAM-team,
Apache-2.0): the binary is fetched, not committed, and the committed command catalog is derived from
GAM's grammar, so GAM's license is in [`gamgui/resources/gam7/LICENSE`](gamgui/resources/gam7/LICENSE).
