"""The local FastAPI app.

It is bound to loopback only and gated by a per-launch token (set as a cookie on first load), so
no other local process or user can drive it. The native window (``gamgui/app.py``) points a
WKWebView at it; in dev you can also open the printed URL in a browser.

This module exposes an app *factory* so tests can inject a mock-backed connector and run the whole
HTTP layer offline.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware

from ..core.calendar_index import CalendarIndex, default_index_path
from ..core.connectors.gam_connector import GAMConnector
from ..core.gam.runner import GAMRunner
from ..core.roster_store import RosterStore
from ..core.secrets.ephemeral import sweep_stale_configs
from ..core.secrets.vault import SecretsVault, store_name
from ..core.usercache import UserCache
from .jobs import ONE_STEP, tray, watch_writes
from .previews import Previews
from ..core import clock, fsys

_WEB_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(_WEB_DIR / "templates"))


def _jobs_tray(request) -> tuple:
    """base.html's jobs tray (plan U5), on every page; a page rendered with no app behind it lists none."""
    app = request.scope.get("app") if isinstance(request, Request) else None
    return tray(getattr(getattr(getattr(app, "state", None), "gamgui", None), "jobs", None) or {})


def _active_tenant(request) -> tuple:
    """base.html's tenant (plan U10b), on every page: the connected domain, the admin its ``oauth2.txt`` names (when
    it names one), and the other domains the Keychain holds credentials for, which the header's domain menu offers
    (plan F6) — ("", "", ()) with no connector, or no app behind the page."""
    app = request.scope.get("app") if isinstance(request, Request) else None
    st = getattr(getattr(app, "state", None), "gamgui", None)
    conn = getattr(st, "connector", None)
    if st is None or conn is None:
        return "", "", ()
    active = conn.domain.lower()               # domains are case-insensitive; setup kept whatever was typed
    try:
        admin = st.vault.oauth_admin_email(conn.domain)
    except Exception:  # a locked or unreadable Keychain must not break every page
        admin = ""
    try:
        listed = st.vault.list_domains()
    except Exception:  # the same: no menu, and the header still names the domain
        listed = []
    # One entry per domain: a spelling from before domains were lowercased is the same tenant (Setup removes it).
    others: dict = {}
    for d in sorted(listed, key=lambda d: d != d.lower()):      # the lowercase spelling first, where both are kept
        if d.lower() != active:
            others.setdefault(d.lower(), d)
    return active, admin, tuple(sorted(others.values(), key=str.lower))


def ago(seconds: Optional[float]) -> str:
    """A cached list's age in words, for its "as of" label (plan U12b)."""
    s = int(seconds or 0)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    return f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} d ago"


