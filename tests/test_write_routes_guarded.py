"""Tripwire: no POST route runs a GAM write on a bare POST, or on a form edited after its preview.

The guard once lived only in the templates: five routes ran a suspend, an event delete, a
company-wide signature overwrite and a full offboarding for any POST that reached them. This file
enumerates every POST route from the app itself, so a new route fails here until it is classified:
either exempt below, with a reason, or GATED with a plausible form. For each gated route, a POST
without the confirmation must reach the mock `gam` with zero writes — a bare one, and the confirm step
the UI renders posted without only its confirmation fields (a bare POST also lacks the preview token,
which a route may check first); and that step, posted back whole as HTMX would post it, must run the
write.

A confirm step that posts the page's live form (``hx-include``) proves only that *a* preview was
confirmed: its ``confirmed=1`` is just as true after the form was edited. Signatures, onboarding, the
bulk department job and the Builder all once ran values nobody had previewed that way. So such a
step must carry its preview's single-use token, its Case must name an ``edit`` made after the
preview — which must write nothing — and a replayed step must not write twice.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional, Union

import pytest
from fastapi.testclient import TestClient

from gamgui.core import guard
from gamgui.core.audit import AuditLog
from gamgui.core.calendar_index import CalendarIndex
from gamgui.core.connectors.gam_connector import GAMConnector
from gamgui.core.gam.runner import GAMRunner
from gamgui.core.onboarding import RunbookStore
from gamgui.core.secrets.vault import InMemoryBackend, SecretsVault
from gamgui.core.signatures import SignatureStore
from gamgui.web.server import AppState, create_app

from .helpers import OAUTH2_FAKE, TEST_HOSTS, gam_writes, wait_for_job

FIXTURES = Path(__file__).parent / "fixtures"
WEB_DIR = Path(__file__).parent.parent / "gamgui" / "web"
TEMPLATES_DIR = WEB_DIR / "templates"
DOMAIN = "example.com"

# --- exempt POST routes, by reason -----------------------------------------------------------------
# Previews: they resolve and render the confirm step (a GAM read at most), never write.
PREVIEWS = {
    "/users/password/preview", "/users/phone/preview", "/phishing/trash/preview", "/incident/secure/preview",
    "/users/bulk/preview", "/users/suspend/preview", "/users/delete/confirm", "/users/ou/preview", "/reports/inactive/preview", "/reports/remind/preview",
    "/calendars/delete/preview", "/calendars/event/preview",
    "/lifecycle/offboard/preview", "/lifecycle/offboard/autoreply", "/signatures/preview",
    "/onboard/preview", "/onboard/bulk/preview", "/builder/preview", "/builder/sequence/preview",
    "/groups/members/remove/preview", "/users/groups/remove/preview",
    "/signatures/retry", "/users/bulk/retry",   # a finished run's failures, previewed (plan U5)
    "/signatures/putback/preview",   # roadmap 4.1: a kept run's old signatures, previewed
    "/groups/members/remove-many/preview", "/groups/members/remove-many/retry",   # roadmap 3.5: read the group, hold who
    "/users/bulk-ou/preview", "/users/bulk-ou/retry",   # roadmap 4.2: read the tree and the group, hold the unit and who
    "/reports/suspended-licenses/preview",   # roadmap 4.3: read the seats and the directory, hold the suspended accounts' seats
    "/builder/sheet/preview",   # plan F4: a read's export to a Sheet, held; its one GAM call is the scope check, a read
    "/users/licenses/preview",   # roadmap 4.3: read the seats and their account, hold the one change
    "/groups/settings/preview",   # roadmap 4.4: read the group's settings, hold the ones the form changes
    "/drives/preview",   # roadmap 4.7: read the drive's members, hold the one change asked for
    "/lifecycle/closeout/preview",   # roadmap 4.5: read what the leaver has, hold the picked steps
    "/users/csv/preview",   # roadmap 4.6: read the CSV and the directory, hold each person's change
}
# Local state only, no GAM write: the Builder's working sequence, saved templates/roles, the bulk
# onboarding credentials sheet, the setup wizard (Keychain import, printed commands, a read-only
# verify, a tenant switch that is that same verify, and removing an inactive domain's Keychain
# credentials), the calendar index (a read-only scan into a local SQLite file), Reports' connected apps (a
# read-only scan kept in memory), and a job's Stop (a flag its loop reads before the next target: it can only
# mean fewer writes).
LOCAL_ONLY = {
    "/builder/sequence/add", "/builder/sequence/remove", "/builder/sequence/move", "/builder/sequence/clear",
    "/signatures/templates/save", "/signatures/templates/delete",
    "/onboard/role", "/onboard/role/delete", "/onboard/welcome", "/onboard/welcome/delete", "/onboard/bulk/done",
    "/setup/import", "/setup/fresh", "/setup/verify", "/setup/switch", "/setup/remove",
    "/calendars/index/rebuild", "/reports/connected-apps/read", "/reports/mail-review/read", "/jobs/stop",
    "/incident/check", "/incident/logs/pull", "/incident/logs/rest",   # reads only
    # A kept incident: a person's words and saved reads, on this computer. Nothing reaches Google.
    "/incident/kept/new", "/incident/kept/open", "/incident/kept/close", "/incident/kept/details", "/incident/kept/note", "/incident/kept/import",
    # The operator's word about what the logs show, on this computer. And a read of the logs again.
    "/incident/logs/theirs", "/incident/logs/unmark", "/incident/logs/tick", "/incident/logs/untick", "/incident/logs/again", "/incident/logs/warning", "/incident/logs/unwarning", "/incident/logs/phish", "/incident/report/review", "/incident/report/export",
    "/phishing/find", "/phishing/recipients",      # two reads, and one: GAM's dry run changes nothing without doit
    "/lifecycle/templates/save", "/lifecycle/templates/delete", "/lifecycle/templates/default",
    # A SIS roster export read and kept on this computer, or deleted from it (plan 2026-11-11 C2). Nothing reaches Google.
    "/classroom/import/upload", "/classroom/import/purge",
    # A spreadsheet held in memory while its columns are mapped, then read and kept like an export; a map saved by name.
    "/classroom/import/map/preview", "/classroom/import/map/read", "/classroom/import/map/delete", "/classroom/import/map/cancel",
    "/classroom/import/compare",   # reads Classroom only: the change list is never applied (plan 2026-11-11 E2)
    "/reports/runs/start",   # an audit run (plan F3): reads only, its tables kept in memory; its one write is the Inactive preview
    # A run's schedule, and the tables its runs kept on this computer (plan F7a): saved or deleted here. Nothing runs, nothing reaches Google.
    "/reports/runs/schedule", "/reports/runs/kept/delete",
}
# Single-target LOW writes: one account/calendar, reversible, and guard.evaluate asks no confirmation
# for them. (/calendars/share to a group under the bulk threshold also fans out an additive subscribe
# to its members; a larger group renders the /calendars/share/group confirm step instead, GATED below.)
LOW_WRITES = {
    "/users/signature", "/users/signout", "/users/groups/add",
    "/users/delegate/add", "/users/delegate/remove", "/users/organization",
    "/users/calendar/add", "/users/calendar/remove", "/users/vacation/set", "/users/vacation/off",
    "/groups/members", "/calendars/share", "/calendars/unshare",
}
EXEMPT = PREVIEWS | LOCAL_ONLY | LOW_WRITES

SEC_CAL = "c_train123@group.calendar.google.com"   # a secondary calendar; owner alice (active) per fixtures
HIRES_CSV = "role,name,email,assignee\nSales,Ada Byte,ada@example.com,it@example.com\n"


def _phishing_found(client) -> None:
    from gamgui.core import phishing
    from gamgui.core.gam.commands import MessageId
    copies = phishing.MessageCopies((phishing.Mailbox("alice@example.com", copies=1),))
    client.app.state.gamgui.phishing_found = phishing.Found([phishing.EmailSearch(MessageId("CAPh1sh+Notice=0001@mail.example.com"), copies, phishing.SpamCopies())])


def _incident_checked(run: str):
    def setup(client) -> None:
        from gamgui.core.incident.check import Account, Check
        client.app.state.gamgui.incident_check = Check("carol@example.com", Account("carol@example.com"), run=run)
    return setup


KEPT_RUN = "0000000000001-guarded"


def _kept_run(client) -> None:   # a Signatures run that kept alice's old signature (roadmap 4.1)
    import json
    from gamgui.web.routes._common import signature_backups
    folder = signature_backups(client.app.state.gamgui).folder
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{KEPT_RUN}.jsonl").write_text(
        json.dumps({"run": KEPT_RUN, "when": 1.0, "what": "alice@example.com"}) + "\n"
        + json.dumps({"email": "alice@example.com", "previous": "Old", "set": "Best,<br>Alice"}) + "\n")


def _sales_role(client) -> None:
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "org_unit": "/Sales"})


def _ten_suspends(client) -> None:   # destructive + bulk: the typed confirmation
    for _ in range(10):
        client.post("/builder/sequence/add", data={"cid": "build.suspend_user", "email": "carol@example.com"})


KEPT_READ = "0123456789ab"


def _a_read_kept(client) -> None:   # a Builder read's table, as _render_read keeps it: what Export to a Google Sheet… names
    from gamgui.core.gam.commands import GAMCommands
    argv = GAMCommands.print_delegates("alice@example.com")
    client.app.state.gamgui.builder_last_result = {
        "id": KEPT_READ, "records": [{"delegateAddress": "boss@example.com"}], "gam": "gam " + " ".join(argv),
        "read": {"command": "build.print_delegates", "argv": argv, "target": "alice@example.com"}, "sensitive": None}


def _another_step(client) -> None:  # the sequence lives on the server: its "edit" is a step added
    client.post("/builder/sequence/add", data={"cid": "build.suspend_user", "email": "alice@example.com"})


# A Case's edit when the confirm step posts only its token and what the operator types: nothing in it names what runs, so
# no later edit of it can change that. The test holds such a step to exactly those fields.
TOKEN_ONLY = "token only"


@dataclass
class Case:
    bare: dict                               # plausible form data (incl. what hx-include adds), no confirmation
    preview: str                             # the route that renders the confirm step
    preview_data: Optional[dict] = None      # its form, when not `bare`
    preview_files: Optional[dict] = None
    typed: dict = field(default_factory=dict)            # what the operator types into the confirm step
    setup: Optional[Callable] = None
    edit: Union[dict, Callable, None] = None  # changed after the preview (fields, or a server-side change)


GATED = {
    "/users/suspend/apply": Case({"email": "alice@example.com", "suspend": "on"}, "/users/suspend/preview",
                                 {"email": "alice@example.com"}),
    "/users/bulk/apply": Case({"store": "Downtown", "group": "", "emails": "alice@example.com"}, "/users/bulk/preview",
                              edit={"store": "Finance", "emails": "alice@example.com\ncarol@example.com"}),
    "/incident/secure/apply": Case({}, "/incident/secure/preview", {"run": "r1", "switch": "forward"}, setup=_incident_checked("r1"),
                                   typed={"confirm_email": "carol@example.com"},
                                   edit=_incident_checked("r2")),    # a check since: the page no longer lists what the preview held
    "/phishing/trash/apply": Case({}, "/phishing/trash/preview", setup=_phishing_found, typed={"confirm_count": "1"},
                                  edit=_phishing_found),   # a Find since: the page no longer lists what the preview held
    "/users/phone/apply": Case({"email": "alice@example.com", "phone": "+1 555 0100"}, "/users/phone/preview",
                               edit={"phone": "+1 555 0199"}),
    "/users/password/apply": Case({"email": "alice@example.com"}, "/users/password/preview",
                                  edit={"email": "carol@example.com"}),
    # Reports' Inactive → suspend (roadmap 3.3): the preview reads the directory again and holds who it found.
    "/reports/inactive/apply": Case({}, "/reports/inactive/preview", preview_data={}, edit={"days": "30"}),
    # Suspended → remove their licenses (roadmap 4.3): the preview reads the seats and the directory again and holds each
    # seat it found on a suspended account (bob's two: one person, so his address is typed). Nothing in the form names them.
    "/reports/suspended-licenses/apply": Case({}, "/reports/suspended-licenses/preview", preview_data={},
                                              typed={"confirm_email": "bob@example.com"}, edit=TOKEN_ONLY),
    # A group's settings (roadmap 4.4): the preview reads them and holds the ones the form changes; the step posts its token.
    "/groups/settings/apply": Case({}, "/groups/settings/preview",
                                   preview_data={"group": "sales@example.com", "whocanjoin": "invited_can_join"},
                                   edit=TOKEN_ONLY),
    # Close Out (roadmap 4.5): the preview reads what the leaver has and holds the picked steps; the step posts its token, and
    # the leaver's address is typed.
    # Change from a CSV (roadmap 4.6): the preview reads the file and the directory and holds each change; the step posts its token.
    "/users/csv/apply": Case({}, "/users/csv/preview",
                             preview_files={"csv_file": ("people.csv", b"email,department\nalice@example.com,Sales\n", "text/csv")},
                             edit=TOKEN_ONLY),
    # A shared drive's members (roadmap 4.7): the preview reads the members and holds the one change; the step posts its token.
    "/drives/apply": Case({}, "/drives/preview", preview_data={"drive": "0AFINANCEuk9PVA", "action": "remove", "member": "07001"},
                          edit=TOKEN_ONLY),
    "/lifecycle/closeout/apply": Case({}, "/lifecycle/closeout/preview",
                                      preview_data={"user": "alice@example.com", "group": "staff@example.com"},
                                      typed={"confirm_email": "alice@example.com"}, edit=TOKEN_ONLY),
    # Put Back (roadmap 4.1): a kept run's old signatures, held by the preview.
    "/signatures/putback": Case({"run": KEPT_RUN}, "/signatures/putback/preview", setup=_kept_run, edit={"run": "another"}),
    # Remove several members (roadmap 3.5): the ticked ones the group still holds, held by the preview.
    "/groups/members/remove-many": Case({"group": "sales@example.com", "pick": ["alice@example.com", "bob@example.com"]},
                                        "/groups/members/remove-many/preview", edit={"picks": "alice@example.com"}),
    # Move many to an org unit (roadmap 4.2): the unit and the people, held by the preview.
    "/users/bulk-ou/apply": Case({"org_unit": "/Sales", "emails": "alice@example.com\ncarol@example.com"},
                                 "/users/bulk-ou/preview", edit={"org_unit": "/Students"}),
    # And its reminder email (No 2SV, No recovery): the card's form holds the text; Send posts it live with the token.
    "/reports/remind/apply": Case({"key": "no_2sv", "subject": "Turn on 2SV", "message": "Please turn it on."},
                                  "/reports/remind/preview", edit={"message": "Something else."}),
    # Move one person to another org unit (roadmap 4.2): the preview reads their unit and the tree again, holds from → to.
    "/users/ou/apply": Case({"email": "alice@example.com", "org_unit": "/Sales"}, "/users/ou/preview",
                            edit={"org_unit": "/Students"}),
    # A license change on their page (roadmap 4.3): the preview reads the seats again and holds the change; a removal is
    # DESTRUCTIVE, so it takes the address typed.
    "/users/licenses/apply": Case({"email": "alice@example.com", "action": "remove", "product_id": "Google-Apps",
                                     "sku_id": "1010020028"}, "/users/licenses/preview",
                                    typed={"confirm_email": "alice@example.com"}, edit={"sku_id": "1010020025"}),
    "/users/delete/apply": Case({"email": "alice@example.com"}, "/users/delete/confirm",
                                typed={"confirm_email": "alice@example.com"}, edit={"email": "carol@example.com"}),
    "/calendars/event/delete": Case({"cal": "aspen@resource.calendar.google.com", "event_id": "evt-weekly-standup"},
                                    "/calendars/event/preview"),
    "/calendars/delete": Case({"cal": SEC_CAL, "label": "Team Calendar"}, "/calendars/delete/preview",
                              typed={"confirm": "DELETE"}),
    "/lifecycle/offboard/run": Case({"user": "carol@example.com", "manager": "alice@example.com", "subject": "s",
                                     "message": "m", "days": "30", "notify": ""}, "/lifecycle/offboard/preview",
                                    edit={"manager": "bob@example.com"}),
    "/signatures/apply": Case({"template": "{name}", "scope_type": "user", "scope_value": "alice@example.com"},
                              "/signatures/preview", edit={"scope_type": "company", "scope_value": ""}),
    "/onboard/run": Case({"role": "Sales", "name": "Ada Byte", "email": "ada@example.com",
                          "assignee": "it@example.com", "create_account": "1"}, "/onboard/preview", setup=_sales_role,
                         edit={"email": "zed@example.com"}),
    "/onboard/bulk/run": Case({"csv_text": HIRES_CSV}, "/onboard/bulk/preview", preview_data={},
                              preview_files={"csv_file": ("hires.csv", HIRES_CSV.encode(), "text/csv")},
                              setup=_sales_role, edit={"csv_text": HIRES_CSV + "Sales,Zed,zed@example.com,it@example.com\n"}),
    "/builder/run": Case({"cid": "build.suspend_user", "email": "alice@example.com"}, "/builder/preview",
                         edit={"email": "carol@example.com"}),
    # A read's export to a new Google Sheet (plan F4): the read's argv and the Sheet's name, held by the preview, keyed by the
    # table it was made from. Its edit: the Export of another table.
    "/builder/sheet/export": Case({"rid": KEPT_READ}, "/builder/sheet/preview", setup=_a_read_kept, edit={"rid": "another"}),
    # Sharing with a group of 10+ subscribes each member: /calendars/share resolves the group and, past
    # the bulk threshold, renders this confirm step instead of writing.
    "/calendars/share/group": Case({"cal": SEC_CAL, "target": "group:allhands@example.com", "role": "reader",
                                    "label": "Team Calendar"}, "/calendars/share",
                                   edit={"target": "group:staff@example.com"}),
    # The groups board adds with one click (a LOW write, above) but removes only from a confirm step.
    "/groups/members/remove": Case({"group": "sales@example.com", "email": "alice@example.com"},
                                   "/groups/members/remove/preview"),
    # A user's Groups tab too: its × opens the same confirm step.
    "/users/groups/remove": Case({"email": "alice@example.com", "group": "sales@example.com"},
                                 "/users/groups/remove/preview"),
    "/builder/sequence/run": Case({}, "/builder/sequence/preview",
                                  typed={"confirm": "confirm"}, setup=_ten_suspends, edit=_another_step),
}


def _post_routes():
    # The OpenAPI schema is FastAPI's public, flattened view of every route (app.routes nests each
    # included router). A route with include_in_schema=False would hide from it — hence the
    # decorator count in test_every_post_route_is_classified.
    app = create_app(AppState(vault=None, runner=None), allowed_hosts=TEST_HOSTS)
    return sorted(p for p, ops in app.openapi()["paths"].items() if "post" in ops)


POST_ROUTES = _post_routes()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("GAM_MOCK_FIXTURES", str(FIXTURES))
    vault = SecretsVault(InMemoryBackend())
    vault.set_all(DOMAIN, {"client_secrets": "{}", "oauth2": OAUTH2_FAKE, "oauth2service": '{"client_id": "x"}'})
    runner = GAMRunner(vault=vault, gam_binary=FIXTURES / "mock_gam.sh", base_dir=tmp_path)
    conn = GAMConnector(runner=runner, domain=DOMAIN, audit=AuditLog(tmp_path / "audit.jsonl"))
    state = AppState(vault=vault, runner=runner, audit_domain=DOMAIN, connector=conn, token="t",
                     calendar_index=CalendarIndex(tmp_path / "calendar_index.db"))
    state.runbooks = RunbookStore(tmp_path / "onboarding.json")          # never the real ~/Library files
    state.sig_templates = SignatureStore(tmp_path / "signatures.json")
    with TestClient(create_app(state, allowed_hosts=TEST_HOSTS)) as c:
        c.get("/?token=t")
        yield c


def _finish_jobs(client) -> int:
    """Await every job a route started (its writes run in the background), and count them."""
    jobs = [j for j in client.app.state.gamgui.jobs.values() if getattr(j, "task", None) is not None]
    for job in jobs:
        wait_for_job(client, job)
    return len(jobs)


class _ConfirmStep(HTMLParser):
    """What the element posting to ``route`` sends: its hx-vals and, for a form, its own fields."""

    def __init__(self, route: str) -> None:
        super().__init__(convert_charrefs=True)
        self.route, self.found, self.fields, self.includes = route, False, {}, ""
        self.names = set()   # every named control the form posts, typed or not (TOKEN_ONLY holds a step to these)
        self._in_form, self._textarea = False, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("hx-post") == self.route:
            self.found = True
            self.fields.update(json.loads(a.get("hx-vals") or "{}"))
            self.includes = a.get("hx-include") or ""
            self._in_form = tag == "form"
        elif self._in_form and a.get("name"):
            self.names.add(a["name"])
            if tag == "input" and a.get("value") is not None:   # a typed field has no value: Case.typed
                self.fields[a["name"]] = a["value"]
            elif tag == "textarea":
                self._textarea = a["name"]
                self.fields[a["name"]] = ""

    def handle_data(self, data):
        if self._textarea:
            self.fields[self._textarea] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._textarea = None
        elif tag == "form":
            self._in_form = False


def test_every_post_route_is_classified():
    decorators = sum(len(re.findall(r"@\w+\.post\(", p.read_text())) for p in WEB_DIR.rglob("*.py"))
    assert decorators == len(POST_ROUTES), "a POST route is missing from the OpenAPI schema"
    unknown = [p for p in POST_ROUTES if p not in EXEMPT and p not in GATED]
    assert not unknown, f"classify these POST routes (exempt with a reason, or GATED with a form): {unknown}"
    stale = (EXEMPT | set(GATED)) - set(POST_ROUTES)
    assert not stale, f"no longer routes: {sorted(stale)}"
    assert not EXEMPT & set(GATED)


@pytest.mark.parametrize("route", [p for p in POST_ROUTES if p not in EXEMPT])
def test_bare_post_runs_no_write(route, client, gam_calls):
    case = GATED.get(route)
    assert case, f"{route} is unclassified — see test_every_post_route_is_classified"
    if case.setup:
        case.setup(client)
    r = client.post(route, data=case.bare)
    assert r.status_code == 200
    started = _finish_jobs(client)
    assert gam_writes(gam_calls()) == [], f"{route} wrote without confirmation"
    assert started == 0
    assert client.app.state.gamgui.connector.audit.tail() == []


def test_a_read_s_export_runs_only_from_its_preview(client, gam_calls):
    """Invariant 3: a runnable read makes one write, its export to a new Google Sheet (``todrive``) in the connected admin's
    Drive, audited through _run_write. Since plan F4 it runs only from its preview, like any curated write (GATED above):
    the Builder's Run no longer exports (its old one-click fields run the read alone), and the export route serves only a
    read the Builder kept, never a curated write's form (ledger 2026-10-02: no case covered it)."""
    client.post("/builder/run", data={"cid": "build.print_delegates", "email": "alice@example.com",
                                      "td_export": "1", "td_user": "boss@example.com", "td_title": "Delegates"})
    assert gam_writes(gam_calls()) == []                     # the read ran, and only the read
    [entry] = client.app.state.gamgui.connector.audit.tail()
    assert (entry["action"], entry["argv"]) == ("read", ["user", "alice@example.com", "print", "delegates"])
    _a_read_kept(client)
    client.app.state.gamgui.builder_last_result["read"]["command"] = "build.suspend_user"   # a write's form, kept as a read
    r = client.post("/builder/sheet/preview", data={"rid": KEPT_READ})
    assert "go to a Google Sheet" in r.text and 'hx-post="/builder/sheet/export"' not in r.text
    r = client.post("/builder/sheet/export", data={"rid": KEPT_READ, "confirmed": "1"})
    assert "Check what the export will run first" in r.text
    assert gam_writes(gam_calls()) == [] and len(client.app.state.gamgui.connector.audit.tail()) == 1


