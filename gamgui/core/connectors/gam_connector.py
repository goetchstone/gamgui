"""The Google Workspace connector — the only one implemented in the MVP.

It translates high-level operations into GAM commands (via :mod:`gamgui.core.gam.commands`), runs
them through the :class:`GAMRunner`, parses the output, and records mutations to the audit log.
The rest of the app talks to this object and never sees GAM syntax.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..audit import AuditLog, redact_secrets
from ..gam.commands import GAM_PARALLEL, GAMCommands, MessageId, Organization, Phone, build_user_query, carries_todrive, cut_off_account
from ..gam.errors import GAMError, GAMErrorKind, only_unknown_owners
from ..gam.models import (
    CalendarACL,
    CalendarEvent,
    GAMGroup,
    GAMUser,
    GroupMember,
    LicenseSeat,
    RoleAssignment,
    ResourceCalendar,
    UserCalendar,
    Vacation,
)
from ..calendar_index import IndexedCalendar
from .. import clock, signatures_fast
from ..classroom import Course, Roster, courses_from, owned_by, roster_from
from ..roster_plan import Managed, managed_from
from ..connected_apps import AppsRead, ConnectedApp, apps_from, grants_from, read_from
from ..mail_review import MailReview, account_for_parallel, delegations_from, forwarding_from
from ..gam.parser import parse_one, parse_records, table_records
from ..phishing import Incomplete, MessageCopies, MessageRecipients, SpamCopies, read_copies, read_recipients, read_spam_copies
from ..incident.check import (
    ACCOUNT_FIELDS,
    DRAFT_CAP,
    SCHEDULED_CAP,
    Account,
    AdminRole,
    Draft,
    Filter,
    Forwarding,
    ForwardingAddress,
    ScheduledSend,
    SendAs,
)
from ..incident.logs import CAP as LOG_CAP
from ..incident.logs import Row as LogRow
from ..incident.logs import rows_from as log_rows_from
from ..phones import phones_from
from ..shared_drives import Change as DriveChange
from ..shared_drives import Member as DriveMember
from ..shared_drives import FolderCount, SharedDrive, count_folder, members_from
from ..person_reads import (
    DEVICE_WRITE_NOTE,
    ChromeProfile,
    Computer,
    MobileDevice,
    ScriptProject,
    chrome_profiles_from,
    script_projects_from,
    computers_from,
    mobile_devices_from,
)
from ..gam.runner import DOMAIN_WIDE_TIMEOUT, GAMRunner
from .. import sheet_export
from ..setup import SCOPES_NOT_AUTHORIZED_RC, parse_check
from .base import (
    Capability,
    ChangePreview,
    ChangeResult,
    ConnectionStatus,
    Connector,
    ConnectorID,
    LifecycleAction,
    RiskLevel,
)
from .person import ConnectorAccount, Person

# The remediation for a write that failed before GAM could say why (no binary, a Keychain error).
_WRITE_FAILED = "Something went wrong talking to GAM. See details below."
# The keys of a `print domains` record that name a domain (a flattened CSV column ends in one of them).
_DOMAIN_KEYS = {"domainName", "domainAliasName", "parentDomainName"}

# The audit error for a write cut off by the app quitting (its job task cancelled) mid-call.
# True whether it came during the call (the runner has stopped gam) or while waiting for the write lock.
INTERRUPTED = ("interrupted (the app quit or the job was cancelled) before GAM reported a result; "
               "it may have done part of its work")

# Where a recorded catalog read was started (`extra.origin` of a `read` / `sensitive_read` record):
# the Builder's Run, or a read step of a Builder sequence. An audit run's step (plan F3) is `audit_run`, recorded by
# `audit_read`, whose `command` is the run and step (`license_usage/licenses`). Schedules add theirs.
READ_ORIGIN_BUILDER = "builder"
READ_ORIGIN_SEQUENCE = "sequence"
DIRECTORY_TIMEOUT = 900.0   # one `print users`: ~0.8 s a 500-row page live, so ~750,000 people before it is reached
SEATS_TTL = 300.0           # a licence card's seats may be this old; a change's preview always reads them again
READ_ORIGINS = (READ_ORIGIN_BUILDER, READ_ORIGIN_SEQUENCE)
READ_ORIGIN_AUDIT_RUN = "audit_run"
# A named report (F2) run on Audit runs so it can be scheduled (F7a): `command` is the report's key (`licenses`).
READ_ORIGIN_NAMED_REPORT = "named_report"
# An account GAM couldn't read and carried on past (entityUnknownWarning: "User: <u>, Does not exist (i/N)", or "Service not
# applicable" outside the domain), as `audit_read` names it; a group's members list the same way ("Group: <g>, …").
_UNREAD_ACCOUNT = re.compile(r"^\s*(?:User|Group): ([^,\s]+@[^,\s]+), (?:Does not exist|Service not applicable)", re.M)

# The per-user lines the offboarding calendar sweep expects (remove_from_all_calendars): a user who
# never shared with the leaver, a user without Calendar, the leaver's own calendar. Nothing else.
SWEEP_TOLERATED = (GAMErrorKind.NOT_FOUND, GAMErrorKind.SERVICE_NOT_ENABLED, GAMErrorKind.OWN_ACL)


# ENTITY_DOES_NOT_EXIST_RC and SERVICE_NOT_APPLICABLE_RC: entityUnknownWarning, a warning in a per-account loop.
def people_csv(emails: Sequence[str]) -> str:
    """The stdin of a parallel read (commands._in_parallel): a `primaryEmail` column, one address a row."""
    return "primaryEmail\n" + "".join(f"{e.strip()}\n" for e in emails if e.strip())


def parallel_ends(stderr: str) -> Dict[str, int]:
    """Each person's worker's exit code in a parallel read, from GAM's showcmds End lines ("<ts>,<i>/<N>,End,<rc>,gam user
    <u> …"). A person with no End line never finished."""
    ends: Dict[str, int] = {}
    for m in _PARALLEL_END.finditer(stderr or ""):
        ends[m.group(2).lower()] = int(m.group(1))
    return ends


_PARALLEL_LINE = re.compile(r"^[^,]*,\d+/\d+,(?:Start|End),")   # GAM's showcmds framing, not what GAM said
_PARALLEL_END = re.compile(r"^[^,\n]*,\d+/\d+,End,(-?\d+),gam user (\S+)(?:\s|$)", re.M)


def parallel_timeout(people: int) -> float:
    """A parallel read's limit: room for ~3 s a person a worker, past which it is cut off (and its workers with it)."""
    return 120.0 + people * 3.0 / GAM_PARALLEL


PER_USER_RCS = (0, 50, 51, 60, 73)   # phishing.PER_USER_EXIT_CODES: read the lines; any other, the read says so
NO_ENTITIES_FOUND_RC = 60   # GAM's none: `print shareddrives` wrote its titles and found no drive


class NoRowUnsaid(Incomplete):
    """An audit read wrote its titles and no row, at an exit that isn't GAM's way of saying none (``empty_rcs``): a read
    that skipped the admin silently (a token Google refused) looks the same, so it is unknown, never "none"."""


def _answered(out: str, what: str, check: str) -> str:
    """A read whose CSV header GAM prints even when nothing matches. With no output at all GAM answered nothing (a refused
    token refresh exits 0 without a word), which must never read as none: the read raises Incomplete instead."""
    if not out.strip():
        raise Incomplete(f"GAM exited without an answer, so {what} can't be told. Its sign-in may have been refused: {check}")
    return out


def _classroom_table(out: str) -> str:
    return _answered(out, "the classes", "check the admin token on Setup.")


def _csv_from(out: str) -> str:
    """Drop GAM progress lines before the CSV header (`gam report` prints status text first)."""
    lines = (out or "").split("\n")   # not splitlines(): see strip_cfgdir_noise
    for i, ln in enumerate(lines):
        if ln.lstrip().lower().startswith("email,"):
            return "\n".join(lines[i:])
    return out or ""


def _parse_signature(text: str) -> str:
    """Pull the signature body out of ``gam user X show signature`` text output.

    Format is ``Signature:`` followed by indented lines (or ``None`` when empty).
    """
    lines = (text or "").split("\n")   # not splitlines(): a body holding U+2028 or a form feed read as ending there
    body: List[str] = []
    capturing = False
    for ln in lines:
        if capturing:
            # stop at the next non-indented line (e.g. another "SendAs Address:")
            if ln.strip() and not ln.startswith(" "):
                break
            body.append(ln.strip())
        elif ln.strip().rstrip(":") == "Signature":
            capturing = True
    sig = "\n".join(body).strip()
    return "" if sig in ("", "None") else sig


def _usage_day(rows: List[Dict[str, Any]], asked: str) -> str:
    """The day a usage report's rows are from. GAM walks back to the newest day with data on its own
    (doReport, _checkDataRequiredServices, _adjustTryDate), so the day asked for can name a day the data
    isn't from; the rows' ``date`` column says. The day asked for only when no row has one."""
    return max((str(r.get("date") or "").strip() for r in rows), default="") or asked


def _require_read(cmd) -> None:
    if cmd.risk != RiskLevel.READ_ONLY:
        raise ValueError(f"{cmd.id} is not a read-only command")


# What `cut_off_refusal` reads of an account.
logger = logging.getLogger(__name__)

ACCOUNT_ID_FIELDS = ("primaryEmail", "id")
MESSAGES_TIMEOUT = 600.0    # thousands of drafts listed or deleted meet Gmail's per-user quota
LOG_TIMEOUT = 600.0         # one read of a log: GAM reads one account after another, and twenty accounts' Gmail is slow
# `update alias` tries the add 7 times on a Duplicate (doCreateUpdateAliases at the 7.57.04 tag): about 125 s of
# backoff after the delete. Killed inside it, GAM never makes the try that would put the alias back on someone.
ALIAS_MOVE_TIMEOUT = 180.0
UNANSWERED = "GAM returned nothing for this mailbox, so it may not have been read."


def _password_forms(password: str) -> List[str]:
    """Every way an echo might hold a generated password: whole, in another case, with its dashes as spaces, or any one of
    its groups, so a message quoting part of it can't reach the page or the audit log."""
    forms = {password, password.replace("-", " ")}
    forms |= {group for group in password.split("-") if group}
    return sorted(forms | {f.lower() for f in forms} | {f.upper() for f in forms}, key=len, reverse=True)


async def _told(connector: "GAMConnector", action: str, target: str, run, outcome):
    """Tell ``GAMConnector.on_write`` when a write starts and how it ended. It only listens: nothing it does can
    change or refuse the write, and the audit record stays the write's own."""
    ended = connector.on_write(action, target) if connector.on_write else None
    try:
        result = await run()
    except asyncio.CancelledError:
        if ended:
            ended(False, INTERRUPTED)
        raise
    except Exception:
        if ended:
            ended(False, _WRITE_FAILED)
        raise
    if ended:
        ended(*outcome(result))
    return result


def _watched(run_write):
    @functools.wraps(run_write)
    async def wrapper(self, action: str, target: str, *args, **kwargs) -> ChangeResult:
        return await _told(self, action, target, lambda: run_write(self, action, target, *args, **kwargs),
                           lambda result: (result.ok, result.remediation))
    return wrapper


def _runbook_outcome(result: dict) -> Tuple[bool, str]:
    if not result["tasklist_id"]:
        return False, _WRITE_FAILED
    return (False, f"{len(result['failed'])} of its tasks weren't added.") if result["failed"] else (True, "")


def _watched_runbook(build):
    @functools.wraps(build)
    async def wrapper(self, assignee: str, title: str, steps: List[str]) -> dict:
        return await _told(self, "onboard_runbook", assignee, lambda: build(self, assignee, title, steps), _runbook_outcome)
    return wrapper