def cell(value) -> str:
    """A result value as a person reads it: a structured value GAM returned as JSON (a user's name, a
    list of aliases) was shown as Python's repr. Lists join with ", ", a name dict shows the name
    (fullName, else given + family), any other dict reads "key: value · key: value". The CSV export
    keeps the raw data."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(cell(v) for v in value)
    if isinstance(value, dict):
        if value.get("fullName"):
            return str(value["fullName"])
        if value.get("givenName") or value.get("familyName"):     # a name without its fullName
            return " ".join(str(value[k]) for k in ("givenName", "familyName") if value.get(k))
        return " · ".join(f"{k}: {cell(v)}" for k, v in value.items())
    return str(value)


TEMPLATES.env.filters["ago"] = ago
TEMPLATES.env.filters["cell"] = cell
TEMPLATES.env.globals["jobs_tray"] = _jobs_tray
TEMPLATES.env.globals["active_tenant"] = _active_tenant
TEMPLATES.env.globals["credential_store"] = store_name
TEMPLATES.env.globals["on_windows"] = lambda: fsys.windows()   # looked up each time, so a test can switch it
# The header's screens, in order (base.html's nav); a switch from the domain menu reloads the one it was on (routes/setup).
SCREENS = (("/", "Home"), ("/users", "Users"), ("/groups", "Groups"), ("/signatures", "Signatures"),
           ("/calendars", "Calendars"), ("/classroom", "Classroom"), ("/builder", "Builder"), ("/onboard", "Onboard"),
           ("/lifecycle", "Lifecycle"), ("/incident", "Incident"), ("/phishing", "Phishing"), ("/reports", "Reports"),
           ("/audit", "Audit"))
TEMPLATES.env.globals["screens"] = SCREENS
TOKEN_COOKIE = "gamgui_token"  # noqa: S105 — a cookie name, not a secret
DOMAINS_RETRY = 600   # seconds before a failed `gam print domains` is tried again (a success is kept)



class CachePatches:
    """A bulk run's cache updates, batched: ``add`` each account as GAM accepts it; the cached list is rebuilt at most once
    a ``every`` seconds and on ``flush`` (call it in the run's ``finally``)."""

    def __init__(self, st, changes: dict, every: float = 1.0) -> None:
        self.st, self.changes, self.every = st, changes, every
        self.pending: list = []
        self.last = clock.now()

    def add(self, item) -> None:
        self.pending.append(getattr(item, "primary_email", item))
        if clock.now() - self.last >= self.every:
            self.flush()

    def flush(self) -> None:
        if self.pending:
            self.st.patch_users(self.pending, **self.changes)
            self.pending = []
        self.last = clock.now()

@dataclass
class AppState:
    vault: SecretsVault
    runner: GAMRunner
    audit_domain: str = ""              # the active Workspace domain, if configured
    connector: Optional[GAMConnector] = None
    token: str = ""
    user_cache: UserCache = field(default_factory=UserCache)
    group_cache: UserCache = field(default_factory=UserCache)  # cached `gam print groups` for the pickers
    course_cache: UserCache = field(default_factory=UserCache)  # cached Classroom classes, for the Classes finder
    drive_cache: UserCache = field(default_factory=UserCache)   # cached shared drive list, for the Shared drives finder
    # A shared drive member change's read-again and write, one at a time (routes/drives.apply): two confirm steps clicked
    # together could each see the other manager and both remove one.
    drive_member_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    course_index_failed: Optional[tuple] = None  # (clock.now(), what to say) of the last failed index read: not re-run per keystroke
    jobs: dict = field(default_factory=dict)  # id -> web.jobs.Job, for polled progress on long batch ops
    previews: Previews = field(default_factory=Previews)  # per flow: single-use token -> what a preview showed
    calendar_index: Optional[CalendarIndex] = None  # persistent calendar name-search index (derived data)
    cal_index_job_id: str = ""  # the in-flight index-rebuild job, if any (guards double-rebuilds)
    connected_apps: Optional[tuple] = None  # (AppsRead, when) from the last read on this connector
    connected_apps_job_id: str = ""  # the last connected-apps read's job (guards a second domain-wide read)
    mail_review: Optional[tuple] = None  # (MailReview, when) from the last mail review on this connector (roadmap 3.2)
    mail_review_job_id: str = ""  # the last mail review's job (guards a second domain-wide read)
    audit_runs: dict = field(default_factory=dict)      # run key -> core.audit_runs.RunResult, the last finished run on this connector (F3)
    audit_run_jobs: dict = field(default_factory=dict)  # run key -> its last job id (guards a second run of the same kind)
    offboard_jobs: dict = field(default_factory=dict)  # leaver (lowercase) -> their running offboarding's job id
    catalog: object = None  # the GAM command catalog (lazy-loaded by the Builder route)
    builder_sequence: list = field(default_factory=list)  # the working drag-built command sequence
    builder_last_result: Optional[dict] = None  # last read-command result set, for the CSV download
    runbooks: object = None  # onboarding role templates + welcome email (lazy-loaded by the route)
    sig_templates: object = None  # saved HTML signature templates (lazy-loaded by the signatures route)
    signature_backups: object = None  # each run's replaced signatures, kept for Put Back (roadmap 4.1; lazy, _common)
    schedules: object = None   # each domain's audit-run schedules (plan F7a; lazy: _common.schedule_stores)
    kept_runs: object = None   # the tables of a scheduled run's last runs, kept on this computer (F7a; lazy, with it)
    offboard_templates: object = None  # saved offboarding routines (lazy-loaded by the lifecycle route)
    incident_store: object = None      # the incidents kept here (lazy: routes/_common.incident_store)
    roster_store: Optional[RosterStore] = None   # the SIS roster kept per domain (Classroom import, plan 2026-11-11 C2)
    roster_compare: Optional[dict] = None   # the last compare with Classroom: domain, roster hash, when, ChangeList (C3)
    roster_compare_job: str = ""            # the domain's compare (one at a time per roster; one replaced runs out unseen)
    roster_compare_sha: str = ""            # the kept roster that compare is of: a new upload makes it stale
    # A spreadsheet picked but not yet read (plan C5.3): its name, bytes and domain, held in memory while the operator maps
    # its columns. Never written to disk; dropped on a read, a cancel, a purge, a new upload or a tenant switch.
    roster_pending: Optional[dict] = None
    roster_maps: object = None              # saved column maps (lazy: routes/roster.map_store)
    incident_store_problem: str = ""
    incident_open: str = ""            # the open incident's ID, on this connector
    incident_open_job: str = ""        # the job reading its saved logs
    incident_evidence: object = None   # its saved reads put together: what a pull saved to it is added to, in memory
    incident_saved: list = field(default_factory=list)              # each saved read's name
    incident_saved_unreadable: list = field(default_factory=list)   # and those that couldn't be read
    incident_swept: set = field(default_factory=set)   # the addresses a saved read of every account was made from
    incident_known: object = None      # the sign-ins marked as theirs (lazy: routes/_common.known_sign_ins)
    incident_known_problem: str = ""
    incident_nobody: object = None     # what Find showed nobody here has (lazy: routes/_common.nobody_has_checks)
    incident_nobody_problem: str = ""
    incident_report: object = None     # (what it's made of, the report): made at most once for each change of that
    incident_export: object = None     # (its token, its private temp file, the incident's ID): a made export waiting to be saved
    incident_groups: object = None     # the members of the groups an email reached, on this connector (core/incident/groups.py)
    incident_groups_job: str = ""
    incident_pick: object = None       # Do It Here: (the person, the one fix to pick, the computer's ID, when it registered) until another check is asked for
    incident_lock_ran: bool = True     # the last run held the lock's reset or sign-out
    incident_check: object = None      # the last Check Account, on this connector
    incident_check_job: str = ""       # its job, which guards a second check
    incident_run_job: str = ""         # the last Secure run's job, which guards a check during it
    incident_done: dict = field(default_factory=dict)   # the switched steps the last run finished, by the person: only theirs
    incident_pull: object = None       # the last pull of the logs, on this connector
    incident_pull_job: str = ""
    incident_reading: object = None    # (the pull it read, the reader's findings): worked out once a pull
    incident_progress: dict = field(default_factory=dict)   # each log of the pull going on
    phishing_found: object = None      # the last Find, on this connector
    phishing_job_id: str = ""          # the last Find's job (guards a second domain-wide search)
    phishing_kept_rows: list = field(default_factory=list)   # the last Find's CSV rows, once a run has dropped its counts
    phishing_recipients: list = field(default_factory=list)  # the last recipients list's CSV rows
    domains_held: Optional[tuple] = None  # (connector, domains, read ok, when) — see tenant_domains
    gam_version_held: Optional[tuple] = None  # (the binary's stat key, `gam version`'s first line) — see gam_version
    switches: int = 0   # tenant switches so far — see tenant_key
    switching: str = ""  # the domain whose access check a switch or verify is running: one at a time (routes/setup, F6)

    def __post_init__(self) -> None:
        self.previews.bind(self.tenant_key)
        if self.connector is not None:
            self.connector.on_write = watch_writes(self.jobs)

    def _tenant(self) -> str:
        """The active domain, lowercased — what a held preview is bound to (``Previews.bind``)."""
        return (getattr(self.connector, "domain", "") or "").lower()

    def tenant_key(self) -> tuple:
        """Which tenant is active, as a request captures it before its first directory read: the switch
        count and the domain. A preview binds to it (``Previews.hold(..., tenant=)``) and the Builder keeps
        a read's rows only under it, so reads that straddled a switch — even one away and back, which may
        have mixed both tenants — are neither run nor served on the tenant active when they finished."""
        return (self.switches, self._tenant())

    def activate(self, connector: GAMConnector) -> None:
        """Make ``connector`` the active tenant (a verify that passed; a switch, plan U10b). The directory
        caches are dropped either way; another domain also drops every held preview, the Builder's
        last result, each earlier run's Retry and a report export waiting to be saved, so nothing read or previewed
        on the old tenant is served or run on the new one (review 2: R5, R11), and stops what is running
        after its current step (plan F6). The calendar index checks its own stored domain; ``tenant_domains`` and the
        caches' generation (``UserCache.get``) are keyed to the connector, so they follow on their own."""
        changed = self._tenant() != connector.domain.lower()
        connector.on_write = watch_writes(self.jobs)
        self.connector = connector
        self.audit_domain = connector.domain
        self.invalidate_users()
        self.invalidate_groups()
        self.course_cache.invalidate()
        self.drive_cache.invalidate()
        self.course_index_failed = None
        self.roster_compare = None             # compared on the tenant being replaced
        self.roster_compare_job = ""           # and its compare, still running, is the old tenant's: never shown here
        self.roster_compare_sha = ""
        self.roster_pending = None             # a spreadsheet picked on the tenant being replaced
        self.gam_version_held = None   # setup re-reads the version on the next Home
        self.connected_apps = None     # read with the connector being replaced
        self.connected_apps_job_id = ""
        self.mail_review = None        # read with the connector being replaced
        self.mail_review_job_id = ""
        self.audit_runs = {}           # read with the connector being replaced
        self.audit_run_jobs = {}
        self.incident_open = ""        # opens only while connected to its domain
        self.incident_open_job = ""
        self.incident_evidence = None
        self.incident_saved = []
        self.incident_saved_unreadable = []
        self.incident_swept = set()
        self.incident_report = None
        self.incident_groups = None
        self.incident_groups_job = ""
        self.incident_pick = None
        self.incident_check = None     # read with the connector being replaced
        self.incident_check_job = ""
        self.incident_run_job = ""
        self.incident_done = {}
        self.incident_pull = None
        self.incident_pull_job = ""
        self.incident_reading = None
        self.incident_progress = {}
        self.phishing_found = None
        self.phishing_job_id = ""
        self.phishing_kept_rows = []
        self.phishing_recipients = []
        if changed:
            self.switches += 1
            self.previews.clear()
            self.builder_last_result = None
            self._end_the_old_tenants_runs(connector.domain.lower())
            held, self.incident_export = self.incident_export, None    # a report made there, not saved yet
            if isinstance(held, tuple):                                # (its token, its temp file, the incident's ID)
                with suppress(OSError):
                    os.unlink(held[1])

    def _end_the_old_tenants_runs(self, domain: str) -> None:
        """A switch to another domain (plan F6) asks every running job to stop, as Stop does: each loop finishes the
        step in hand on the connector it started with — so its records name the old domain — then ends. A one-call
        read finishes, and the result-keeping checks (``st.connector is conn``) drop it. No run from before is offered a
        Retry here (``before_switch``): it would preview the old tenant's people on this one. ``retry`` itself stays: a
        running panel names its target with it (the group, the org unit)."""
        for job in self.jobs.values():
            job.before_switch = True
            if not job.finished and job.kind != ONE_STEP:
                job.stop_why = f"Stopped: you switched to {domain}"
                job.cancel_requested = True

    async def gam_version(self) -> str:
        """``gam version``'s first line, for Home. Held until the binary changes (a re-vendor: its path,
        inode, size or mtime) or a tenant is activated — Home ran the subprocess on every load. No binary,
        or a failed read, is "" and isn't held, so the next load tries again."""
        binary = self.runner.gam_binary
        try:
            info = os.stat(binary)
        except OSError:
            self.gam_version_held = None
            return ""
        key = (str(binary), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        held = self.gam_version_held
        if held and held[0] == key:
            return held[1]
        try:
            first = next(iter((await self.runner.version()).splitlines()), "")
            # "GAM 7.48.11 - https://github.com/GAM-team/GAM - pyinstaller" reads as "GAM 7.48.11".
            version = (re.match(r"GAM \S+", first) or [first])[0]
        except Exception:  # noqa: BLE001 — Home shows no version rather than failing
            return ""
        if version:
            self.gam_version_held = (key, version)
        return version

    async def users(self, force: bool = False, stale_ok: bool = False) -> list:
        """The cached user list (one ``gam print users`` shared by the list + reports). ``stale_ok`` only
        for a page that shows its age (``as_of`` in the template): past the TTL it gets the old list while
        one refresh runs behind it (plan U12b). Anything that decides on the list — offboarding's
        address check — leaves it off, so it reads fresh or fails."""
        conn = self.connector
        if conn is None:
            return []
        from ..core.gam.commands import CACHE_FIELDS

        return await self.user_cache.get(lambda: conn.list_users(fields=CACHE_FIELDS), force=force,
                                         stale_ok=stale_ok)

    def invalidate_users(self) -> None:
        self.user_cache.invalidate()

    def patch_user(self, email: str, **changes) -> None:
        """A write to one account whose new values are known (plan U12): that cached record takes
        ``changes`` (GAMUser fields), or is removed when there are none (a delete), so the next page
        doesn't re-run ``gam print users``. An address that isn't a cached primary drops the list."""
        key = email.strip().lower()
        self.user_cache.patch(lambda u: u.primary_email.lower() == key,
                              (lambda u: replace(u, **changes)) if changes else None)

    def patch_users(self, emails, **changes) -> None:
        """``patch_user`` for many accounts with the same known change, in one rebuild of the cached list."""
        self.user_cache.patch_many((e.strip().lower() for e in emails), lambda u: u.primary_email.lower(),
                                   (lambda u: replace(u, **changes)) if changes else None)

    def batched_patch(self, **changes) -> "CachePatches":
        """What a bulk run's ``on_set`` feeds: each account GAM accepted, applied to the cache at most once a second and
        once at the end (``flush``), never a whole-list rebuild per account (docs/scale.md)."""
        return CachePatches(self, changes)

    async def groups(self, force: bool = False, stale_ok: bool = False) -> list:
        """The cached group list (one ``gam print groups``), shared by the pickers; ``stale_ok`` as for ``users``."""
        conn = self.connector
        if conn is None:
            return []
        return await self.group_cache.get(conn.list_groups, force=force, stale_ok=stale_ok)

    def invalidate_groups(self) -> None:
        self.group_cache.invalidate()

    async def courses(self, force: bool = False, stale_ok: bool = False) -> list:
        """The cached Classroom index: every active or not-yet-accepted class, from one `gam print courses` without
        `owneremail` (that costs a Directory read per owner; the Classes finder names owners from the directory cache).
        ``stale_ok`` as for ``users``. Read only: GamGUI never writes to Classroom."""
        conn = self.connector
        if conn is None:
            return []

        async def fetch() -> list:
            return await conn.list_courses(states=("active", "provisioned"), owner_email=False)
        return await self.course_cache.get(fetch, force=force, stale_ok=stale_ok)

    async def drives(self, force: bool = False, stale_ok: bool = False) -> list:
        """The cached shared drive list (roadmap 4.7), for the finder; ``stale_ok`` as for ``users``. A change reads the
        drive's members fresh, never this."""
        conn = self.connector
        if conn is None:
            return []
        return await self.drive_cache.get(conn.shared_drives, force=force, stale_ok=stale_ok)

    async def tenant_domains(self) -> tuple:
        """The domains an internal address ends in: the primary, secondaries and domain aliases, from one
        ``gam print domains`` per connector (a tenant switch makes a new one). If that read fails — the
        admin's grant may lack the domain scope — just the primary, and the read is tried again after
        ``DOMAINS_RETRY``, not on every filter keystroke."""
        conn = self.connector
        primary = ((conn.domain if conn else "") or self.audit_domain or "").lower()
        if conn is None:
            return (primary,) if primary else ()
        held = self.domains_held
        if held and held[0] is conn and (held[2] or time.monotonic() - held[3] < DOMAINS_RETRY):
            return held[1]
        try:
            found, ok = await conn.list_domains(), True
        except Exception:  # noqa: BLE001 — the lens falls back to the primary, as it did before
            found, ok = [], False
        domains = tuple(dict.fromkeys(d for d in (primary, *found) if d))
        self.domains_held = (conn, domains, ok, time.monotonic())
        return domains

    @classmethod
    def create(cls, vault: Optional[SecretsVault] = None, token: Optional[str] = None) -> "AppState":
        sweep_stale_configs()  # clean up any credential temp dirs orphaned by a prior crash/kill
        vault = vault or SecretsVault()
        runner = GAMRunner(vault=vault)
        # With credentials for several domains the first (sorted) starts active: every page's header
        # names it, and /setup switches to another through the same verify (plan U10b).
        domains = vault.list_domains()
        domain = domains[0] if domains else ""
        connector = GAMConnector(runner=runner, domain=domain) if domain else None
        return cls(
            vault=vault,
            runner=runner,
            audit_domain=domain,
            connector=connector,
            token=token or secrets.token_urlsafe(24),
            calendar_index=CalendarIndex(default_index_path()),
        )


def loopback_hosts(port: int) -> frozenset:
    """The Host values the real app answers to: its own loopback port, by address or by name."""
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


class TokenGateMiddleware(BaseHTTPMiddleware):
    """Reject a foreign Host and cross-origin callers, allow static assets, else require the launch
    token (cookie, else ?token= which sets it).

    The Host check comes first, before even /healthz: a DNS-rebound page (evil.example resolving to
    127.0.0.1) is same-origin with itself, so the origin check can't see it, but its requests carry
    its own name in Host. Starlette's TrustedHostMiddleware can't do this — it drops the port.

    The origin check comes next because the cookie alone is not enough: cookies are not port-scoped
    (RFC 6265 §8.5), so SameSite=Strict treats *every* port on 127.0.0.1 as the same site. Without
    this, a page served by any other local process could fire a form POST at us — a simple request,
    so no preflight — and the browser would helpfully attach our token cookie.

    Also stamps security headers on every response: the CSP below, nosniff, and no-referrer (so the
    ?token= in the first URL can't leak to another origin via the Referer header)."""

    # script-src 'self': every script is a same-origin file (no inline <script>, no on*= handler, no
    # eval — htmx's allowEval is off), so an injected script or handler in a template is inert.
    # style-src keeps 'unsafe-inline' because a signature preview is a srcdoc iframe, which inherits
    # this policy, and signature HTML is styled inline (as email HTML must be); the progress bars'
    # style= widths, base.html's <style> and htmx's indicator <style> rely on it too. img-src allows
    # any https: image for the same previews (signature logos live on remote hosts). The fonts are
    # bundled under /static/fonts, so no other origin is allowed.
    CSP = "; ".join((
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "font-src 'self'",
        "img-src 'self' https: data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
    ))

    SECURITY_HEADERS = {
        "Content-Security-Policy": CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }

    # Sec-Fetch-Site values that mean another origin initiated this. "same-site" is included on
    # purpose: that is exactly the other-port-on-loopback case. Anything else (including a missing
    # header, or a value a future browser invents) falls through to the Origin check below.
    CROSS_ORIGIN_FETCH_SITES = frozenset({"cross-site", "same-site"})

    def __init__(self, app, token: str, allowed_hosts) -> None:
        super().__init__(app)
        self._token = token
        self._allowed_hosts = allowed_hosts

    def _token_ok(self, candidate: "str | None") -> bool:
        # Constant-time compare (defence-in-depth vs. a local process timing the loopback auth).
        # Compared as UTF-8 bytes: compare_digest's str form rejects codepoints > 127 with a
        # TypeError, and a cookie or query string can carry those, which would turn a bad token
        # into a 500 instead of a 403.
        if candidate is None:
            return False
        return secrets.compare_digest(candidate.encode("utf-8"), self._token.encode("utf-8"))

    def _same_origin(self, request: Request) -> bool:
        if request.headers.get("sec-fetch-site", "").lower() in self.CROSS_ORIGIN_FETCH_SITES:
            return False
        origin = request.headers.get("origin")
        if origin is None:
            # Browsers always send Origin cross-origin, so absence means a same-origin navigation
            # or a non-browser client (the native WKWebView's initial load, curl, the test client).
            return True
        # Host has already been checked against our own authority, so Origin must match it.
        return origin.casefold() == f"{request.url.scheme}://{request.headers.get('host', '')}".casefold()

    def _secure(self, response):
        for key, value in self.SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        return response

    async def dispatch(self, request: Request, call_next):
        if request.headers.get("host", "").casefold() not in self._allowed_hosts:
            return self._secure(JSONResponse({"error": "forbidden"}, status_code=403))

        if not self._same_origin(request):
            return self._secure(JSONResponse({"error": "forbidden"}, status_code=403))

        path = request.url.path
        if path == "/static" or path.startswith("/static/") or path == "/healthz":
            return self._secure(await call_next(request))

        if self._token_ok(request.cookies.get(TOKEN_COOKIE)):
            return self._secure(await call_next(request))

        if self._token_ok(request.query_params.get("token")):
            response = await call_next(request)
            # A session cookie: the token is regenerated every launch, so persisting it for a day
            # only widens the window in which it can be lifted out of the browser's cookie jar.
            response.set_cookie(TOKEN_COOKIE, self._token, httponly=True, samesite="strict")
            return self._secure(response)

        return self._secure(JSONResponse({"error": "forbidden"}, status_code=403))


@asynccontextmanager
async def _lifespan(app: "FastAPI"):
    yield
    # Bulk apply, offboarding, and the calendar scan are fire-and-forget `asyncio.create_task` jobs
    # (return fast, poll for progress). On shutdown, cancel any still in flight so the loop can close
    # instead of blocking on their in-flight gam subprocesses — a graceful quit for the real app, and
    # (with a context-managed TestClient) a teardown that doesn't hang on the asyncio child-watcher,
    # which is what made the "job started" route tests flake on Linux/py3.12.
    st = getattr(app.state, "gamgui", None)
    for job in list(getattr(st, "jobs", {}).values()) if st else []:
        task = getattr(job, "task", None)
        if task is not None and not task.done():
            task.cancel()


def create_app(state: AppState, *, allowed_hosts) -> FastAPI:
    """``allowed_hosts`` is the exact Host set the gate accepts: ``loopback_hosts(port)`` for the
    real server; tests pass TestClient's "testserver". Required, so no caller gets a permissive default."""
    if isinstance(allowed_hosts, str):  # a bare string would allow each of its characters
        raise TypeError("allowed_hosts must be a collection of exact Host header values")
    hosts = frozenset(h.casefold() for h in allowed_hosts)
    app = FastAPI(title="GamGUI", docs_url=None, redoc_url=None, lifespan=_lifespan)
    app.state.gamgui = state
    app.add_middleware(TokenGateMiddleware, token=state.token, allowed_hosts=hosts)
    # Ensure the dir exists before mounting — a fresh clone or a stripped bundle may lack it,
    # and StaticFiles raises on a missing directory.
    static_dir = _WEB_DIR / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        return JSONResponse({"ok": True})

    # Imported here (not at module top) to avoid a cycle: routes import TEMPLATES from this module.
    from .routes.audit import router as audit_router
    from .routes.files import router as files_router
    from .routes.audit_runs import router as audit_runs_router
    from .routes.builder import router as builder_router
    from .routes.calendars import router as calendars_router
    from .routes.classroom import router as classroom_router
    from .routes.roster import router as roster_router
    from .routes.groups import router as groups_router
    from .routes.drives import router as drives_router
    from .routes.home import router as home_router
    from .routes.jobs import router as jobs_router
    from .routes.lifecycle import router as lifecycle_router
    from .routes.closeout import router as closeout_router
    from .routes.bulk_csv import router as bulk_csv_router
    from .routes.onboarding import router as onboarding_router
    from .routes.incident import router as incident_router
    from .routes.incident_kept import router as incident_kept_router
    from .routes.incident_logs import router as incident_logs_router
    from .routes.incident_report import router as incident_report_router
    from .routes.licenses import router as licenses_router
    from .routes.phishing import router as phishing_router
    from .routes.reports import router as reports_router
    from .routes.setup import router as setup_router
    from .routes.signatures import router as signatures_router
    from .routes.users import router as users_router

    app.include_router(home_router)
    app.include_router(setup_router)
    app.include_router(users_router)
    app.include_router(licenses_router)
    app.include_router(incident_kept_router)
    app.include_router(incident_logs_router)
    app.include_router(incident_report_router)
    app.include_router(incident_router)
    app.include_router(phishing_router)
    app.include_router(audit_runs_router)
    app.include_router(reports_router)
    app.include_router(groups_router)
    app.include_router(drives_router)
    app.include_router(signatures_router)
    app.include_router(calendars_router)
    app.include_router(classroom_router)
    app.include_router(roster_router)
    app.include_router(lifecycle_router)
    app.include_router(closeout_router)
    app.include_router(bulk_csv_router)
    app.include_router(onboarding_router)
    app.include_router(builder_router)
    app.include_router(audit_router)
    app.include_router(files_router)
    app.include_router(jobs_router)
    return app