# What a confirm step adds to say "yes" (guard.enforce checks these; calendar delete types DELETE into
# `confirm`). Everything else the step posts — its preview token too — is not a confirmation.
CONFIRMATION = {guard.CONFIRMED_FIELD, guard.TYPED_FIELD, guard.COUNT_FIELD, guard.EMAIL_FIELD}


@pytest.mark.parametrize("route", sorted(GATED))
def test_the_confirm_step_without_its_confirmation_runs_no_write(route, client, gam_calls):
    # The bare POST above carries no preview token either, so a route that checks the token before
    # the guard refuses it for that reason: deleting offboarding's guard.enforce left the whole suite
    # green, and a Run with a valid token but no confirmed=1 started the job. Here the step is posted
    # exactly as the UI renders it, minus only the confirmation.
    case = GATED[route]
    if case.setup:
        case.setup(client)
    step = _confirm_step(client, case, route)
    unconfirmed = {k: v for k, v in step.fields.items() if k not in CONFIRMATION}
    assert set(step.fields) - set(unconfirmed) or case.typed, f"{route}'s confirm step posts no confirmation"
    r = client.post(route, data={**case.bare, **unconfirmed})
    assert r.status_code == 200 and "confirm" in r.text.lower(), r.text[:300]
    assert _finish_jobs(client) == 0
    assert gam_writes(gam_calls()) == [], f"{route} wrote without its confirmation"
    assert client.app.state.gamgui.connector.audit.tail() == []


