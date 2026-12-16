# Roadmap

Where GamGUI is likely to go next. Nothing here is a commitment — it is a ranked backlog, ordered by
how much a **solo Workspace admin at a 50–5,000 person company** would actually use it, weighed
against the effort to build it on top of what already exists.

The organizing constraint: every mutation must keep going through the same chokepoint —
`GAMCommands` argv builder → `ChangePreview` → `guard.enforce()` in the apply route → audited
`_run_write()` (`guard.evaluate()` only draws the Confirm button). A feature that needs a way
around that is not on this list. See [CONTRIBUTING.md](CONTRIBUTING.md).

## First — prove the newer work on a real domain

Much of what landed since 2026-11-06 has run offline only. What's owed is the live checks, each on a throwaway
account with the operator's yes for each write. The README's
[Live verification status](README.md#live-verification-status) says which writes have run live.

Everything below is planned for both apps.

## Next — small, and each closes a real daily gap

- **Make the report buckets actionable.** `/reports` already computes the worklists that matter
  (inactive 90+ days, no 2SV, suspended, missing recovery). Every one is currently a dead end you
  can only click through one user at a time (Home counts them, too). The bulk executor, the guard,
  a job's Stop and "Retry the N that failed" already handle exactly this shape of operation.
- **Offboarding options.** "Doesn't apply" per step shipped; next: who receives the data, which services, an
  auto-reply end date, then a few common steps off by default (GAL off, groups, admin roles,
  recovery info). Kept simple on purpose: no playbooks; anything else is a Builder read.

## Then — bigger, still clearly worth it

- **Back up signatures before a bulk overwrite.** Bulk apply replaces every matched user's signature
  with no backup and no undo. Capture the previous value per user first, and offer a restore.
- **Bulk apply from CSV.** The counterpart to the CSV export that already ships. Real work arrives as
  a spreadsheet — new hires already import from one on the Onboard screen; a reorg or a phone-number
  cleanup still can't.
- **Org-unit management.** Every Workspace policy derives from the OU, and GamGUI is read-only about
  it: it displays `orgUnitPath`, buckets reports by it and places a new hire in their role's OU, but
  cannot move anyone.
- **License assign / remove / report.** Offboarding transfers Drive and sets an auto-reply but leaves
  the paid seat assigned. That is money, every month, silently.
- **Group settings** — posting permissions, moderation, who can join, external senders. The Groups
  screen manages membership only, while the actual tickets are settings.
- **Delegate & forwarding review, domain-wide.** "Who can read whose mailbox, and whose mail is
  leaving the building?" is answerable today only one user at a time, so nobody audits it.
- **Shared drives** — inventory, membership, and the orphaned-drive check before deleting a
  departing user. Also: moving a folder of mixed ownership into a shared drive as one previewed
  Builder recipe — a read that counts what will move (internal) and what must be copied (external),
  then `move drivefile … retainsourcefolders duplicatefolders merge` and `copy drivefile … recursive
  copysubfilesownedby others duplicatefolders merge` (GAM has no dry run for either).
  **Built** (members, the orphan check, a drive's file list and the folder move, as two Builder steps whose preview
  counts the folder's files by owner; 2026-11-25). What's owed is a live run on a throwaway drive and folder.
- **Google Classroom and SIS rostering, reads and planning only**, for schools on Workspace for
  Education: find a class by name or teacher, see a person's classes, warn at offboarding about classes
  they own, and compare a student information system's export (OneRoster first, then others) with
  Classroom into a change list handed over as files GAM can run. The app itself doesn't write to
  Classroom, since those writes can't be checked live here. Adapted from a community fork.
  **Built** (OneRoster 1.1 and 1.2, Clever, or a mapped spreadsheet; 2026-11-12). What's owed is a report from someone with a
  school domain, through the [I tried it form](https://github.com/goetchstone/gamgui/issues/new?template=live_verification.yml).
  Pulling straight from a SIS's API stays later.

- **Audit runs, a domain menu and due schedules** (asked 2026-11-19). The five audit runs are built
  (2026-11-20/21; not run on a real domain yet), and so are the header's domain menu (2026-11-21; not
  switched between two real domains yet) and due schedules for the runs and the named reports (2026-11-21). So is
  the Sheet export with its Files list (2026-11-21; no live export yet: the first waits on the operator's yes). A
  record for every read and the
  domain on every record; five ready-made audit runs, reads only (inactive users with a window picker,
  shared drive permissions, licence seats on suspended accounts, Classroom courses, admin tokens with
  suspended admins included); switching domains from the header; Sheet export owned by the admin and
  never shared, with a read-only list of what the app made; and schedules that only say a saved read is
  due, run on the operator's click. Nothing scheduled ever writes.

## Later

- **Grow the buildable command set — specifically the writes.** Of 1,087 catalog entries, 550 can
  run today: 35 hand-curated commands (the only ones that can *change* anything) plus 515
  grammar-derived commands auto-promoted because they are confidently read-only. The other 537 —
  every write, and anything whose risk could not be inferred with confidence — are inert, syntax
  display only. That asymmetry is the safety boundary: a command can become runnable automatically
  only if it cannot mutate, so adding write coverage stays a deliberate, reviewed act of curation.
- **Step-to-step dataflow in the sequencer**: built (2026-11-27). A later step's field can say
  `=step1.primaryEmail`: it runs once for each row of that earlier *read*, filled in at the preview, so the
  confirm still runs exactly what it showed. Only reads bind, since a change's output doesn't exist until it
  runs; a read that fell short blocks the preview.
- **Export a sequence to `gam batch`**: built (2026-11-27). A sequence's preview writes it as a batch file,
  one quoted line a step with `commit-batch` between, audited, a password refused. Not CSV: `gam csv` runs one
  command per row and a sequence's steps are different commands; many people, one command, is the Users CSV.
  Not run through a real `gam batch` yet.
- **A GAM-native fast path for signatures**: built (2026-11-27), opt-in beside the per-user loop. One call
  reads and keeps everyone's current signature, one `csv` call sets them all, the rows on GAM's standard
  input. No live ✓/✗ list and no Stop; GAM's own per-person line, never its exit, says who was set, and
  Retry runs the rest one at a time. Not run on a real domain yet.
- **Notarization**: built (2026-12-03). `make release` signs the tagged version with a Developer ID, notarizes,
  staples and zips it for the GitHub release. No release has been published with a download yet.

## Deliberate trade-offs

Two things this project does not do today. Neither is a principle, and neither is closed off: they
are simply not on the maintainer's list. The reasoning is written down so it can be argued with — and
the design should keep both *possible*, so a change here should be a decision, never a dead end you
discover later.

- **Linux builds.** Not a technical barrier: the core is portable and the test suite already runs on
  Linux in CI. Nobody has asked for it. (Windows has an experimental, unsigned build since 2026-12-12:
  CI builds and tests it, and it needs someone to maintain it on real Windows.)
- **A free-text `gam …` box.** The tempting escape hatch, and the trade-off is narrower than it
  sounds. *Reads are already open*: 515 grammar-derived read commands run today with no curation at
  all (the handful whose output is a secret or a file — backup codes, browser tokens, and every
  `get` download: Drive files and Docs, Keep attachments, ChromeOS device files, photos — are
  audited when run; SECURITY.md lists them). The line is drawn at **writes** — every command that can change something is hand-modeled, so
  a preview can show the real blast radius before you confirm, and every write lands in the audit
  log. A free-text box that could write would end that property, because the risk of an arbitrary
  command line has to be *inferred* from its verb, and the catalog itself marks some verbs
  uncertain. It could still be built safely — split into argv with `shlex` (never through a shell),
  classify, and treat anything unrecognized as destructive so it fails safe into a typed
  confirmation. That is a design worth doing on purpose rather than by accident. Ask if you want it.

## Windows (experimental)

- Attach the Windows zip to a release: built (2026-12-15), `.github/workflows/release.yml` builds it from a published
  release's tag and attaches it with a build attestation. Not yet run on a real release.
- A Job Object around GAM on Windows, so one that died still takes its workers with it (runner runbook).
- Someone to run it on real Windows: the window, a live read, a write on a throwaway.

## Verification debt

Some write paths have never run against a real tenant. That list, and what *has* been confirmed
live, is tracked in the README under
[Live verification status](README.md#live-verification-status) — it is a safety notice, not a
roadmap item, and it is the first thing to check before trusting a destructive action.