def device_user_done(name: str) -> Callable[[str], str]:
    """A block or removal GAM exited 0 for, and whether it did it. GAM builds the service first and exits 0 with no word if a refreshed token was refused, and exits 0 too while Google's operation is still going
    (_performCIDeviceUserAction): neither is done, and a step that says so isn't a false "secured"."""
    def said(out: str) -> str:
        if f"Device User: {name}," not in out:
            return "GAM exited without saying it did this, so it may not have happened. Check the account again."
        if "in progress" in out:
            return "Google took this but hasn't finished it. Check the account again before counting on it."
        return ""
    return said


def drive_acl_done(drive_id: str) -> Callable[[str], str]:
    """A shared drive member change GAM exited 0 for, and whether it made it: GAM says "Drive File/Folder ID: <drive>,
    Permission ID: <id>, <done>" for each (entityActionPerformed), and nothing when it skipped the admin for a token Google
    refused, which is still exit 0."""
    def said(out: str) -> str:
        if f"Drive File/Folder ID: {drive_id}, Permission ID: " not in out:
            return "GAM exited without saying it did this, so it may not have happened. Show the drive's members again."
        return ""
    return said


def builder_done(argv: Sequence[str]) -> Optional[Callable[[str], str]]:
    """A Builder write (roadmap 5.1) GAM exited 0 for, and whether it says it did it: its line names what it changed
    (entityActionPerformed). `create admin` passed over Google's internalError at exit 0 with no line through GAM 7.56.04;
    from 7.57.04 it reports it (Create Failed, exit 50), so its check here is a defence only. None for a command with no
    such check."""
    words = [str(w).lower() for w in argv]
    if words[:2] == ["create", "admin"]:
        said, again = "Admin Role Assignment: ", "List their roles (`print admins user`) to see whether it was given."
    elif len(words) == 5 and words[0] == "user" and words[2:4] == ["create", "shareddrive"]:
        said, again = "Shared Drive ID: ", "Look for it on Shared drives before creating it again."
    elif words[:3] == ["update", "shareddrive", "shareddriveid"] and len(words) > 3:
        said, again = f"Shared Drive ID: {argv[3]}", "Look at its name on Shared drives."
    elif words[:2] == ["delete", "group"] and len(words) > 2:
        said, again = f"Group: {words[2]},", "Look for the group on Groups."
    elif words[:2] == ["update", "user"] and "primaryemail" in words and len(words) > 2:
        said, again = f"User: {words[2]},", "Look the person up on Users."
    else:
        return None

    def check(out: str) -> str:
        return "" if said.lower() in out.lower() else f"GAM exited without saying it did this, so it may not have happened. {again}"
    return check


def _says_the_scope(result: ChangeResult) -> ChangeResult:
    """Listing computers works with the devices scope's `.readonly` form, so a refusal here has its own fix."""
    if result.ok or result.kind not in (GAMErrorKind.SERVICE_NOT_ENABLED, GAMErrorKind.SCOPE_MISSING):
        return result
    return replace(result, detail=f"{DEVICE_WRITE_NOTE} {result.detail}".strip(), remediation=f"{DEVICE_WRITE_NOTE} {result.remediation}".strip())


def _rows_from_titles(out: str, column: str, unanswered: str) -> List[dict]:
    """A CSV read's rows from its titles line on: the line naming ``column``. The titles are the answer: a notice GAM
    printed before them would otherwise be read as the header, and output without them (a banner alone) would read as
    "none", so they are found here or the read is Incomplete with ``unanswered``. Split on "\\n" only, as parse_records
    does: splitlines() also breaks on U+2028 and kin, which GAM's CSV leaves raw in a cell, so a cell holding one would
    become a row of its own."""
    lines = out.split("\n")
    start = next((i for i, ln in enumerate(lines) if column in (c.strip() for c in ln.split(","))), None)
    if start is None:
        raise Incomplete(unanswered)
    return parse_records("\n".join(lines[start:]), json_column=False)