@pytest.mark.parametrize("route", sorted(GATED))
def test_the_rendered_confirm_step_runs_the_write(route, client, gam_calls):
    case = GATED[route]
    if case.setup:
        case.setup(client)
    data = case.bare if case.preview_data is None else case.preview_data
    shown = client.post(case.preview, data=data, files=case.preview_files)
    step = _ConfirmStep(route)
    step.feed(shown.text)
    assert step.found, f"{case.preview} rendered no control posting to {route}"
    r = client.post(route, data={**case.bare, **step.fields, **case.typed})
    assert r.status_code == 200 and "needs confirmation" not in r.text and "Type " not in r.text, r.text[:300]
    _finish_jobs(client)
    # (Not assert_ok_partial: the account-deleted panel is amber on purpose.)
    assert gam_writes(gam_calls()), f"the confirmed POST to {route} ran no write"
    audited = client.app.state.gamgui.connector.audit.tail()
    assert audited and all(e["ok"] for e in audited), audited


def _confirm_step(client, case: Case, route: str) -> _ConfirmStep:
    """Preview, and parse the confirm step the preview rendered for ``route``."""
    data = case.bare if case.preview_data is None else case.preview_data
    shown = client.post(case.preview, data=data, files=case.preview_files)
    step = _ConfirmStep(route)
    step.feed(shown.text)
    assert step.found, f"{case.preview} rendered no control posting to {route}"
    return step


def _posts_a_live_page(step: _ConfirmStep) -> bool:
    """The step posts the page's own form (``hx-include="#…-form"``) or runs a held preview."""
    return "-form" in step.includes or "preview" in step.fields


@pytest.mark.parametrize("route", sorted(GATED))
def test_a_confirm_step_that_posts_the_page_runs_only_its_preview(route, client, gam_calls):
    case = GATED[route]
    if case.setup:
        case.setup(client)
    step = _confirm_step(client, case, route)
    if not _posts_a_live_page(step):
        assert case.edit is None, f"{route}'s confirm step carries its own values; its edit tests nothing"
        return
    assert "preview" in step.fields, f"{route}'s confirm step posts the live page but no preview token"
    assert case.edit is not None, f"{route}: name an edit made after the preview (it must write nothing)"
    if case.edit == TOKEN_ONLY:   # nothing the page holds is posted: what runs can only be what the token held
        posted = (set(step.fields) | step.names) - {"preview", guard.CONFIRMED_FIELD, guard.TYPED_FIELD, guard.COUNT_FIELD,
                                                    guard.EMAIL_FIELD}
        assert not posted and not step.includes, (f"{route}'s confirm step posts {sorted(posted)} {step.includes}: "
                                                  "name an edit of them instead")
        return
    edit = {}
    if callable(case.edit):
        case.edit(client)
    else:
        edit = case.edit        # applied last: it wins even over a hidden copy the confirm step carries
    r = client.post(route, data={**case.bare, **step.fields, **edit, **case.typed})
    assert r.status_code == 200 and "changed after the preview" in r.text, r.text[:300]
    assert _finish_jobs(client) == 0
    assert gam_writes(gam_calls()) == [], f"{route} ran a form edited after its preview"
    assert client.app.state.gamgui.connector.audit.tail() == []