class GAMConnector(Connector):
    id = ConnectorID.GOOGLE_WORKSPACE
    capabilities = {Capability.DIRECTORY, Capability.GROUPS, Capability.MAIL}

    def __init__(self, runner: GAMRunner, domain: str, audit: Optional[AuditLog] = None) -> None:
        self.runner = runner
        self.domain = domain
        self.audit = audit or AuditLog()
        self._confirmed_admin: Optional[Tuple[str, str]] = None   # (address, ID) GAM has agreed with
        # (action, target) as a write starts; what it returns is told (ok, what to do) as it ends. See _watched.
        self.on_write: Optional[Callable[[str, str], Optional[Callable[[bool, str], None]]]] = None
        self._seats: Optional[Tuple[float, List[LicenseSeat]]] = None   # (when read, seats), for the licence card only

    # --- connection --------------------------------------------------------------------
    async def test(self) -> ConnectionStatus:
        version = ""
        try:
            version = await self.runner.version()
        except Exception as exc:  # binary missing, etc.
            return ConnectionStatus(ok=False, detail=str(exc))
        if not self.runner.vault.has_credentials(self.domain):
            return ConnectionStatus(ok=False, detail="Not configured — complete setup.", version=version)
        return ConnectionStatus(ok=True, detail="Ready.", version=version)

    # --- reads -------------------------------------------------------------------------
    async def list_users(
        self,
        search: str = "",
        include_suspended: bool = True,
        fields: Optional[Sequence[str]] = None,
    ) -> List[GAMUser]:
        query = build_user_query(search, include_suspended)
        argv = GAMCommands.print_users(query=query, fields=fields)
        # The runner's 2-minute default cut off a directory past ~75,000 people (500 a page, ~0.8 s a page), and every
        # screen that needs the list would fail with it (docs/scale.md).
        stdout = await self.runner.run_authenticated(self.domain, argv, timeout=DIRECTORY_TIMEOUT)
        return [GAMUser.from_json(r) for r in parse_records(stdout)]

    async def get_user(self, email: str, fields: Optional[Sequence[str]] = None) -> GAMUser:
        argv = GAMCommands.info_user(email, fields=fields)
        stdout = await self.runner.run_authenticated(self.domain, argv)
        return GAMUser.from_json(parse_one(stdout))

    async def primary_address(self, email: str) -> Optional[str]:
        """The primary address GAM resolves ``email`` to — an alias (any domain's) resolves to the
        account that owns it — or None when no user has it. Read-only; other failures raise."""
        try:
            return (await self.get_user(email)).primary_email
        except GAMError as exc:
            if exc.kind == GAMErrorKind.NOT_FOUND:
                return None
            raise

    async def list_groups(self) -> List[GAMGroup]:
        argv = GAMCommands.print_groups()
        stdout = await self.runner.run_authenticated(self.domain, argv)
        return [GAMGroup.from_json(r) for r in parse_records(stdout)]

    async def list_domains(self) -> List[str]:
        """Every domain the tenant's addresses can end in — primary, secondaries and their domain aliases —
        lowercased, from one ``gam print domains``. Raises as any read does."""
        stdout = await self.runner.run_authenticated(self.domain, GAMCommands.print_domains())
        found: List[str] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                for key, val in node.items():
                    if key.rsplit(".", 1)[-1] in _DOMAIN_KEYS and isinstance(val, str) and val.strip():
                        found.append(val.strip().lower())
                    else:
                        walk(val)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(parse_records(stdout))
        return list(dict.fromkeys(found))

    async def org_units(self) -> List[str]:
        """Every org unit path, the root `/` first then the rest in order (roadmap 4.2). GAM writes the CSV's titles even
        with no unit below the root; a run without them never answered, and is Incomplete, never "only /"."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_org_units())
        rows = _rows_from_titles(out, "orgUnitPath", "GAM answered without the org units, so where people can go can't be told.")
        paths = {str(r.get("orgUnitPath") or "").strip() for r in rows}
        return ["/"] + sorted(p for p in paths if p.startswith("/") and p != "/")

    async def move_user_to_org_unit(self, email: str, org_unit: str) -> ChangeResult:
        argv = GAMCommands.move_user_to_org_unit(org_unit, email)
        return await self._run_write("move_org_unit", email, argv, RiskLevel.LOW, about={"org_unit": org_unit})

    async def license_seats_cached(self) -> List[LicenseSeat]:
        """The seats for a person's licence card: the last read up to SEATS_TTL old, else a new one. The card read every
        seat in the domain on every click (docs/scale.md). Every add, swap or remove here drops them; a change's preview
        reads ``license_seats`` afresh, so nothing is decided on these."""
        if self._seats is not None and clock.now() - self._seats[0] < SEATS_TTL:
            return self._seats[1]
        started = clock.now()
        seats = await self.license_seats()
        self._seats = (started, seats)
        return seats

    async def license_seats(self) -> List[LicenseSeat]:
        """Every license seat in the domain (roadmap 4.3), the read the License usage run makes. With no product named GAM
        passes over one Google refuses without a word or a code, so a seat missing here may only be unread: the screens
        act on a seat this read found, never on one it didn't. A run without the titles never answered, and is
        Incomplete, never "no seats"; so is a seat listed without its IDs, which no write could name."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_licenses())
        seats = [LicenseSeat.from_row(r) for r in _rows_from_titles(
            out, "userId", "GAM answered without the license seats, so who holds which license can't be told.")]
        if any(not (s.user and s.product_id and s.sku_id) for s in seats):
            raise Incomplete("GAM listed a license seat without its user, product or SKU, so the seats can't be told apart.")
        return seats

    async def add_license(self, email: str, seat: LicenseSeat) -> ChangeResult:
        self._seats = None   # whatever happens, the cached seats may now be wrong
        argv = GAMCommands.add_license(email, seat.product_id, seat.sku_id)
        return await self._run_write("add_license", email, argv, RiskLevel.LOW,
                                     about={"product": seat.product_id, "sku": seat.sku_id})

    async def swap_license(self, email: str, old: LicenseSeat, new_sku_id: str) -> ChangeResult:
        self._seats = None   # whatever happens, the cached seats may now be wrong
        argv = GAMCommands.swap_license(email, old.product_id, old.sku_id, new_sku_id)
        return await self._run_write("swap_license", email, argv, RiskLevel.LOW,
                                     about={"product": old.product_id, "from_sku": old.sku_id, "sku": new_sku_id})

    async def remove_license(self, email: str, seat: LicenseSeat) -> ChangeResult:
        self._seats = None   # whatever happens, the cached seats may now be wrong
        argv = GAMCommands.remove_license(email, seat.product_id, seat.sku_id)
        return await self._run_write("remove_license", email, argv, RiskLevel.DESTRUCTIVE,
                                     about={"product": seat.product_id, "sku": seat.sku_id})

    # --- Close Out (roadmap 4.5): what a leaver still has, and taking it away ----------------
    async def groups_of(self, email: str) -> List[str]:
        """The groups ``email`` is a direct member of. GAM writes the `email` title even for none; output without it never
        answered, and is Incomplete, never "in no group" (invariant 10)."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_groups_member(email))
        rows = _rows_from_titles(out, "email", f"GAM answered without {email}'s groups, so which they're in can't be told.")
        return [str(r.get("email") or "").strip() for r in rows if "@" in str(r.get("email") or "")]

    async def role_assignments_of(self, email: str) -> List[RoleAssignment]:
        """The admin roles assigned to ``email`` directly. Without the titles the read never answered (Incomplete), and a row
        without its assignment ID could never be removed by name, so it fails the read too."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_admins(email))
        rows = _rows_from_titles(out, "roleAssignmentId", f"GAM answered without {email}'s admin roles, so which they hold can't be told.")
        roles = [RoleAssignment.from_row(r) for r in rows]
        if any(not r.id.isdigit() for r in roles):
            raise Incomplete(f"GAM listed an admin role of {email}'s without its assignment ID, so it can't be named.")
        return roles

    async def delete_admin_role(self, email: str, role: RoleAssignment) -> ChangeResult:
        argv = GAMCommands.delete_admin_role(role.id)
        return await self._run_write("delete_admin_role", email, argv, RiskLevel.DESTRUCTIVE,
                                     about={"role": role.role, "assignment": role.id})

    async def suspend_user(self, email: str) -> ChangeResult:
        return await self._run_write("suspend_user", email, GAMCommands.set_suspended(email, True), RiskLevel.DESTRUCTIVE)

    async def archive_user(self, email: str) -> ChangeResult:
        return await self._run_write("archive_user", email, GAMCommands.set_archived(email), RiskLevel.DESTRUCTIVE)

    async def move_alias(self, email: str, alias: str, to: str) -> ChangeResult:
        """Move ``alias`` from ``email`` to ``to``: GAM deletes it, then adds it there. A failure may have come after the
        delete, so its remediation says the alias may be on nobody, whatever GAM's own words were."""
        argv = GAMCommands.move_alias(alias, to)
        # `update alias` deletes it from whoever holds it now, a user or (since GAM 7.57.04) a group, so it is read as theirs
        # right before: this read is all that keeps a group's alias from being moved. A read that fails refuses too (the
        # steps before this one in a run take time, and the alias may have moved meanwhile).
        try:
            mine = {a.lower() for a in (await self.get_user(email, fields=("primaryEmail", "aliases"))).aliases}
        except Exception as exc:  # noqa: BLE001 - unread: never moved, whatever it was
            mine, why = set(), f"Couldn't read {email}'s aliases ({exc})"
        else:
            why = f"{alias} isn't {email}'s alias any more"
        if alias.lower() not in mine:
            preview = ChangePreview(connector_id=self.id, target=email, summary="Move an alias", risk=RiskLevel.DESTRUCTIVE)
            return ChangeResult(preview=preview, ok=False, detail=why,
                                remediation=f"{why}, so it wasn't moved: moving it would take it from whoever has it now.")
        result = await self._run_write("move_alias", email, argv, RiskLevel.DESTRUCTIVE, about={"alias": alias, "to": to},
                                       timeout=ALIAS_MOVE_TIMEOUT)
        if result.ok:
            return result
        return replace(result, remediation=f"{alias} may now be on nobody: GAM removes it from {email} before adding it to {to}. "
                                           f"Check {email}'s page, and add it to {to} on theirs if it's gone. {result.remediation}".strip())

    async def list_group_members(self, group: str) -> List[GroupMember]:
        argv = GAMCommands.print_group_members(group)
        stdout = await self.runner.run_authenticated(self.domain, argv)
        return [GroupMember.from_json(r) for r in parse_records(stdout)]

    async def list_delegates(self, email: str) -> List[str]:
        """Return the email addresses delegated access to ``email``'s mailbox."""
        stdout = await self.runner.run_authenticated(self.domain, GAMCommands.print_delegates(email))
        out: List[str] = []
        for rec in parse_records(stdout):
            addr = rec.get("delegateAddress") or rec.get("delegate") or rec.get("Delegate Address")
            if addr:
                out.append(str(addr))
        return out

    async def resolve(self, person: Person) -> Optional[ConnectorAccount]:
        try:
            user = await self.get_user(person.primary_email)
        except Exception:
            return None
        return ConnectorAccount(connector_id=self.id, native_id=user.primary_email, raw=user.raw)

    # --- low-risk mutations (run directly) ---------------------------------------------
    async def set_signature(self, email: str, signature: str, html: bool = True) -> ChangeResult:
        argv = GAMCommands.set_signature(email, signature, html=html)
        return await self._run_write("set_signature", email, argv, RiskLevel.LOW)

    async def create_user(self, email: str, first_name: str, last_name: str, password: str,
                          change_password: bool = True, org_unit: Optional[str] = None,
                          notify: Optional[str] = None) -> ChangeResult:
        """Create a Google Workspace account. The temp ``password`` is redacted before it is audited or
        surfaced — it only leaves the app on the printable credentials sheet, or (when ``notify`` is set)
        in the sign-in email GAM/Google sends straight to that address."""
        argv = GAMCommands.create_user(email, first_name, last_name, password, change_password, org_unit, notify)
        # "********" lands in both the password and notifypassword positions of the redacted copy.
        redacted = GAMCommands.create_user(email, first_name, last_name, "********", change_password, org_unit, notify)
        return await self._run_write("create_user", email, argv, RiskLevel.LOW, audit_argv=redacted,
                                     secrets=[password])

    async def signature_exact(self, email: str) -> str:
        """``email``'s stored Gmail signature, byte for byte ("" for none): what a signature run keeps before it overwrites
        (roadmap 4.1). GAM skips a refused token without a word (the titles alone, exit 0, no "Getting Signatures for"
        line), and a read without the person's row isn't "no signature": both raise Incomplete, never "" (invariant 10)."""
        argv = GAMCommands.print_signature(email)
        res = await self.runner.run_any_exit(self.domain, argv)
        if res.returncode != 0:
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        rows = [r for r in parse_records(res.stdout) if str(r.get("User") or "").lower() == email.strip().lower()]
        # The person's one row, whole: a cell missing from it (cut-off output reads as None) is unknown, never "".
        if len(rows) != 1 or any(v is None for v in rows[0].values()) or not signatures_fast.said_getting(res.stderr, email):
            raise Incomplete(f"GAM answered without reading {email}'s signature, so it can't be kept.")
        # GAM's titles hold no `signature` column of their own: it comes from Gmail's reply, which leaves an empty one out.
        # With the person's whole row read, no column is no signature.
        return str(rows[0].get("signature", ""))

    async def signatures_exact(self, emails: List[str]) -> Dict[str, str]:
        """Roadmap 5.4's backup read: each listed person's stored signature from one `file - print signature` run, the
        addresses on standard input. Only those read whole are in the answer (core/signatures_fast.read_signatures): a
        person missing from it is unread, never "no signature", whatever GAM's exit (a per-person failure sets it and the
        run goes on). Raises when GAM couldn't run at all."""
        if not emails:
            return {}
        res = await self.runner.run_any_exit(self.domain, GAMCommands.print_signatures_from_stdin(),
                                             timeout=max(self.runner.timeout, 5.0 * len(emails)),
                                             stdin=signatures_fast.emails_stdin(emails))
        return signatures_fast.read_signatures(res.stdout, res.stderr, emails)

    async def set_signatures_fast(self, items: List[Tuple[str, str]]) -> Tuple[ChangeResult, Set[str]]:
        """Roadmap 5.4's write: every ``(email, body)`` in one `csv -` run through ``_run_write`` (one audit record, the
        count in ``extra``, never a body: the rows go on standard input). Returns its result and the people GAM's own line
        says it set; anyone else may not have been (core/signatures_fast.updated), whatever the exit."""
        emails = [e for e, _ in items]
        said: Set[str] = set()

        def noted(out: str, _err: str) -> Dict[str, str]:
            said.update(signatures_fast.updated(out, emails))
            return {"set": str(len(said))}

        result = await self._run_write("set_signatures_fast", f"{len(items)} people", GAMCommands.set_signatures_csv(),
                                       RiskLevel.LOW, about={"count": str(len(items))},
                                       timeout=max(self.runner.timeout, 5.0 * len(items)),
                                       noted=noted, stdin=signatures_fast.rows_csv(items))
        return result, said

    async def get_signature(self, email: str) -> str:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.show_signature(email))
        return _parse_signature(out)

    async def list_user_groups(self, email: str) -> List[str]:
        """Group emails that ``email`` is a member of."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_groups_member(email))
        return [str(r.get("email")) for r in parse_records(out) if r.get("email") and "@" in str(r.get("email"))]

    async def chrome_profiles(self, email: str) -> List[ChromeProfile]:
        return chrome_profiles_from(parse_records(
            await self.runner.run_authenticated(self.domain, GAMCommands.print_chrome_profiles(email))), email)

    async def mobile_devices(self, email: str) -> List[MobileDevice]:
        return mobile_devices_from(parse_records(
            await self.runner.run_authenticated(self.domain, GAMCommands.print_mobile_devices(email))), email)

    # --- Classroom, read only (plan 2026-11-11 C1) ------------------------------------
    async def list_courses(self, teacher: str = "", student: str = "", states: Sequence[str] = (),
                           owner_email: bool = True) -> List[Course]:
        """Classes a teacher or student is in, or every class, in the given states. Raises as any read does: a person
        Classroom doesn't know is NOT_FOUND, an admin token without the Classroom scopes SCOPE_MISSING. `owner_email` off
        spares GAM a Directory read per owner (the course index, C1.3)."""
        argv = GAMCommands.print_courses(teacher=teacher, student=student, states=states, owner_email=owner_email)
        return courses_from(parse_records(await self._courses_read(argv)))

    async def _courses_read(self, argv: List[str]) -> str:
        """A `print courses` read's table. With `owneremail`, a class whose owner GAM can't look up (a deleted account) makes
        GAM warn and exit ENTITY_DOES_NOT_EXIST_RC (56) after printing every class: read as an error, one deleted owner hid
        every class, and the offboarding read said the leaver owned none (failure log 2026-11-11). Exit 56 is accepted only
        when every line GAM reported is that warning and a table came back. Those warnings with no table mean GAM found classes
        and printed none: Incomplete, never NOT_FOUND, which an owner read takes as "owns none". Anything else raises as any
        read does."""
        res = await self.runner.run_any_exit(self.domain, argv)
        if res.returncode == 56 and only_unknown_owners(res.stderr):
            if not res.stdout.strip():
                raise Incomplete("GAM found classes but printed none of them, so they can't be told. Try again.")
            return _classroom_table(res.stdout)
        if res.returncode == 0:
            return _classroom_table(res.stdout)
        raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)

    async def classroom_state(self) -> Tuple[List[Managed], List[str]]:
        """Every class in Classroom with its aliases and its people, for the roster compare (plan 2026-11-11 C3): two GAM
        runs, each a verified shape, active, not-yet-accepted and archived classes alike (an archived class GamGUI made is
        still its alias). Returns the classes and the IDs of any that couldn't be read whole."""
        states = ("active", "provisioned", "archived")
        courses = parse_records(_classroom_table(await self.runner.run_authenticated(
            self.domain, GAMCommands.print_courses(states=states, aliases=True), timeout=DOMAIN_WIDE_TIMEOUT)))
        people = parse_records(_classroom_table(await self.runner.run_authenticated(
            self.domain, GAMCommands.print_all_course_participants(states), timeout=DOMAIN_WIDE_TIMEOUT)))
        return managed_from(courses, people)

    async def courses_owned_by(self, email: str) -> List[Course]:
        """The classes ``email`` owns, in every state: what deleting the account would lose (a declined or suspended class
        too). Classroom answering that it doesn't know them as a teacher means they own none; anything else raises."""
        try:
            return owned_by(await self.list_courses(teacher=email), email)
        except GAMError as exc:
            if exc.kind is GAMErrorKind.NOT_FOUND:   # an account Classroom has never seen owns no class
                return []
            raise

    async def get_course(self, course_id: str) -> Course:
        """One class by its ID. A class that doesn't exist raises NOT_FOUND; one GAM answered without a record for it raises
        Incomplete, never reads as "no such class"."""
        argv = GAMCommands.print_courses(course_ids=[course_id])
        found = [c for c in courses_from(parse_records(await self._courses_read(argv))) if c.id == course_id]
        if not found:
            raise Incomplete("GAM answered without this class's record, so it can't be shown. Try again.")
        return found[0]

    async def course_roster(self, course_id: str) -> Roster:
        """One class's teachers and students. A roster GAM printed in a shape this can't read says so (``unreadable``)."""
        argv = GAMCommands.print_course_participants(course_id)
        return roster_from(parse_records(_classroom_table(await self.runner.run_authenticated(self.domain, argv))), course_id)

    async def computers(self, email: str) -> List[Computer]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_devices(email))
        # GAM builds the service first, and exits 0 with no word if a refreshed token was refused: a real none still prints its header. Never a false all-clear on an attacker's computer.
        out = _answered(out, "whether a computer is signed in", "check the service account on Setup.")
        return computers_from(parse_records(out), email)

    async def apps_of(self, email: str) -> List[ConnectedApp]:
        """One person's connected apps, grouped: who may read what. Revoking them is the lock's sign-out."""
        return apps_from(grants_from(parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.print_user_tokens(email)))))

    async def script_projects(self, email: str) -> List[ScriptProject]:
        argv = GAMCommands.print_script_projects(email)
        res = await self.runner.run_any_exit(self.domain, argv)
        return script_projects_from(res.returncode, res.stdout, res.stderr, argv, email)

    async def block_device_user(self, email: str, name: str) -> ChangeResult:
        return _says_the_scope(await self._run_write("block_device_user", email, GAMCommands.block_device_user(name), RiskLevel.LOW, verify=device_user_done(name)))

    async def delete_device_user(self, email: str, name: str) -> ChangeResult:
        return _says_the_scope(await self._run_write("delete_device_user", email, GAMCommands.delete_device_user(name), RiskLevel.DESTRUCTIVE, verify=device_user_done(name)))

    async def connected_apps(self, emails: Sequence[str]) -> AppsRead:
        """Each of ``emails``' connected apps and AI agents (the active people, from a fresh directory read). One Directory
        API call a person, GAM_PARALLEL at once (docs/scale.md): one process visiting each in turn took ~2.6 hours at
        20,000 people and was cut off at its hour. A person whose worker didn't end cleanly (``parallel_ends``) makes the
        read incomplete, kept and said so, never "no apps" for them; the parent's own failure raises. Worked out off the
        event loop: on a large tenant this is hundreds of thousands of rows."""
        out, complete = await self._parallel_read(GAMCommands.parallel_print_tokens(), emails, "apps")
        return await asyncio.to_thread(lambda: read_from(parse_records(out) if out.strip() else [], complete))

    async def _parallel_read(self, argv: List[str], emails: Sequence[str], what: str) -> Tuple[str, bool]:
        """A parallel read's merged CSV, and whether every person's worker ended with 0. The parent exits 0 whatever its
        workers did, so any other exit is its own failure and raises; people ended cleanly but no table (GAM writes the
        merged titles once anyone ran) is Incomplete, never "none"."""
        res = await self.runner.run_any_exit(self.domain, argv, timeout=parallel_timeout(len(emails)),
                                             stdin=people_csv(emails))
        if res.returncode != 0:
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        ends = parallel_ends(res.stderr)
        people = {e.strip().lower() for e in emails if e.strip()}
        failed = sorted(rc for e, rc in ends.items() if e in people and rc != 0)
        if people and not any(ends.get(e) == 0 for e in people) and failed:
            # Nobody read and their workers failed (the admin's token refused, say): GAM's own failure, never an empty read.
            said = "\n".join(ln for ln in res.stderr.splitlines() if not _PARALLEL_LINE.match(ln))
            raise GAMError.from_run(max(set(failed), key=failed.count), said, argv, stdout=res.stdout)
        complete = all(ends.get(e) == 0 for e in people)
        if any(ends.get(e) == 0 for e in people) and not res.stdout.strip():
            raise Incomplete(f"GAM read people's {what} but wrote no table, so it can't be told.")
        return res.stdout, complete

    async def mail_review(self, emails: Sequence[str]) -> MailReview:
        """Reports' mail review (roadmap 3.2): the forwarding that is on, and every mail delegate, of each of ``emails`` (the
        active people, from a fresh directory read). Two reads, one Gmail call a person each, GAM_PARALLEL at once
        (docs/scale.md): one GAM process visiting each person in turn took ~5 hours for both at 20,000 people and was cut
        off at its hour. core/mail_review.account_for_parallel accounts for every person from each worker's own lines;
        the parent's own failure is an error, and someone it never finished is skipped, never "none" (invariant 10)."""
        forward = await self._mail_read(GAMCommands.parallel_print_forward(), emails, "forwarding")
        delegates = await self._mail_read(GAMCommands.parallel_print_delegates(), emails, "delegates")
        return MailReview(forwarding_from(forward[0]), forward[1], delegations_from(delegates[0]), delegates[1])

    async def _mail_read(self, argv: List[str], emails: Sequence[str], what: str):
        res = await self.runner.run_any_exit(self.domain, argv, timeout=parallel_timeout(len(emails)),
                                             stdin=people_csv(emails))
        if res.returncode != 0:   # the parent's own: a usage error, its sign-in; a worker's failure never sets it
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        accounted = account_for_parallel(res.stderr, emails)
        # The merged CSV is written once at the end, titles and all, when anyone was read: no table then isn't "none".
        if accounted.read and not res.stdout.strip():
            raise Incomplete(f"GAM read accounts' {what} but wrote no table, so it can't be told.")
        records = await asyncio.to_thread(parse_records, res.stdout) if res.stdout.strip() else []
        return records, accounted

    async def usage_report(self, params: Sequence[str], max_lookback: int = 6) -> dict:
        """Per-user usage (storage/mail/drive). Usage lags ~2-3 days, so walk back to a date with data."""
        today = datetime.now(timezone.utc).date()
        for back in range(2, 2 + max_lookback):
            date = (today - timedelta(days=back)).isoformat()
            out = await self.runner.run_authenticated(self.domain, GAMCommands.report_users(date, params))
            rows = parse_records(_csv_from(out))
            if rows:
                return {"date": _usage_day(rows, date), "rows": rows}
        return {"date": "", "rows": []}

    async def add_delegate(self, email: str, delegate: str) -> ChangeResult:
        argv = GAMCommands.add_delegate(email, delegate)
        return await self._run_write("add_delegate", email, argv, RiskLevel.LOW)

    async def remove_delegate(self, email: str, delegate: str) -> ChangeResult:
        argv = GAMCommands.remove_delegate(email, delegate)
        return await self._run_write("remove_delegate", email, argv, RiskLevel.LOW)

    async def signout_user(self, email: str) -> ChangeResult:
        return await self._run_write("signout_user", email, GAMCommands.signout_user(email), RiskLevel.LOW)

    # --- vacation / auto-responder -----------------------------------------------------
    async def get_vacation(self, email: str) -> Vacation:
        stdout = await self.runner.run_authenticated(self.domain, GAMCommands.show_vacation(email))
        return Vacation.from_show_text(stdout)

    async def set_vacation(
        self,
        email: str,
        subject: str,
        message: str,
        html: bool = True,
        start: Optional[str] = None,
        end: Optional[str] = None,
        contacts_only: bool = False,
        domain_only: bool = False,
    ) -> ChangeResult:
        argv = GAMCommands.set_vacation(
            email, subject, message, html=html, start=start, end=end,
            contacts_only=contacts_only, domain_only=domain_only,
        )
        return await self._run_write("set_vacation", email, argv, RiskLevel.LOW)

    async def clear_vacation(self, email: str) -> ChangeResult:
        return await self._run_write("clear_vacation", email, GAMCommands.vacation_off(email), RiskLevel.LOW)

    async def add_group_member(self, group: str, member: str, role: str = "member") -> ChangeResult:
        argv = GAMCommands.add_group_member(group, member, role=role)
        return await self._run_write("add_group_member", member, argv, RiskLevel.LOW, about={"group": group})

    async def remove_group_member(self, group: str, member: str) -> ChangeResult:
        argv = GAMCommands.remove_group_member(group, member)
        return await self._run_write("remove_group_member", member, argv, RiskLevel.LOW, about={"group": group})

    async def group_settings(self, group: str) -> Dict[str, Any]:
        """A group's record from `info group ... formatjson` (roadmap 4.4): its address and the settings this app offers, under
        the Groups Settings API's names. A run that printed no one record never answered, and is Incomplete; a setting the
        record lacks (an abuse@ or postmaster@ group's, which GAM skips) is for the caller to read as unknown."""
        records = parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.info_group_settings(group)))
        if len(records) != 1 or not isinstance(records[0], dict):
            raise Incomplete("GAM answered without the group's settings, so they can't be told.")
        return records[0]

    async def update_group_settings(self, group: str, changes: Dict[str, str]) -> ChangeResult:
        argv = GAMCommands.update_group_settings(group, changes)
        return await self._run_write("update_group_settings", group, argv, RiskLevel.LOW,
                                     about={"settings": ", ".join(f"{k} {v}" for k, v in changes.items())})

    # --- shared drives (roadmap 4.7) ----------------------------------------------------
    async def shared_drives(self) -> List[SharedDrive]:
        """Every shared drive, as the admin. Exit 60 with the titles is GAM's own "none". Exit 0 with no row isn't: GAM writes
        the titles alone when Google refuses its token without a word (printShowSharedDrives), so that is Incomplete, and so
        is output without the `id` titles (invariant 10)."""
        argv = GAMCommands.print_shared_drives()
        res = await self.runner.run_any_exit(self.domain, argv)
        if res.returncode not in (0, NO_ENTITIES_FOUND_RC):
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        # The titles line on, as _rows_from_titles finds it (a notice GAM printed first isn't the header); formatjson's JSON
        # column is the record.
        lines = (res.stdout or "").split("\n")
        start = next((i for i, ln in enumerate(lines) if "id" in (c.strip() for c in ln.split(","))), None)
        if start is None:
            raise Incomplete("GAM ended without listing the shared drives, so they can't be told.")
        drives = [d for d in (SharedDrive.from_record(r) for r in parse_records("\n".join(lines[start:]))) if d is not None]
        if not drives and res.returncode != NO_ENTITIES_FOUND_RC:
            raise NoRowUnsaid("GAM listed no shared drive without saying there are none, so they can't be told.")
        return sorted(drives, key=lambda d: (d.name.lower(), d.id))

    async def drive_permissions(self) -> List[Dict[str, Any]]:
        """Every shared drive's permissions, one row each (the Shared drive permissions audit run's read), for the orphan
        check. Exit 60 is GAM's none. GAM drops a drive whose permissions Google refused without a word, so the caller
        holds these against ``shared_drives`` and calls a drive missing here unread; output without the `id` titles is
        Incomplete."""
        argv = GAMCommands.print_shared_drive_acls()
        res = await self.runner.run_any_exit(self.domain, argv, timeout=DOMAIN_WIDE_TIMEOUT)
        if res.returncode not in (0, NO_ENTITIES_FOUND_RC):
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        lines = (res.stdout or "").split("\n")
        start = next((i for i, ln in enumerate(lines) if "id" in (c.strip() for c in ln.split(","))), None)
        if start is None:
            raise Incomplete("GAM ended without the shared drives' members, so who manages them can't be told.")
        return await asyncio.to_thread(parse_records, "\n".join(lines[start:]))

    async def folder_count(self, email: str, folder_id: str, domains: Sequence[str]) -> FolderCount:
        """What a folder holds, by who owns each file, read now as its owner (roadmap 4.8: the move's preview). The read lists
        the folder itself (`showparent`), so a folder that was read is never "no row": exit 60 is printFileList's no row,
        which it also gives a folder it couldn't find (the 60 overwrites the failure's 50), so that is Incomplete with what GAM
        said, and so is output without the folder's own row or the `id` titles (invariant 10). Any other exit raises."""
        argv = GAMCommands.print_folder_files(email, folder_id)
        res = await self.runner.run_any_exit(self.domain, argv)
        if res.returncode == NO_ENTITIES_FOUND_RC:
            said = (res.stderr or "").strip().splitlines()
            raise Incomplete(f"GAM didn't list folder {folder_id}: it may not exist, or {email} can't see it."
                             + (f" GAM said: {said[-1].strip()}" if said else ""))
        if res.returncode != 0:
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        lines = (res.stdout or "").split("\n")
        start = next((i for i, ln in enumerate(lines) if "id" in (c.strip() for c in ln.split(","))), None)
        if start is None:
            raise Incomplete("GAM ended without listing the folder, so what would move can't be told.")
        return count_folder(parse_records("\n".join(lines[start:])), email, domains, folder_id)

    async def drive_members(self, drive_id: str) -> List[DriveMember]:
        """One shared drive's members, read now. A run that didn't print that drive's one row is unknown (``shared_drives.Unread``)."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_drive_members(drive_id))
        return members_from(parse_records(out), drive_id)

    async def change_drive_member(self, change: DriveChange) -> ChangeResult:
        """One member added, given a new role or removed, as its preview held it. GAM exits 0 without a word when Google refuses
        its token (createDriveFileACL and kin skip the admin), so a run that doesn't say it acted on the drive has failed."""
        action = {"add": "add_drive_member", "role": "set_drive_member_role", "remove": "remove_drive_member"}[change.action]
        return await self._run_write(action, change.who, change.argv, RiskLevel.LOW,
                                     about={"drive": f"{change.drive_name} ({change.drive_id})", "role": change.new_label},
                                     verify=drive_acl_done(change.drive_id))

    # --- directory profile (title = role, department) -----------------------------------
    async def set_organization(self, email: str, title: str = "", department: str = "") -> ChangeResult:
        argv = GAMCommands.update_organization(email, title=title, department=department)
        return await self._run_write("set_organization", email, argv, RiskLevel.LOW)

    async def profile_now(self, email: str) -> Dict[str, Any]:
        """A person's organizations, phones and org unit read now (roadmap 4.6): what a CSV change compares before its write.
        An answer that isn't their record is Incomplete, never a person with none."""
        record = parse_one(await self.runner.run_authenticated(
            self.domain, GAMCommands.info_user(email, fields=("primaryEmail", "organizations", "phones", "orgUnitPath"))))
        if str(record.get("primaryEmail") or "").strip().lower() != email.strip().lower():
            raise Incomplete(f"GAM answered without {email}'s record, so their profile can't be compared.")
        return record

    async def update_profile(self, email: str, organizations: Optional[Sequence[Organization]],
                             phones: Optional[Sequence[Phone]]) -> ChangeResult:
        """A person's whole organizations list and phones, as the CSV change planned them (``GAMCommands.update_profile``)."""
        argv = GAMCommands.update_profile(email, organizations, phones)
        sent = [name for name, given in (("organizations", organizations), ("phones", phones)) if given is not None]
        return await self._run_write("update_profile", email, argv, RiskLevel.LOW, about={"lists": ",".join(sent)})

    # --- calendar access ---------------------------------------------------------------
    async def list_calendar_acls(self, email: str, calendar: str = "primary") -> List[CalendarACL]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_calendar_acls(email, calendar))
        return [CalendarACL.from_json(r) for r in parse_records(out)]

    async def add_calendar_acl(self, email: str, target: str, role: str = "reader", calendar: str = "primary") -> ChangeResult:
        argv = GAMCommands.add_calendar_acl(email, target, role=role, calendar=calendar)
        return await self._run_write("add_calendar_acl", email, argv, RiskLevel.LOW, about={"scope": target})

    async def remove_calendar_acl(self, email: str, scope: str, calendar: str = "primary") -> ChangeResult:
        argv = GAMCommands.delete_calendar_acl(email, scope, calendar=calendar)
        return await self._run_write("remove_calendar_acl", email, argv, RiskLevel.LOW, about={"scope": scope})

    # --- calendars / resources / events ------------------------------------------------
    async def list_resources(self, query: str = "") -> List[ResourceCalendar]:
        # GAM's resource `query` is a structured filter — freeform text like "Training Calendar"
        # fails with "Invalid Input: filter". Rooms are a small set, so fetch all and match locally.
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_resources())
        items = [ResourceCalendar.from_json(r) for r in parse_records(out)]
        q = query.strip().lower()
        if q:
            items = [r for r in items
                     if q in (r.name or "").lower() or q in (r.email or "").lower()
                     or q in (r.resource_id or "").lower()]
        return items

    async def list_user_calendars(self, email: str) -> List[UserCalendar]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_user_calendars(email))
        return [UserCalendar.from_json(r) for r in parse_records(out)]

    async def scan_all_calendars(self, emails: Sequence[str], unread: Optional[List[str]] = None) -> List[IndexedCalendar]:
        """The full domain scan that backs the calendar index (slow; run in the background).

        Walks each of ``emails``' calendar lists (the active people, from a fresh directory read; one read a person,
        GAM_PARALLEL at once, docs/scale.md: one process visiting each in turn took ~2.6 hours at 20,000) plus the room
        calendars, keeping only the discoverable shared calendars: **secondary** calendars
        (``…@group.calendar.google.com``) and **rooms**. For each secondary calendar it records the
        owner (the user whose row has accessRole=owner) and a subscriber count (how many users carry
        it). Each user's primary, holiday/system calendars are skipped — they aren't shared calendars
        you'd search for, and excluding them keeps the index small on large tenants.
        """
        out, complete = await self._parallel_read(GAMCommands.parallel_print_calendars(), emails, "calendars")
        rows = parse_records(out) if out.strip() else []
        # Every Calendar user's list holds their primary calendar, so someone who ended 0 with no row wasn't read: GAM drops a
        # refused token without a word and exits 0 (validateCalendar → handleOAuthTokenError, softErrors; 7.52.05 source).
        listed = {str(r.get("primaryEmail") or "").strip().lower() for r in rows}
        unlisted = {e.strip().lower() for e in emails if e.strip()} - listed
        if not complete or unlisted:   # an index missing someone's calendars would read as those calendars not existing
            raise Incomplete("GAM couldn't read every person's calendars, so the index is as it was. Rebuild it to try again.")
        agg: dict = {}
        for row in rows:
            cid = str(row.get("id") or "").strip()
            low = cid.lower()
            if not cid or "#" in low or not low.endswith("@group.calendar.google.com"):
                continue  # skip primaries (email ids), holiday/system, imports
            summary = str(row.get("summary") or "")
            role = str(row.get("accessRole") or row.get("accessrole") or "")
            who = str(row.get("primaryEmail") or row.get("User") or row.get("user") or "")
            e = agg.setdefault(cid, {"summary": summary, "owner": "", "subs": 0})
            if summary and not e["summary"]:
                e["summary"] = summary
            e["subs"] += 1
            if role == "owner" and who and not e["owner"]:
                e["owner"] = who
        cals = [IndexedCalendar(id=cid, summary=v["summary"], owner=v["owner"],
                                kind="secondary", subscribers=v["subs"]) for cid, v in agg.items()]
        # Room / resource calendars (one fast admin call). Isolated: a tenant without the Resource
        # Calendar API shouldn't waste the expensive user scan we just completed — index without rooms,
        # and say so: "rooms" goes in ``unread``, which the index keeps and the Calendars page shows, so a
        # room missing from a search reads as unread, never as not there (invariant 10).
        try:
            for r in await self.list_resources(""):
                if r.email:
                    cals.append(IndexedCalendar(id=r.email, summary=r.name or r.email, owner="",
                                                kind="room", subscribers=0))
        except Exception as exc:  # noqa: BLE001 — rooms are a bonus; keep the secondary-calendar index
            logger.warning("listing room calendars for the index failed", exc_info=exc)
            if unread is not None:
                unread.append("rooms")
        return cals

    async def list_calendar_acls_for(self, calendar_id: str) -> List[CalendarACL]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_calendar_acls_cal(calendar_id))
        return [CalendarACL.from_json(r) for r in parse_records(out)]

    async def calendar_data_owner(self, calendar_id: str) -> str:
        """The calendar's data owner (Calendars resource ``dataOwner``), or '' when Google names none."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_calendar_data_owner(calendar_id))
        recs = parse_records(out)
        return str(recs[0].get("dataOwner") or "").strip() if recs else ""

    async def add_calendar_acl_for(self, calendar_id: str, scope: str, role: str = "reader") -> ChangeResult:
        argv = GAMCommands.add_calendar_acl_cal(calendar_id, scope, role=role)
        return await self._run_write("add_calendar_acl_cal", calendar_id, argv, RiskLevel.LOW, about={"scope": scope})

    async def remove_calendar_acl_for(self, calendar_id: str, scope: str) -> ChangeResult:
        argv = GAMCommands.delete_calendar_acl_cal(calendar_id, scope)
        return await self._run_write("remove_calendar_acl_cal", calendar_id, argv, RiskLevel.LOW, about={"scope": scope})

    async def subscribe_calendar_for(self, email: str, calendar_id: str) -> ChangeResult:
        argv = GAMCommands.subscribe_calendar(email, calendar_id)
        return await self._run_write("subscribe_calendar", email, argv, RiskLevel.LOW, about={"calendar": calendar_id})

    async def search_events(
        self, calendar_id: str, query: str = "", after: str = "", before: str = "", cap: int = 200
    ) -> List[CalendarEvent]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_events(calendar_id, query, after, before))
        events = [CalendarEvent.from_json(r) for r in parse_records(out)]
        return events[:cap]

    async def get_event(self, calendar_id: str, event_id: str) -> Optional[CalendarEvent]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.get_event(calendar_id, event_id))
        recs = parse_records(out)
        return CalendarEvent.from_json(recs[0]) if recs else None

    async def delete_event(self, calendar_id: str, event_id: str) -> ChangeResult:
        argv = GAMCommands.delete_event(calendar_id, event_id, doit=True)
        return await self._run_write("delete_event", calendar_id, argv, RiskLevel.DESTRUCTIVE, about={"event": event_id})

    async def delete_calendar(self, owner: str, calendar_id: str) -> ChangeResult:
        """PERMANENTLY delete a secondary calendar (for everyone) by impersonating an owner.

        GAM verb is `remove calendars` (= Calendars.delete); `delete calendars` would only
        unsubscribe. Verified against GAM7 source. Irreversible — no GAM-side undo.
        """
        argv = GAMCommands.remove_calendar(owner, calendar_id)
        return await self._run_write("delete_calendar", calendar_id, argv, RiskLevel.DESTRUCTIVE, about={"owner": owner})

    # --- lifecycle (offboarding) -------------------------------------------------------
    async def reset_password(self, email: str) -> ChangeResult:
        # Only the reset: ending sessions is offboarding's own step (revoke_access), so its failure is
        # shown and can be re-run — as a follow-up here it was swallowed (failure-log 2026-09-23).
        return await self._run_write("reset_password", email, GAMCommands.reset_password(email), RiskLevel.LOW)

    async def find_message_copies(self, message: MessageId) -> MessageCopies:
        argv = GAMCommands.find_message_copies(message)
        res = await self.runner.run_any_exit(self.domain, argv, timeout=DOMAIN_WIDE_TIMEOUT)
        return await asyncio.to_thread(read_copies, res.returncode, res.stderr, argv)

    async def find_spam_copies(self, message: MessageId) -> SpamCopies:
        argv = GAMCommands.find_spam_copies(message)
        res = await self.runner.run_any_exit(self.domain, argv, timeout=DOMAIN_WIDE_TIMEOUT)

        def read() -> SpamCopies:
            records = parse_records(res.stdout) if res.returncode in PER_USER_RCS else []
            return read_spam_copies(res.returncode, res.stderr, records, argv, message)
        return await asyncio.to_thread(read)

    async def mailbox_copy(self, email: str, message: MessageId) -> Optional[MessageRecipients]:
        """One mailbox's copy of an email, Spam and Sent included, or None when it has none: the sender's for its To, Cc and Bcc,
        anyone's for what the ID matched. Only GAM's "none found" (60) means no copy: a refused token GAM skips without a word
        leaves 0 and no row."""
        argv = GAMCommands.search_messages(email, message.any_copy_query)
        res = await self.runner.run_any_exit(self.domain, argv)
        if res.returncode not in (0, 60):
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        records = parse_records(res.stdout)
        if not records and res.returncode == 0:
            raise Incomplete("GAM returned nothing for this mailbox, so it may not have been read.")
        return read_recipients(records)

    async def trash_message(self, email: str, message: MessageId, copies: int, about: Dict[str, str]) -> ChangeResult:
        return await self._run_write("trash_message", email, GAMCommands.trash_message(email, message, copies),
                                     RiskLevel.DESTRUCTIVE, about=about)

    async def trash_messages(self, email: str, ids: Sequence[str], about: Dict[str, str]) -> ChangeResult:
        return await self._run_write("trash_spam_messages", email, GAMCommands.trash_messages(email, ids),
                                     RiskLevel.DESTRUCTIVE, about=about)

    async def clear_recovery(self, email: str) -> ChangeResult:
        return await self._run_write("clear_recovery", email, GAMCommands.clear_recovery(email), RiskLevel.DESTRUCTIVE)

    async def hide_from_directory(self, email: str) -> ChangeResult:
        return await self._run_write("hide_from_directory", email, GAMCommands.hide_from_directory(email), RiskLevel.LOW)

    async def imap_off(self, email: str) -> ChangeResult:
        return await self._run_write("imap_off", email, GAMCommands.imap_off(email), RiskLevel.LOW)

    async def pop_off(self, email: str) -> ChangeResult:
        return await self._run_write("pop_off", email, GAMCommands.pop_off(email), RiskLevel.LOW)

    async def transfer_calendar_ownership(self, email: str, calendar_ids: Sequence[str], new_owner: str) -> ChangeResult:
        return await self._run_write("transfer_calendar_ownership", email,
                                     GAMCommands.transfer_calendar_ownership(calendar_ids, new_owner), RiskLevel.DESTRUCTIVE,
                                     about={"new_owner": new_owner})

    async def delete_filters(self, email: str, filter_ids: Sequence[str]) -> ChangeResult:
        return await self._run_write("delete_filters", email, GAMCommands.delete_filters(email, filter_ids), RiskLevel.DESTRUCTIVE)

    async def owned_calendars(self, email: str) -> List[Dict[str, Any]]:
        """The secondary calendars ``email`` owns. GAM skips a refused token without a word (validateCalendar, then
        ``if not cal: continue``): the titles alone, exit 0, which read as "owns none", and the account delete and the
        offboarding preview decide on that. Its "Getting Calendars for" line comes only once the service is built
        (``show_gettings``, on by default), so no rows without it is Incomplete, never none (invariant 10)."""
        argv = GAMCommands.print_owned_calendars(email)
        res = await self.runner.run_any_exit(self.domain, argv)
        if res.returncode != 0:
            raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
        rows = parse_records(res.stdout)
        if not rows and "Getting Calendars for" not in res.stderr:
            raise Incomplete("GAM answered without reading the calendars, so whether they own any can't be told.")
        return rows

    async def user_filters(self, email: str) -> List[Dict[str, Any]]:
        return parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.print_filters(email)))

    async def vault_holds(self, email: str) -> List[Dict[str, Any]]:
        return parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.print_vault_holds(email)))

    async def activity(self, application: str, users: Sequence[str], hours: int, *, start: str = "", end: str = "", ip: str = "",
                       events: Sequence[str] = (), cap: int = LOG_CAP, chrome: str = "profile", admin: str = "actor") -> List[LogRow]:
        """One read of an activity log. Parsed off the event loop: a whole pull is up to hundreds of reads of a thousand events each."""
        argv = GAMCommands.report_activity(application, users, hours, start, end, ip, events, cap, chrome, admin)
        out = await self.runner.run_authenticated(self.domain, argv, timeout=LOG_TIMEOUT)
        return await asyncio.to_thread(log_rows_from, out, application)

    # --- what Check Account reads (core/incident) --------------------------------------
    async def account_to_check(self, email: str) -> Account:
        return Account.from_record(parse_one(await self.runner.run_authenticated(self.domain, GAMCommands.info_user(email, fields=ACCOUNT_FIELDS))))

    async def filters_of(self, email: str) -> List[Filter]:
        return [Filter.from_record(r) for r in await self.user_filters(email)]

    async def forwarding_of(self, email: str) -> Optional[Forwarding]:
        return Forwarding.from_records(parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.print_forward(email))))

    async def forwarding_addresses_of(self, email: str) -> List[ForwardingAddress]:
        out = await self.runner.run_authenticated(self.domain, GAMCommands.print_forwarding_addresses(email))
        return [ForwardingAddress.from_record(r) for r in parse_records(out)]

    async def send_as_of(self, email: str) -> List[SendAs]:
        """Gmail always lists the primary, so an empty list is GAM skipping a refused token without a word, exit 0 (handleOAuthTokenError)."""
        rows = parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.print_send_as(email)))
        if not rows:
            raise Incomplete(UNANSWERED)
        return [SendAs.from_record(r) for r in rows]

    async def auto_reply_of(self, email: str) -> Vacation:
        """As ``get_vacation``, for a check: GAM's silence is unknown, never an auto-reply that's off."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.show_vacation(email))
        if "Enabled:" not in out:
            raise Incomplete(UNANSWERED)
        return Vacation.from_show_text(out)

    async def admin_roles_of(self, email: str) -> List[AdminRole]:
        return [AdminRole.from_record(r) for r in parse_records(await self.runner.run_authenticated(self.domain, GAMCommands.print_admins(email)))]

    @staticmethod
    async def _listed(read: Awaitable[str]) -> List[Dict[str, Any]]:
        """One mailbox's listing. Only GAM's "none found" (60) means none: a refused token GAM skips without a word leaves 0 and no row."""
        try:
            out = await read
        except GAMError as exc:
            if exc.exit_code == 60:
                return []
            raise
        records = parse_records(out)
        if not records:
            raise Incomplete(UNANSWERED)
        return records

    async def drafts_of(self, email: str) -> List[Draft]:
        read = self.runner.run_authenticated(self.domain, GAMCommands.list_drafts(email, DRAFT_CAP), timeout=MESSAGES_TIMEOUT)
        return [Draft.from_record(r) for r in await self._listed(read)]

    async def scheduled_sends_of(self, email: str) -> List[ScheduledSend]:
        read = self.runner.run_authenticated(self.domain, GAMCommands.search_scheduled(email, SCHEDULED_CAP), timeout=MESSAGES_TIMEOUT)
        return [ScheduledSend.from_record(r) for r in await self._listed(read)]

    async def delete_send_as(self, email: str, address: str) -> ChangeResult:
        return await self._run_write("delete_send_as", email, GAMCommands.delete_send_as(email, address), RiskLevel.DESTRUCTIVE)

    async def delete_messages(self, email: str, ids: Sequence[str]) -> ChangeResult:
        def short_of(out: str) -> str:
            # GAM skips a batch on serviceNotAvailable without a word and exits 0, and a scheduled email in it still goes out.
            deleted = sum(", Deleted" in line for line in out.split("\n"))
            return "" if deleted >= len(ids) else f"GAM deleted {deleted} of {len(ids)} messages and said nothing about the rest: check the account again."

        return await self._run_write("delete_messages", email, GAMCommands.delete_messages(email, ids), RiskLevel.DESTRUCTIVE,
                                     timeout=MESSAGES_TIMEOUT, verify=short_of)

    async def user_phones(self, email: str) -> List[Phone]:
        """The person's phones as Google has them now: a change sends them all back."""
        out = await self.runner.run_authenticated(self.domain, GAMCommands.info_user(email, fields=["primaryEmail", "phones"]))
        return phones_from(parse_one(out))

    async def update_phones(self, email: str, phones: Sequence[Phone], risk: RiskLevel) -> ChangeResult:
        return await self._run_write("update_phones", email, GAMCommands.update_phones(email, phones), risk)

    async def set_temporary_password(self, email: str, password: str) -> ChangeResult:
        """Set a password to hand over, changed at their next sign-in. ``password`` is masked by value in what's shown,
        audited and in any error GAM echoes; only the argv GAM runs holds it. The admin's own is refused in _run_write."""
        return await self._run_write("set_password", email, GAMCommands.set_password(email, password), RiskLevel.DESTRUCTIVE,
                                     audit_argv=GAMCommands.set_password(email, "********"), secrets=_password_forms(password))

    async def revoke_access(self, email: str) -> ChangeResult:
        """Sign ``email`` out everywhere and revoke what outlives a password reset: app passwords,
        backup codes and every connected app's OAuth token (``deprovision signout``)."""
        return await self._run_write("revoke_access", email, GAMCommands.deprovision_user(email), RiskLevel.LOW)

    async def forward_off(self, email: str) -> ChangeResult:
        """Turn off automatic forwarding of ``email``'s incoming mail (harmless if it was off)."""
        return await self._run_write("forward_off", email, GAMCommands.forward_off(email), RiskLevel.LOW)

    async def transfer_data(self, old_owner: str, service: str, new_owner: str, privacy: str = "",
                            release_resources: bool = False) -> ChangeResult:
        argv = GAMCommands.create_datatransfer(old_owner, service, new_owner, privacy=privacy,
                                               release_resources=release_resources)
        return await self._run_write("transfer_data", old_owner, argv, RiskLevel.LOW, about={"new_owner": new_owner})

    @_watched_runbook
    async def create_onboarding_runbook(self, assignee: str, title: str, steps: List[str]) -> dict:
        """Create a Google Tasks list on ``assignee`` with one task per step; return a summary.

        Additive/low-risk, serialized + audited. The tasklist id comes back via ``returnidonly``;
        each step then becomes a task on it. A step that fails is reported, not fatal. Quitting
        mid-build (a cancelled job) is audited as interrupted, with the tasks made so far, before the
        cancellation propagates — like ``_run_write`` does for a single write."""
        argv = GAMCommands.create_tasklist(assignee, title)
        try:
            out = await self.runner.run_authenticated(self.domain, argv, serialize=True)
        except asyncio.CancelledError:
            self.audit.record("onboard_runbook", target=assignee, argv=argv, ok=False,
                              extra={"title": title, "error": INTERRUPTED, "tasks": 0}, domain=self.domain)
            raise
        except Exception as exc:  # noqa: BLE001 — record the attempt before it propagates
            self.audit.record("onboard_runbook", target=assignee, argv=argv, ok=False,
                              extra={"title": title, "error": str(exc)}, domain=self.domain)
            raise
        lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
        tasklist_id = lines[-1] if lines else ""
        created, failed = 0, []
        if tasklist_id:
            for step in steps:
                try:
                    await self.runner.run_authenticated(
                        self.domain, GAMCommands.create_task(assignee, tasklist_id, step), serialize=True)
                    created += 1
                except asyncio.CancelledError:
                    self.audit.record("onboard_runbook", target=assignee, argv=argv, ok=False,
                                      extra={"title": title, "error": INTERRUPTED, "tasks": created,
                                             "tasklist_id": tasklist_id}, domain=self.domain)
                    raise
                except Exception:  # noqa: BLE001 — report per-step, keep going
                    failed.append(step)
        self.audit.record("onboard_runbook", target=assignee, argv=argv, ok=bool(tasklist_id),
                          extra={"title": title, "tasks": created, "failed": failed}, domain=self.domain)
        return {"tasklist_id": tasklist_id, "created": created, "failed": failed, "total": len(steps)}

    async def send_welcome_email(self, to: str, subject: str, body: str) -> ChangeResult:
        return await self._run_write(
            "send_welcome_email", to, GAMCommands.send_email(to, subject, body), RiskLevel.LOW)

    async def send_reminder_email(self, to: str, subject: str, body: str) -> ChangeResult:
        """Reports' reminder to one person in a bucket (roadmap 3.3: no 2SV, no recovery info), from the admin."""
        return await self._run_write("send_reminder_email", to, GAMCommands.send_email(to, subject, body), RiskLevel.LOW)

    async def remove_from_all_calendars(self, email: str) -> ChangeResult:
        # Best-effort sweep across every user. Expected, harmless per-user outcomes: NOT_FOUND (that
        # user never shared with the departing user), SERVICE_NOT_ENABLED (a user without Calendar —
        # `all users` is every active user) and OWN_ACL / cannotChangeOwnAcl (the departing user's OWN
        # primary calendar — you can't delete your own owner ACL, and it's going away with the account
        # anyway). Anything else fails the step: a real 403 for some user (PERMISSION_DENIED), an
        # auth/scope failure, an unrecognized line, a timeout that stopped it partway.
        argv = GAMCommands.remove_all_calendar_acls(email)
        return await self._run_write(
            "remove_from_all_calendars", email, argv, RiskLevel.LOW,
            tolerate_kinds=SWEEP_TOLERATED,
            timeout=DOMAIN_WIDE_TIMEOUT,
        )

    async def incomplete_transfers_for(self, email: str) -> Optional[List[dict]]:
        """Data transfers FROM ``email`` that haven't reached 'completed' yet, or ``None`` when that isn't known.

        Deleting an account before its Drive/calendar transfer completes permanently loses the
        un-transferred data, so the delete flow checks this first. A read that failed, or that exited
        without its table, is ``None``: the delete screens say the check couldn't be made. It once
        returned [] here, which read as "nothing pending" and offered the delete with no warning
        (invariant 10; failure-log 2026-11-18). It never blocks the delete: the operator may know."""
        try:
            out = await self.runner.run_authenticated(self.domain, GAMCommands.print_datatransfers(email))
        except Exception as exc:  # noqa: BLE001 - any failure leaves the answer unknown, whatever it was
            logger.warning("the data-transfer check for a delete failed", exc_info=exc)
            return None
        try:                      # GAM prints the `id` title even with no transfers: output without it is no answer
            rows = _rows_from_titles(out, "id", "GAM answered without the data transfers.")
        except Incomplete:
            return None
        pending = []
        for r in rows:
            # A row without a status is unfinished as far as anyone can tell, never completed (invariant 10).
            status = str(r.get("overallTransferStatusCode") or r.get("status") or "").strip() or "status unknown"
            if status.lower() != "completed":
                pending.append({"application": str(r.get("application") or "data"), "status": status})
        return pending

    async def add_calendar_event(
        self, calendar: str, summary: str, start: str, end: str, description: str = "", attendee: str = ""
    ) -> ChangeResult:
        argv = GAMCommands.add_calendar_event(calendar, summary, start, end, description=description, attendee=attendee)
        return await self._run_write("add_calendar_event", calendar, argv, RiskLevel.LOW)

    async def delete_user(self, email: str) -> ChangeResult:
        return await self._run_write("delete_user", email, GAMCommands.delete_user(email), RiskLevel.DESTRUCTIVE)

    # --- the Builder's catalog reads ---------------------------------------------------
    async def catalog_read(self, cmd, argv: List[str], target: str = "", origin: str = READ_ORIGIN_BUILDER) -> str:
        """Run a Builder catalog read and return its output. Refuses anything the catalog doesn't mark
        READ_ONLY (the Builder sends a write to ``apply``), so this can't become a second write path.

        Every read is recorded, never its output: ``read``, or ``sensitive_read`` for a ``cmd.sensitive``
        read (backup codes, browser tokens, any ``get`` download: the output is the secret itself).
        Both hold the catalog id (``command``), the domain, where it was started (``origin``, one of
        ``READ_ORIGINS``) and, when the output is a table, how many rows it had (``rows``). A read that
        failed has ``error`` and no ``rows``; output that isn't a table has no ``rows`` either, since
        "not a table" is not "no rows". A read GAM would read as carrying `todrive`, in any spelling, is refused before it
        runs: it would make a Sheet with no preview (plan F4; the export is ``export_to_sheet``)."""
        _require_read(cmd)
        if origin not in READ_ORIGINS:
            raise ValueError(f"unknown read origin {origin!r}")
        if carries_todrive(argv):
            raise ValueError("That read carries todrive, which would make a Google Sheet: use Export to a Google Sheet "
                             "on its table instead.")
        action = "sensitive_read" if cmd.sensitive else "read"
        extra: Dict[str, Any] = {"command": cmd.id, "origin": origin}
        try:
            out = await self.runner.run_authenticated(self.domain, argv)
        except BaseException as exc:   # a cancelled read is recorded too, then the cancel finishes
            error = INTERRUPTED if isinstance(exc, asyncio.CancelledError) else str(exc)
            self.audit.record(action, target=target, argv=argv, ok=False,
                              extra={**extra, "error": error}, domain=self.domain)
            raise
        records = table_records(out)
        if records is not None:
            extra["rows"] = len(records)
        self.audit.record(action, target=target, argv=argv, ok=True, extra=extra, domain=self.domain)
        return out

    async def audit_read(self, command: str, argv: List[str], key_column: str, ok_rcs: Sequence[int] = (0,),
                         partial_rcs: Sequence[int] = (), empty_rcs: Optional[Sequence[int]] = None,
                         origin: str = READ_ORIGIN_AUDIT_RUN,
                         ) -> Tuple[List[Dict[str, Any]], Tuple[str, ...]]:
        """One audit-run step's read (plan F3): its rows, and the accounts GAM named as unread. Recorded as a ``read`` of origin
        ``audit_run`` holding ``command`` (the run and step), or of origin ``named_report`` holding the report's key (a named
        report run on Audit runs, plan F7a), the domain and ``rows`` (and ``partial`` when GAM skipped
        accounts), or ``error`` when it failed or was cancelled: never the output. Only a ``print`` read without ``todrive``
        runs here, so this can't become a write path. An exit in ``ok_rcs`` is the whole answer (60 is GAM's "none"); one in
        ``partial_rcs`` keeps the rows and names who wasn't read (entityUnknownWarning's "User: <u>, Does not exist", "…,
        Service not applicable"); any other raises, and so does output without the step's table (titles naming
        ``key_column``): GAM writes the titles even with no row, so a missing table is never "none" (invariant 10). With
        ``empty_rcs``, no row at all is an answer only at one of those exits (GAM's own "none"); at any other it raises
        ``NoRowUnsaid``: a read that skipped silently writes the same titles alone. Parsed
        off the event loop: a large domain's directory is tens of thousands of rows."""
        # GAM reads an argument lowercased with its underscores dropped (getArgument), so `to_drive` and `ToDrive` are todrive.
        if argv[:1] != ["print"] or carries_todrive(argv):
            raise ValueError("an audit run reads with a print command, and never exports")
        if origin not in (READ_ORIGIN_AUDIT_RUN, READ_ORIGIN_NAMED_REPORT):
            raise ValueError(f"unknown read origin {origin!r}")
        extra: Dict[str, Any] = {"command": command, "origin": origin}
        try:
            res = await self.runner.run_any_exit(self.domain, argv, timeout=DOMAIN_WIDE_TIMEOUT)
            if res.returncode not in ok_rcs and res.returncode not in partial_rcs:
                raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=res.stdout)
            text = (res.stdout or "").strip()
            if key_column not in [c.strip() for c in (text.splitlines()[0] if text else "").split(",")]:
                raise Incomplete(f"GAM ended without writing the {key_column} table")
            unread: Tuple[str, ...] = ()
            if res.returncode in partial_rcs:
                unread = tuple(dict.fromkeys(m.group(1).lower() for m in _UNREAD_ACCOUNT.finditer(res.stderr or "")))
                if not unread:   # a warning exit that names nobody: who wasn't read can't be told, so none of it stands
                    raise Incomplete(f"GAM exited {res.returncode} without naming the account it couldn't read")
                extra["partial"] = True
            records = await asyncio.to_thread(parse_records, res.stdout)
            if not records and empty_rcs is not None and res.returncode not in empty_rcs:
                raise NoRowUnsaid(f"GAM wrote no row and exited {res.returncode}, which isn't how it says there are none")
        except BaseException as exc:   # a cancelled read is recorded too, then the cancel finishes
            error = INTERRUPTED if isinstance(exc, asyncio.CancelledError) else str(exc)
            self.audit.record("read", target="", argv=argv, ok=False, extra={**extra, "error": error}, domain=self.domain)
            raise
        self.audit.record("read", target="", argv=argv, ok=True, extra={**extra, "rows": len(records)}, domain=self.domain)
        return records, unread

    def audit_sensitive_csv(self, command: str, argv: List[str], target: str, rows: int) -> None:
        """The Builder's CSV download of a sensitive read's result: the secret leaves the app as a file,
        so it is recorded as ``sensitive_csv_export``: the catalog command, on whom, how many rows.
        Never the rows. No GAM call: the rows are the ones ``catalog_read`` already returned."""
        self.audit.record("sensitive_csv_export", target=target, argv=argv, ok=True,
                          extra={"command": command, "rows": rows}, domain=self.domain)

    def audit_sequence_export(self, steps: List[dict]) -> None:
        """A Builder sequence written out as a `gam batch` file (roadmap 5.3): it then runs outside the guard and the
        audit, so the export itself is recorded as ``sequence_export``: each step's catalog command and argv. No GAM call.
        A step that sets a password is refused before this (core/sequence_export), so no argv here holds one."""
        self.audit.record("sequence_export", target="sequence", ok=True, domain=self.domain,
                          extra={"steps": len(steps), "commands": [s.get("cid", "") for s in steps],
                                 "argvs": [list(s["argv"]) for s in steps]})

    def sheet_owner(self) -> str:
        """Whose Drive an export's Sheet goes in: the connected admin, the address in the sign-in token, as GAM takes it
        (``_getAdminEmail``: GamGUI's gam.cfg names no admin_email). "" when the token can't be read."""
        try:
            return self.runner.vault.oauth_admin_email(self.domain)
        except Exception:  # noqa: BLE001 - a Keychain refusal: unnamed, never its message
            return ""

    async def sheet_export_scopes(self) -> Optional[Dict[str, bool]]:
        """Plan F4's scope check, a read: may the service account act for the connected admin in Drive and in Sheets? Setup's
        own ``check serviceaccount``, narrowed to those two (core/sheet_export.SCOPES): ``{scope: authorized}``, or None when
        it couldn't be told (no admin in the token, another exit, a row missing), which is never "authorized" (invariant 10)."""
        owner = self.sheet_owner()
        if not owner:
            return None
        try:
            out = await self.runner.run_authenticated(self.domain, GAMCommands.check_svcacct(owner, [s for s, _ in sheet_export.SCOPES]))
        except GAMError as exc:   # a scope FAILed: exit 10, its PASS/FAIL rows on stdout
            if exc.exit_code != SCOPES_NOT_AUTHORIZED_RC:
                return None
            out = exc.stdout
        except Exception:  # noqa: BLE001 - the check couldn't be made: unknown
            return None
        rows = {label.lower(): status == "PASS" for label, status in parse_check(out)}
        if any(scope not in rows for scope, _ in sheet_export.SCOPES):
            return None
        return {scope: rows[scope] for scope, _ in sheet_export.SCOPES}

    async def export_to_sheet(self, cmd, argv: List[str], title: str = "") -> ChangeResult:
        """Plan F4: run a Builder read again with ``todrive``. GAM reads it afresh and writes the CSV to a NEW Google Sheet in
        the connected admin's own Drive, shared with nobody, opening no browser and sending no email
        (``GAMCommands.todrive_args``). Creating a file is a write, so it runs through the chokepoint, audited
        ``export_to_sheet`` (``sensitive_export`` for a sensitive read, filed next to ``sensitive_read``): target the admin,
        ``extra.command`` the catalog id, ``extra.url`` the file's link once GAM prints it (kept on a warning exit too), else
        ``extra.upload``, which of the upload's own failure lines GAM printed (``sheet_export.upload_state``, read from
        stderr lines naming this admin, never a line the read printed about another account). An exit 0 without the link is
        a failure, the file unknown. The read's own argv may hold no ``todrive``."""
        _require_read(cmd)
        if carries_todrive(argv):   # GAM reads `to_drive` as todrive (as_keyword)
            raise ValueError("the read already carries todrive")
        action = "sensitive_export" if cmd.sensitive else "export_to_sheet"
        owner = self.sheet_owner()
        # A domain-wide read plus its upload: a kill part way leaves a file nobody can name, so it gets the long timeout.
        return await self._run_write(action, owner or "(admin Drive)", list(argv) + GAMCommands.todrive_args(title),
                                     RiskLevel.LOW, about={"command": cmd.id}, timeout=DOMAIN_WIDE_TIMEOUT,
                                     verify=sheet_export.verify,
                                     noted=lambda out, err: sheet_export.noted(out, err, owner))

    # --- destructive: plan (dry-run) then apply ----------------------------------------
    def plan_suspend(self, emails: Sequence[str], suspend: bool = True) -> List[ChangePreview]:
        """Build dry-run previews for (un)suspending a concrete set of users.

        GAM has no universal ``--dry-run``; the caller resolves the target set first (e.g. by
        expanding a query into emails), and this turns each into a previewable change.
        """
        risk = RiskLevel.DESTRUCTIVE if suspend else RiskLevel.LOW
        verb = "Suspend" if suspend else "Unsuspend"
        return [
            ChangePreview(
                connector_id=self.id,
                target=email,
                summary=f"{verb} {email}",
                risk=risk,
                argv=GAMCommands.set_suspended(email, suspend),
            )
            for email in emails
        ]

    async def plan(self, action: LifecycleAction, person: Person) -> List[ChangePreview]:
        if action == LifecycleAction.SUSPEND:
            return self.plan_suspend([person.primary_email], suspend=True)
        if action == LifecycleAction.UNSUSPEND:
            return self.plan_suspend([person.primary_email], suspend=False)
        # ONBOARD/OFFBOARD/UPDATE land in later phases.
        return []

    async def apply(self, changes: Sequence[ChangePreview]) -> List[ChangeResult]:
        results: List[ChangeResult] = []
        for change in changes:
            if change.connector_id != self.id or not change.argv:
                results.append(ChangeResult(preview=change, ok=False, detail="not applicable to this connector"))
                continue
            # A Builder change carries its catalog command id: the audit names the command, not just `apply`.
            command = str(change.meta.get("cid") or "")
            results.append(await self._run_write("apply", change.target, list(change.argv), change.risk,
                                                 about={"command": command}, verify=builder_done(change.argv)))
        return results

    # --- the connected admin ------------------------------------------------------------
    async def connected_admin(self) -> Tuple[str, str, str]:
        """The admin GamGUI signs in as, confirmed by GAM: (address, account ID, ""), or ("", "", why not). A bulk preview
        leaves this account out by name (roadmap 3.3); ``_run_write`` refuses it whatever a caller sends."""
        return await self._admin_identity()

    async def _admin_identity(self) -> Tuple[str, str, str]:
        """The admin GamGUI signs in as, asked now: (address, account ID, ""), or ("", "", why not). The ID
        is the token's ``sub``, kept only once GAM reads the same ``id`` for that address. A re-import
        changes the claims, and so asks again."""
        try:
            address = self.runner.vault.oauth_admin_email(self.domain)
            account_id = self.runner.vault.oauth_admin_id(self.domain)
        except Exception:  # noqa: BLE001 - a Keychain refusal: unconfirmed, and never its message
            return "", "", "its sign-in token couldn't be read"
        if not address or not account_id:
            return "", "", "its sign-in token doesn't say"
        if self._confirmed_admin == (address, account_id):
            return address, account_id, ""
        try:
            record = parse_one(await self.runner.run_authenticated(
                self.domain, GAMCommands.info_user(address, fields=ACCOUNT_ID_FIELDS)))
        except Exception as exc:  # noqa: BLE001 - any failed read leaves the admin unconfirmed
            return "", "", f"GAM couldn't read {address}: {exc}"
        if record.get("id") != account_id:
            return "", "", f"GAM reads {address} as another account than the sign-in token's"
        self._confirmed_admin = (address, account_id)
        return address, account_id, ""

    async def cut_off_refusal(self, commands: Iterable[Sequence[str]], *, previewing: bool = False) -> str:
        """Why ``commands`` must not run, or "": any that would cut off the admin GamGUI signs in as signs the
        app out with no way back from here. Compared by Google account ID: GAM reads each address as it will
        be sent, and an alias or a renamed address reads as the account behind it. Only an account GAM reads
        now, with an ID, can be cut off; anything else refuses, at the cost of a write GAM would refuse anyway.
        ``_run_write`` asks before every such write, whoever called it. A preview asks too, to say so early
        (``previewing``); there an address no one holds passes, since an earlier step of a sequence may restore
        it, and the run reads it again when that step has run."""
        addresses = list(dict.fromkeys(a for a in map(cut_off_account, commands) if a is not None))
        if not addresses:
            return ""
        admin, admin_id, why_not = await self._admin_identity()
        if not admin:
            return (f"GamGUI can't confirm which account it signs in as ({why_not}), so a change that could sign it "
                    "out isn't made here. Import the credentials again on Setup, or make the change in the Admin console.")
        own = ": this would sign GamGUI out, with no way back from here. Make the change in the Admin console, or from another admin's setup."
        for address in addresses:
            shown = address.strip()
            if shown.lower() == admin:
                return f"{shown} is the admin GamGUI is connected as{own}"
            try:
                records = parse_records(await self.runner.run_authenticated(
                    self.domain, GAMCommands.info_user(address, fields=ACCOUNT_ID_FIELDS)))
            except GAMError as exc:
                if exc.kind == GAMErrorKind.NOT_FOUND:
                    if previewing:
                        continue
                    return f"GAM has no account {shown}, so nothing ran. Check the address and preview again."
                return f"Couldn't check whose account {shown} is ({exc}), so nothing ran. Preview again."
            except Exception as exc:  # noqa: BLE001 - fail closed: an account it can't read can't be ruled out
                return f"Couldn't check whose account {shown} is ({exc}), so nothing ran. Preview again."
            # One record with Google's digits for an ID, or it says nothing about whose account this is.
            account_id = records[0].get("id") if len(records) == 1 else None
            if not (isinstance(account_id, str) and account_id.isascii() and account_id.isdigit()):
                return f"GAM didn't say whose account {shown} is, so nothing ran. Preview again."
            if account_id == admin_id or str(records[0].get("primaryEmail") or "").strip().lower() == admin:
                return f"{shown} is the account GamGUI is connected as ({admin}){own}"
        return ""

    # --- internals ---------------------------------------------------------------------
    @_watched
    async def _run_write(
        self,
        action: str,
        target: str,
        argv: List[str],
        risk: RiskLevel,
        about: Optional[Dict[str, str]] = None,
        tolerate_kinds: tuple = (),
        audit_argv: Optional[List[str]] = None,
        secrets: Sequence[str] = (),
        timeout: Optional[float] = None,
        verify: Optional[Callable[[str], str]] = None,
        noted: Optional[Callable[[str, str], Dict[str, str]]] = None,
        stdin: Optional[str] = None,
    ) -> ChangeResult:
        """Run a mutation; audit it. ``tolerate_kinds`` lists GAMErrorKinds that count as success for
        a *best-effort* bulk op (e.g. an all-users sweep where 'not found' / own-calendar are expected)
        — only when every error line GAM printed is one of them.

        ``audit_argv`` is what gets recorded and surfaced in the preview when the real ``argv`` carries
        a secret that must never touch the audit log or the UI — e.g. a create-user temp password.
        ``secrets`` are those values themselves: every occurrence is masked in the shown argv, the error
        text (GAM echoes the command line on a usage error) and the audit record. By value, so no
        neighbouring token can shift it; the positional masks in audit/errors are the second layer.
        ``timeout`` overrides the runner's default — a domain-wide (``all users``) call needs longer.
        ``about`` is what else the write concerned, recorded in the audit ``extra`` under the key that names
        it (``group``, ``scope``, ``event``, ``command``…) — once filed as ``group`` whatever it was.
        ``verify`` reads the output of a run that exited 0, for a command GAM can leave undone without a word: what it says is the failure.
        ``stdin`` is fed to GAM's standard input (a `csv -` write's rows, roadmap 5.4): never audited or shown.
        ``noted`` reads what the write's own output says to keep on its record and its result (the link of the Sheet an export
        made), from GAM's stdout and stderr whether it exited 0 or not: a warning exit can follow the write itself. Never the output."""
        named = {k: v for k, v in (about or {}).items() if v}
        shown = redact_secrets(audit_argv if audit_argv is not None else argv, secrets)   # never the raw secret
        preview = ChangePreview(connector_id=self.id, target=target, summary=action, risk=risk, argv=shown)
        try:
            refusal = await self.cut_off_refusal([argv])
        except Exception as exc:  # noqa: BLE001 - fail closed, and on the record: the check itself broke
            refusal = f"Couldn't check whose account this is ({exc}), so nothing ran."
        if refusal:
            self.audit.record(action, target=target, argv=shown, ok=False,
                              extra={**named, "error": refusal, "tolerated": False}, secrets=secrets, domain=self.domain)
            refusal = redact_secrets(refusal, secrets)
            return ChangeResult(preview=preview, ok=False, detail=refusal, remediation=refusal)
        try:
            fed = {"stdin": stdin} if stdin is not None else {}   # only when there is some: tests' fakes take the old keywords
            out = await self.runner.run_authenticated(self.domain, argv, timeout=timeout, serialize=True, **fed)
        except asyncio.CancelledError:
            # Interrupted — quitting cancels an in-flight job (server._lifespan); the runner has
            # already stopped gam and wiped its dir. A BaseException, so `except Exception` below
            # never saw it and the write went unaudited, even an hour-long sweep that may have
            # changed half the domain. Record it, then let the cancellation finish.
            self.audit.record(
                action, target=target, argv=shown, ok=False,
                extra={**named, "error": INTERRUPTED, "tolerated": False},
                secrets=secrets, domain=self.domain,
            )
            raise
        except Exception as exc:
            # Every error line must be tolerable: a sweep's stderr holds one line per entity, and one
            # real failure among the benign notices is a failure (GAMError.kinds, not just .kind).
            kinds = getattr(exc, "kinds", None)
            tolerated = bool(tolerate_kinds and kinds and kinds <= set(tolerate_kinds))
            error = redact_secrets(str(exc), secrets)
            kept = noted(getattr(exc, "stdout", "") or "", getattr(exc, "stderr", "") or "") if noted is not None else {}
            self.audit.record(
                action, target=target, argv=shown, ok=tolerated,
                extra={**named, **kept, "error": error, "tolerated": tolerated},
                secrets=secrets, domain=self.domain,
            )
            if tolerated:
                return ChangeResult(preview=preview, ok=True,
                                    detail="Completed (best-effort — per-user 'not shared', 'no Calendar' "
                                           "and own-calendar notices are expected and were skipped).")
            remediation = exc.remediation if isinstance(exc, GAMError) else _WRITE_FAILED
            return ChangeResult(preview=preview, ok=False, detail=error, remediation=remediation,
                                kind=exc.kind if isinstance(exc, GAMError) else None, noted=kept)
        kept = noted(out, "") if noted is not None else {}
        if verify is not None and (short := redact_secrets(verify(out), secrets)):
            self.audit.record(action, target=target, argv=shown, ok=False, extra={**named, **kept, "error": short, "tolerated": False}, secrets=secrets, domain=self.domain)
            return ChangeResult(preview=preview, ok=False, detail=short, remediation=short, noted=kept)
        unrecorded = ""
        try:
            self.audit.record(
                action, target=target, argv=shown, ok=True,
                extra={**named, **kept} or None,
                secrets=secrets, domain=self.domain,
            )
        except OSError as exc:
            # The write happened, so it must not read as failed: a temporary password would be lost with nobody told.
            logger.error("audit record failed after %s succeeded: %s", action, type(exc).__name__)
            unrecorded = f"It worked, but the audit log couldn't record it ({exc.strerror or type(exc).__name__})."
        return ChangeResult(preview=preview, ok=True, detail=unrecorded, output=redact_secrets(out, secrets), noted=kept)