@pytest.mark.parametrize("route", sorted(GATED))
def test_a_replayed_confirm_step_does_not_write_twice(route, client, gam_calls):
    case = GATED[route]
    if case.setup:
        case.setup(client)
    step = _confirm_step(client, case, route)
    if "preview" not in step.fields:
        return   # a self-contained step (suspend, a delete): repeating it repeats the same, confirmed change
    body = {**case.bare, **step.fields, **case.typed}
    client.post(route, data=body)
    _finish_jobs(client)
    writes = len(gam_writes(gam_calls()))
    assert writes, f"the confirmed POST to {route} ran no write"
    jobs = len(client.app.state.gamgui.jobs)
    r = client.post(route, data=body)
    assert "expired or was already run" in r.text, r.text[:300]
    assert len(client.app.state.gamgui.jobs) == jobs and len(gam_writes(gam_calls())) == writes


def test_every_write_button_disables_itself_while_in_flight():
    # A double-click on Run must not start two offboardings: each control that posts to a write
    # (or starts a job) carries hx-disabled-elt, so htmx disables it until the response lands.
    writes = set(GATED) | LOW_WRITES | {"/calendars/index/rebuild", "/reports/connected-apps/read"}
    missing, inheriting = [], []
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text()
        for tag in re.finditer(r"<\w+\b[^>]*>", text):
            m = re.search(r'hx-post="([^"]+)"', tag.group(0))
            if m and m.group(1) in writes and "hx-disabled-elt=" not in tag.group(0):
                missing.append(f"{path.name}: {m.group(1)}")
        # hx-disabled-elt is inherited, and "find …" resolves from the element making the request: a
        # form's other htmx control (a Cancel) would find nothing, and htmx throws on the null.
        for form in re.finditer(r'<form\b[^>]*hx-disabled-elt="find [^>]*>(.*?)</form>', text, re.S):
            for tag in re.finditer(r"<\w+\b[^>]*>", form.group(1)):
                if re.search(r"hx-(get|post)=", tag.group(0)) and "hx-disabled-elt=" not in tag.group(0):
                    inheriting.append(f"{path.name}: {tag.group(0)[:60]}")
    assert not missing, missing
    assert not inheriting, inheriting


def test_an_htmx_control_inside_a_targeted_form_names_its_own_target():
    # hx-target is inherited: a control inside a form with one swaps its answer there unless it names its own. The orphan
    # check, loaded inside Close Out's picks form, once put its warning in the confirm box, and inside the delete form would
    # have replaced the form itself (roadmap 4.7).
    inheriting = []
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        for form in re.finditer(r'<form\b[^>]*hx-target="[^"]+"[^>]*>(.*?)</form>', path.read_text(), re.S):
            for tag in re.finditer(r"<\w+\b[^>]*>", form.group(1)):
                if re.search(r"hx-(get|post)=", tag.group(0)) and "hx-target=" not in tag.group(0):
                    inheriting.append(f"{path.name}: {tag.group(0)[:70]}")
    assert not inheriting, inheriting
