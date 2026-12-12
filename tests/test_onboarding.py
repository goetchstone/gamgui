"""Onboarding runbooks: GAM argv, the role/welcome template store, and the /onboard web flow."""

from __future__ import annotations

import json
import os
import re
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gamgui.core.audit import AuditLog
from gamgui.core import onboarding
from gamgui.core.connectors.gam_connector import GAMConnector
from gamgui.core.gam.commands import GAMCommands
from gamgui.core.gam.runner import GAMRunner
from gamgui.core.onboarding import RunbookStore
from gamgui.core.secrets.vault import InMemoryBackend, SecretsVault
from gamgui.core.signatures import SignatureStore
from gamgui.web.server import AppState, create_app

from .helpers import OAUTH2_FAKE, TEST_HOSTS, gam_writes, wait_for_job

FIXTURES = Path(__file__).parent / "fixtures"
DOMAIN = "example.com"


def _connector(tmp_path, gam_binary):
    vault = SecretsVault(InMemoryBackend())
    vault.set_all(DOMAIN, {"client_secrets": "{}", "oauth2": OAUTH2_FAKE, "oauth2service": '{"client_id": "x"}'})
    runner = GAMRunner(vault=vault, gam_binary=gam_binary, base_dir=tmp_path)
    return GAMConnector(runner=runner, domain=DOMAIN, audit=AuditLog(tmp_path / "audit.jsonl"))


def _client(tmp_path, gam_binary):
    conn = _connector(tmp_path, gam_binary)
    state = AppState(vault=conn.runner.vault, runner=conn.runner, audit_domain=DOMAIN, connector=conn, token="t")
    state.runbooks = RunbookStore(tmp_path / "onboarding.json")   # isolated store, not the real ~/Library file
    state.sig_templates = SignatureStore(tmp_path / "signatures.json")   # isolated; seeds "Classic"/"Modern accent"/"Minimal"
    return TestClient(create_app(state, allowed_hosts=TEST_HOSTS))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("GAM_MOCK_FIXTURES", str(FIXTURES))
    with _client(tmp_path, FIXTURES / "mock_gam.sh") as c:
        c.get("/?token=t")
        yield c


@pytest.fixture
def echoing_gam(tmp_path):
    """A gam that fails every call as GAM does on a usage error (usageErrorExit): its command line, the password
    in it, then an error that repeats the password's value (as one naming the bad argument would), then the help
    lines. The echo is never GAMError.message (failure log 2026-10-31); the error line is, so the audit's
    extra.error and the UI carry the password unless it is masked by value."""
    path = tmp_path / "echoing_gam.sh"
    path.write_text(
        "#!/bin/sh\n"
        "bad=''; prev=''\n"
        "for a in \"$@\"; do [ \"$prev\" = password ] && bad=\"$a\"; prev=\"$a\"; done\n"
        "printf 'Command: gam %s\\n\\nERROR: Invalid argument: %s\\n' \"$*\" \"$bad\" 1>&2\n"
        "printf 'Help: Syntax in file /x/GamCommands.txt\\nHelp: Documentation is at https://github.com/GAM-team/GAM/wiki\\n' 1>&2\n"
        "exit 2\n")
    path.chmod(0o755)
    return path


# --- GAM argv (injection-safe single elements) ---

def test_runbook_command_argv():
    assert GAMCommands.create_tasklist("a@x.com", "Onboard Jo") == \
        ["user", "a@x.com", "create", "tasklist", "title", "Onboard Jo", "returnidonly"]
    assert GAMCommands.create_task("a@x.com", "TL1", "Set up the CRM login", "note") == \
        ["user", "a@x.com", "create", "task", "TL1", "title", "Set up the CRM login", "notes", "note"]
    assert GAMCommands.send_email("new@x.com", "Hi", "Welcome") == \
        ["sendemail", "to", "new@x.com", "subject", "Hi", "message", "Welcome", "html"]
    # a poisoned step lands as ONE argv element
    argv = GAMCommands.create_task("a@x.com", "TL1", "evil; rm -rf /")
    assert argv[-1] == "evil; rm -rf /"


# --- the template store ---

def test_store_round_trip(tmp_path):
    s = RunbookStore(tmp_path / "ob.json")
    s.set_role("Cashier", ["Set up POS", "Issue badge", ""])   # blanks dropped
    assert s.steps_for("Cashier") == ["Set up POS", "Issue badge"]
    s.set_welcome("Welcome {name}", "Hi {name}, you are a {role}.")
    # reload from disk → persisted
    s2 = RunbookStore(tmp_path / "ob.json")
    assert "Cashier" in s2.role_names() and s2.welcome()["subject"] == "Welcome {name}"
    s2.delete_role("Cashier")
    assert "Cashier" not in RunbookStore(tmp_path / "ob.json").role_names()


def test_store_rejects_blank_role(tmp_path):
    with pytest.raises(ValueError):
        RunbookStore(tmp_path / "ob.json").set_role("  ", ["x"])


def test_render_substitutes_known_vars_only():
    out = onboarding.render("Hi {name}, {role} at {email}. {unknown}",
                            {"name": "Jo", "role": "Sales", "email": "jo@x.com"})
    assert out == "Hi Jo, Sales at jo@x.com. {unknown}"   # unknown left untouched, no crash


# --- web flow ---

def test_onboard_page_lists_seed_role(client):
    r = client.get("/onboard")
    assert r.status_code == 200 and "Onboard a new hire" in r.text and "Salesperson" in r.text


def test_add_and_delete_role(client):
    r = client.post("/onboard/role", data={"name": "Cashier", "steps": "Set up POS\nIssue badge"})
    assert "Cashier" in r.text and "Set up POS" in r.text
    r2 = client.post("/onboard/role/delete", data={"name": "Cashier"})
    assert "Cashier" not in r2.text


def test_welcome_template_saves(client):
    r = client.post("/onboard/welcome", data={"subject": "Hi {name}", "body": "Welcome {name}"})
    assert "Saved" in r.text and "Hi {name}" in r.text


def test_preview_renders_steps_and_email(client):
    r = client.post("/onboard/preview", data={"role": "Salesperson", "name": "Jordan",
                                              "email": "jordan@example.com", "manager": "alice@example.com",
                                              "send_welcome": "1"})
    assert r.status_code == 200 and "Set up the CRM login" in r.text
    assert "Jordan" in r.text   # welcome email rendered with the name


def test_run_creates_google_tasks_list(client):
    r = _preview_and_run(client, **{"role": "Salesperson", "name": "Jordan",
                                    "email": "jordan@example.com", "assignee": "it@example.com"})
    assert r.status_code == 200
    assert "Created" in r.text and "it@example.com" in r.text   # tasklist made on the assignee


def test_run_needs_an_assignee_or_email(client):
    r = client.post("/onboard/run", data={"role": "Salesperson", "name": "Jordan"})
    assert "assignee" in r.text.lower()


# --- account creation: temp password, argv builder, per-role config ---

def test_temp_password_shape_and_alphabet():
    pw = onboarding.generate_temp_password()
    groups = pw.split("-")
    assert len(groups) == 3 and all(len(g) == 4 for g in groups)     # default is three groups of four
    assert set(pw) <= set(onboarding._PW_ALPHABET) | {"-"}
    assert not (set("0O1lI") & set(onboarding._PW_ALPHABET))         # no glyphs misread off a printed sheet
    assert len(onboarding.generate_temp_password(groups=4, size=5).replace("-", "")) == 20   # configurable
    assert len({onboarding.generate_temp_password() for _ in range(200)}) == 200             # effectively unique


def test_create_user_argv():
    assert GAMCommands.create_user("new@x.com", "Ada", "Byte", "s3cr-et", change_password=True, org_unit="/Sales") == \
        ["create", "user", "new@x.com", "firstname", "Ada", "lastname", "Byte",
         "password", "s3cr-et", "changepassword", "on", "org", "/Sales"]
    # no OU -> no org tokens; changepassword off is honoured
    assert GAMCommands.create_user("n@x.com", "A", "B", "p", change_password=False) == \
        ["create", "user", "n@x.com", "firstname", "A", "lastname", "B", "password", "p", "changepassword", "off"]
    # a poisoned name lands as ONE argv element (injection-safe)
    assert GAMCommands.create_user("n@x.com", "A; rm -rf /", "B", "p")[4] == "A; rm -rf /"
    # notify clause is appended after the attributes; notifypassword carries the same temp password
    assert GAMCommands.create_user("n@x.com", "A", "B", "pw", org_unit="/S", notify="p@x.com")[-4:] == \
        ["notify", "p@x.com", "notifypassword", "pw"]
    # a poisoned notify cell stays ONE argv element (GAM rejects it; never a second flag)
    assert GAMCommands.create_user("n@x.com", "A", "B", "pw", notify="e@x.com notifypassword hijack")[-3] == \
        "e@x.com notifypassword hijack"


def test_role_config_persists_and_migrates(tmp_path):
    p = tmp_path / "ob.json"
    RunbookStore(p).set_role("Sales", ["Do a thing"], signature="Classic", org_unit="/Sales")
    r = RunbookStore(p).role("Sales")   # reload from disk
    assert r.steps == ["Do a thing"] and r.signature == "Classic" and r.org_unit == "/Sales"
    # an older file stored a role as a bare list of steps -> migrated to the dict form on load
    import json
    p.write_text(json.dumps({"roles": {"Legacy": ["Step A", "Step B"]}}))
    lr = RunbookStore(p).role("Legacy")
    assert lr.steps == ["Step A", "Step B"] and lr.signature == "" and lr.org_unit == ""


# --- connector: the temp password is never audited or surfaced ---

@pytest.mark.asyncio
async def test_create_user_redacts_password(connector, tmp_path):
    secret = "Xk7m-Qp9r-2Tzv"
    res = await connector.create_user("brand-new@example.com", "Ada", "Byte", secret, org_unit="/Sales")
    assert res.ok
    audit = (tmp_path / "audit.jsonl").read_text()
    assert secret not in audit and "create_user" in audit        # never written to the audit log
    assert secret not in " ".join(res.preview.argv or [])         # nor surfaced in the change preview
    assert "********" in (res.preview.argv or [])                 # the masked copy is what's shown/audited


@pytest.mark.asyncio
async def test_create_user_fails_on_duplicate(connector):
    res = await connector.create_user("exists@example.com", "Al", "Ready", "pw")
    assert not res.ok   # the mock mirrors GAM's 409 on an account that already exists


@pytest.mark.asyncio
@pytest.mark.parametrize("surname", ["Password", "NotifyPassword"])
async def test_create_user_failure_redacts_password_by_value(tmp_path, echoing_gam, surname):
    # A surname that IS a sensitive key shifts the positional mask onto the `password` keyword, so the
    # echoed temp password survived it into extra.error and the result detail. Redaction by value holds.
    secret = "Xk7m-Qp9r-2Tzv"
    conn = _connector(tmp_path, echoing_gam)
    res = await conn.create_user("new@example.com", "Ada", surname, secret, notify="it@example.com")
    assert not res.ok
    audit = (tmp_path / "audit.jsonl").read_text()
    assert "create_user" in audit and secret not in audit
    assert secret not in (res.detail or "") and "***redacted***" in res.detail   # repeated, then masked
    assert "Command:" not in res.detail and "Help:" not in res.detail             # GAM's framing isn't the error
    assert secret not in " ".join(res.preview.argv or [])


# --- web flow: create the account, print the sheet, keep the password out of the log ---

def test_preview_shows_create_account_block(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS",
                                        "signature": "Classic", "org_unit": "/Sales"})
    r = client.post("/onboard/preview", data={"role": "Sales", "name": "Ada Byte",
                                              "email": "ada@example.com", "create_account": "1"})
    assert r.status_code == 200
    assert "Creates the account" in r.text and "ada@example.com" in r.text
    assert "/Sales" in r.text and "Classic" in r.text        # role's OU + signature surfaced
    assert "Ada" in r.text and "Byte" in r.text              # first/last derived from the display name


def test_run_refuses_account_without_confirmation(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "org_unit": "/Sales"})
    r = client.post("/onboard/run", data={"role": "Sales", "name": "Ada Byte",
                                          "email": "ada@example.com", "create_account": "1"})   # no confirmed=1
    assert "confirm" in r.text.lower()   # gated behind the preview's confirmation


def _preview_token(client, **form):
    """Preview a hire; return the page and the single-use token its Run form carries ("" if none)."""
    r = client.post("/onboard/preview", data=form)
    m = re.search(r'name="preview" value="([A-Za-z0-9_\-]+)"', r.text)
    return r.text, (m.group(1) if m else "")


def _run(client, token, **form):
    """Post Run as the preview's form does: the live form (hx-include) + its hidden inputs."""
    return client.post("/onboard/run", data={**form, "confirmed": "1", "preview": token})


def _preview_and_run(client, **form):
    """What the operator does: Preview, then click the preview's Run."""
    _, token = _preview_token(client, **form)
    return _run(client, token, **form)


JORDAN = {"role": "Sales", "name": "Jordan Lee", "email": "jordan@example.com", "assignee": "it@example.com"}


@pytest.mark.parametrize("edit", [{"create_account": "1", "first": "Jordan", "last": "Lee"},   # never previewed
                                  {"email": "zed@example.com"}, {"assignee": "boss@example.com"},
                                  {"send_welcome": "1"}])
def test_run_executes_only_the_previewed_hire(client, gam_calls, edit):
    # Run posts the live form. A tasks-only preview, then "Create the Google account" ticked, and the
    # stale "Create the task list" button created a real account nobody had previewed.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "org_unit": "/Sales"})
    shown, token = _preview_token(client, **JORDAN)
    assert "Create the task list" in shown and "Creates the account" not in shown
    r = _run(client, token, **{**JORDAN, **edit})
    assert "The form changed after the preview" in r.text
    assert gam_writes(gam_calls()) == [] and client.app.state.gamgui.connector.audit.tail() == []


def test_run_uses_the_role_as_previewed(client, gam_calls):
    # The role's steps (and OU, groups, calendars, signature) are the preview's, even if the role
    # template is saved again before Run.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    _, token = _preview_token(client, **JORDAN)
    client.post("/onboard/role", data={"name": "Sales", "steps": "A\nB\nC", "groups": "sales@example.com"})
    r = _run(client, token, **JORDAN)
    assert "<strong>1</strong> of 1 task" in r.text
    tasks = [c[c.index("title") + 1] for c in gam_writes(gam_calls()) if c[2:4] == ["create", "task"]]
    assert tasks == ["Set up POS"] and not [c for c in gam_writes(gam_calls()) if c[:2] == ["update", "group"]]


# --- named welcome emails: a role picks one, Default for the rest ---------------------------------------

def _sent_subjects(calls):
    return [c[c.index("subject") + 1] for c in gam_writes(calls) if c[:1] == ["sendemail"]]


def test_an_older_store_s_single_welcome_becomes_default_unchanged(tmp_path):
    path = tmp_path / "ob.json"
    path.write_text(json.dumps({"roles": {"Sales": {"steps": ["POS"]}},
                                "welcome": {"subject": "Hi {name}", "body": "Old body"}}))
    store = onboarding.RunbookStore(path)
    assert store.welcome_names() == ["Default"]
    assert store.welcome() == {"subject": "Hi {name}", "body": "Old body"}
    assert store.role("Sales").welcome_name == "Default"


def test_a_role_sends_the_welcome_email_it_picks_and_run_sends_the_previewed_one(client, gam_calls):
    client.post("/onboard/welcome", data={"name": "Contractor", "subject": "Hello contractor {name}", "body": "B"})
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "welcome": "Contractor"})
    page, token = _preview_token(client, **JORDAN, send_welcome="1")
    assert "Welcome email “Contractor”" in unescape(page) and "Hello contractor Jordan Lee" in page
    client.post("/onboard/welcome", data={"name": "Contractor", "subject": "Edited after preview", "body": "B"})
    _run(client, token, **JORDAN, send_welcome="1")
    assert _sent_subjects(gam_calls()) == ["Hello contractor Jordan Lee"]    # held, not re-read


def test_a_role_without_a_choice_sends_default(client, gam_calls):
    client.post("/onboard/welcome", data={"subject": "Default {name}", "body": "B"})   # name defaults to Default
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    _preview_and_run(client, **JORDAN, send_welcome="1")
    assert _sent_subjects(gam_calls()) == ["Default Jordan Lee"]


def test_bulk_rows_send_their_role_s_welcome_email_as_previewed(client, gam_calls):
    client.post("/onboard/welcome", data={"name": "Intern", "subject": "Intern {name}", "body": "B"})
    client.post("/onboard/role", data={"name": "Sales", "steps": "POS"})
    client.post("/onboard/role", data={"name": "Interns", "steps": "Badge", "welcome": "Intern"})
    csv = ("role,name,email,send_welcome\nSales,Ada Byte,ada@example.com,yes\n"
           "Interns,Bo Bit,bo@example.com,yes\n")
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("h.csv", csv, "text/csv")})
    assert "Interns</span> → Intern" in r.text and "Sales</span> → Default" in r.text
    token = re.search(r'name="preview" value="([A-Za-z0-9_\-]+)"', r.text).group(1)
    client.post("/onboard/welcome", data={"name": "Intern", "subject": "Changed after preview", "body": "B"})
    done = client.post("/onboard/bulk/run", data={"csv_text": csv, "confirmed": "1", "preview": token})
    wait_for_job(client, client.app.state.gamgui.jobs[re.search(r"job=([A-Za-z0-9_\-]+)", done.text).group(1)])
    assert sorted(_sent_subjects(gam_calls())) == ["Intern Bo Bit", "Welcome to the team, Ada Byte!"]   # Default


def test_a_welcome_email_in_use_or_default_cannot_be_deleted(client):
    client.post("/onboard/welcome", data={"name": "Intern", "subject": "S", "body": "B"})
    client.post("/onboard/role", data={"name": "Interns", "steps": "Badge", "welcome": "Intern"})
    r = client.post("/onboard/welcome/delete", data={"name": "Intern"})
    assert "is the welcome email of Interns" in unescape(r.text) and 'role="alert"' in r.text
    assert "can be edited but not deleted" in client.post("/onboard/welcome/delete", data={"name": "Default"}).text
    client.post("/onboard/role", data={"name": "Interns", "steps": "Badge", "welcome": ""})
    r = client.post("/onboard/welcome/delete", data={"name": "Intern"})
    assert 'data-name="Intern"' not in r.text and 'hx-swap-oob="true"' in r.text   # gone, and the picker follows


def test_saving_a_welcome_email_keeps_it_in_the_editor_and_adds_it_to_the_role_picker(client):
    r = client.post("/onboard/welcome", data={"name": "Contractor", "subject": "Hi contractor", "body": "B"})
    assert 'name="name" value="Contractor"' in r.text and 'value="Hi contractor"' in r.text
    picker = r.text.split('id="ob-role-welcome"')[1].split("</select>")[0]
    assert 'hx-swap-oob="true"' in picker and '<option value="Contractor">Contractor</option>' in picker
    assert '<option value="">Default</option>' in picker                      # blank is Default


def test_a_welcome_name_that_differs_only_by_case_saves_over_the_existing_one(tmp_path):
    store = onboarding.RunbookStore(tmp_path / "ob.json")
    store.set_welcome("S1", "B", name="Contractor")
    assert store.set_welcome("S2", "B", name="contractor") == "Contractor"
    assert store.welcome_names() == ["Default", "Contractor"] and store.welcome("Contractor")["subject"] == "S2"


async def test_a_held_hire_without_its_welcome_email_records_a_failed_send_not_a_crash(tmp_path, connector):
    store = onboarding.RunbookStore(tmp_path / "ob.json")
    cfg = onboarding.RoleTemplate("Sales", ["POS"], welcome="Gone")
    hire = {**_hire(email="ada@example.com", send_welcome=True)}       # no held "welcome"
    res = await onboarding.provision_hire(connector, None, store, cfg, hire)
    assert res["email_sent"] is False and "welcome email: failed to send" in res["errors"]


def test_a_role_cannot_pick_a_welcome_email_that_does_not_exist(client):
    r = client.post("/onboard/role", data={"name": "Sales", "steps": "POS", "welcome": "Nope"})
    assert "There is no welcome email named" in unescape(r.text)


def test_a_role_whose_welcome_email_vanished_blocks_the_send_not_the_hire(tmp_path, client, gam_calls):
    # Only a hand-edited file gets here (delete refuses one in use): refuse to send the wrong email.
    client.post("/onboard/welcome", data={"name": "Intern", "subject": "S", "body": "B"})
    client.post("/onboard/role", data={"name": "Sales", "steps": "POS", "welcome": "Intern"})
    store = client.app.state.gamgui.runbooks
    store._data["welcomes"].pop("Intern")
    page, token = _preview_token(client, **JORDAN, send_welcome="1")
    assert "which no longer exists" in unescape(page) and token == ""
    assert _preview_token(client, **JORDAN)[1]                             # without the email it previews


def test_run_is_single_use(client, gam_calls):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    _, token = _preview_token(client, **JORDAN)
    assert "Created" in _run(client, token, **JORDAN).text
    writes = len(gam_writes(gam_calls()))
    r = _run(client, token, **JORDAN)                                  # a replayed click
    assert "expired or was already run" in r.text and len(gam_writes(gam_calls())) == writes


def test_run_creates_account_and_returns_sheet(client, tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "generate_temp_password", lambda: "SENTINELpw-1234-5678")
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS",
                                        "signature": "Classic", "org_unit": "/Sales"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Ada Byte",
                                    "email": "ada@example.com", "assignee": "it@example.com",
                                    "create_account": "1"})
    assert r.status_code == 200
    assert "Account created" in r.text and "SENTINELpw-1234-5678" in r.text   # the printable sheet shows the temp pw
    assert "Classic applied" in r.text                                        # the role's signature was applied
    audit = (tmp_path / "audit.jsonl").read_text()
    assert "SENTINELpw-1234-5678" not in audit and "create_user" in audit     # ...but it never reaches the audit log
    # U11: a Copy button beside Print (WKWebView may not print), copying a plain-text version of the sheet
    assert 'data-action="copy"' in r.text and 'data-action="print-sheet" data-sheet="ob-creds-sheet"' in r.text
    assert "Temp password: SENTINELpw-1234-5678" in r.text


def test_credentials_sheets_share_one_print_helper_and_escape_the_copy_text(client):
    # F#23: both one-time sheets use the shared macro + app.js's print-sheet, not their own copy of a print function.
    tpl = Path(__file__).parent.parent / "gamgui" / "web" / "templates"
    for name in ("_onboard_run.html", "_onboard_bulk_status.html"):
        src = (tpl / name).read_text()
        assert "sheet_buttons(" in src and "function " not in src and "<script" not in src, name
    from gamgui.core import clock as _clock
    from gamgui.web.routes.onboarding import OnboardJob
    client.app.state.gamgui.jobs["j"] = OnboardJob(
        id="j", total=1, done=1, applied=1, account_created=1, finished=True, finished_at=_clock.now(),
        credentials=[{"name": "Ada </textarea><b>x", "email": "ada@example.com",
                      "password": "COPYpw-1", "org_unit": "/Sales"}])
    r = client.get("/onboard/bulk/status?job=j")
    assert 'data-sheet="ob-bulk-creds-sheet"' in r.text and "Temp password: COPYpw-1" in r.text
    assert "</textarea><b>" not in r.text and "&lt;/textarea&gt;&lt;b&gt;x" in r.text   # a name can't break out


def test_run_account_duplicate_fails_gracefully(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "org_unit": "/Sales"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Al Ready",
                                    "email": "exists@example.com", "assignee": "it@example.com",
                                    "create_account": "1"})
    assert "create the account" in r.text and "Create Failed: Duplicate" in r.text   # GAM's words, not swallowed
    # ...but below the words, never the headline (roadmap 0.4).
    assert "Create Failed: Duplicate" not in r.text.split("<details", 1)[0]


def test_run_account_failure_error_partial_never_shows_password(tmp_path, echoing_gam, monkeypatch):
    monkeypatch.setattr(onboarding, "generate_temp_password", lambda: "SENTINELpw-1234-5678")
    with _client(tmp_path, echoing_gam) as c:
        c.get("/?token=t")
        c.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "org_unit": "/Sales"})
        r = _preview_and_run(c, **{"role": "Sales", "name": "Ada Password",
                                   "email": "ada@example.com", "assignee": "it@example.com",
                                   "create_account": "1"})
    assert "Couldn&#39;t create the account" in r.text or "Couldn't create the account" in r.text
    assert "SENTINELpw-1234-5678" not in r.text and "***redacted***" in r.text
    assert "SENTINELpw-1234-5678" not in (tmp_path / "audit.jsonl").read_text()


# --- per-role group membership + shared calendars ---

def test_role_groups_calendars_persist_and_migrate(tmp_path):
    p = tmp_path / "ob.json"
    RunbookStore(p).set_role("Sales", ["Step"], groups=["sales@example.com", ""], calendars=["cal@x", "  "])
    r = RunbookStore(p).role("Sales")   # reload from disk
    assert r.groups == ["sales@example.com"] and r.calendars == ["cal@x"]   # blanks dropped, persisted
    # a dict written before groups/calendars existed migrates to empty lists (keeps other fields)
    import json
    p.write_text(json.dumps({"roles": {"Old": {"steps": ["s"], "signature": "", "org_unit": "/O"}}}))
    old = RunbookStore(p).role("Old")
    assert old.groups == [] and old.calendars == [] and old.org_unit == "/O"


def test_preview_shows_groups_and_calendars(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS",
                                        "groups": "sales@example.com\nstaff@example.com",
                                        "calendars": "team@group.calendar.google.com"})
    r = client.post("/onboard/preview", data={"role": "Sales", "name": "Ada", "email": "ada@example.com"})
    assert r.status_code == 200
    assert "2 groups" in r.text and "sales@example.com" in r.text and "staff@example.com" in r.text
    assert "1 shared calendar" in r.text and "team@group.calendar.google.com" in r.text


def test_run_adds_groups_and_subscribes_calendars(client):
    # No account creation — groups/calendars apply to an existing hire's email.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS",
                                        "groups": "sales@example.com\nstaff@example.com",
                                        "calendars": "team@group.calendar.google.com"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Carol",
                                    "email": "carol@example.com", "assignee": "it@example.com"})
    assert r.status_code == 200
    assert "2 of 2 groups" in r.text and "1 of 1 shared calendar" in r.text
    assert "Created" in r.text   # the tasklist still ran


def test_run_reports_failed_group_and_calendar_non_fatal(client):
    # A *missing* group 404s in the mock; a SUBFAIL calendar is refused — both reported, neither fatal.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS",
                                        "groups": "sales@example.com\nmissing-group@example.com",
                                        "calendars": "SUBFAIL-cal@x"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Ada",
                                    "email": "ada@example.com", "assignee": "it@example.com"})
    assert r.status_code == 200
    assert "1 of 2 groups" in r.text and "missing-group@example.com" in r.text   # bad group reported
    assert "0 of 1 shared calendar" in r.text and "SUBFAIL-cal@x" in r.text      # bad calendar reported
    assert "Created" in r.text   # memberships are best-effort; the runbook still ran


# --- bulk CSV import ---

def _hire(**over):
    base = {"role": "Sales", "name": "Ada Byte", "email": "ada@example.com", "first": "", "last": "",
            "manager": "", "assignee": "it@example.com", "create_account": False, "send_welcome": False,
            "notify": ""}
    base.update(over)
    return base


def test_parse_hire_csv():
    rows, errors = onboarding.parse_hire_csv(onboarding.HIRE_CSV_TEMPLATE)
    assert len(rows) == 2 and not errors
    assert rows[0]["create_account"] is True and rows[0]["notify"] == "jordan.personal@example.net"
    assert rows[1]["notify"] == "" and rows[1]["send_welcome"] is False
    # header case-insensitive, blank lines skipped, per-row validation
    rows2, errors2 = onboarding.parse_hire_csv("ROLE,Email\nSales,a@x.com\n\n,b@x.com\nSales,\n")
    assert [r["email"] for r in rows2] == ["a@x.com"]     # role-less and blank rows dropped
    assert any("Row 4" in e for e in errors2)              # ",b@x.com" -> missing role
    assert any("Row 5" in e for e in errors2)              # "Sales," -> no email or assignee
    # a CSV with no role column is a hard error
    assert onboarding.parse_hire_csv("name,email\nx,y@x.com\n")[1] == \
        ["The CSV needs a 'role' column — that's what picks the template."]


@pytest.mark.asyncio
async def test_provision_hire_notify_vs_sheet(connector, tmp_path, gam_state):
    store = RunbookStore(tmp_path / "ob.json")
    store.set_role("Sales", ["Set up POS"], signature="Classic", org_unit="/Sales",
                   groups=["sales@example.com"], calendars=["team@x"])
    sig_store = SignatureStore(tmp_path / "sig.json")
    cfg = store.role("Sales")
    # notify address -> GAM emails it, nothing on the printable sheet
    r1 = await onboarding.provision_hire(connector, sig_store, store, cfg,
                                         _hire(name="Ada Byte", email="ada@example.com", create_account=True,
                                               notify="ada.personal@example.net"))
    assert r1["ok"] and r1["account_created"] and r1["notified"] and r1["credential"] is None
    assert r1["signature"] == "Classic" and r1["groups"]["added"] == 1
    # blank notify -> a credential for the printable sheet, not notified
    r2 = await onboarding.provision_hire(connector, sig_store, store, cfg,
                                         _hire(name="Sam Rivers", email="sam@example.com", create_account=True))
    assert r2["credential"] and r2["credential"]["password"] and not r2["notified"]
    # the temp passwords never reach the audit log
    audit = (tmp_path / "audit.jsonl").read_text()
    assert r2["credential"]["password"] not in audit and "create_user" in audit


@pytest.mark.asyncio
async def test_provision_hire_account_failure_is_fatal_for_that_row(connector, tmp_path):
    store = RunbookStore(tmp_path / "ob.json"); store.set_role("Sales", ["Set up POS"])
    cfg = store.role("Sales")
    r = await onboarding.provision_hire(connector, SignatureStore(tmp_path / "sig.json"), store, cfg,
                                        _hire(name="Al Ready", email="exists@example.com", first="Al", last="Ready",
                                              create_account=True))
    assert not r["ok"] and any("create" in e for e in r["errors"])


@pytest.mark.asyncio
async def test_run_bulk_onboard_executor(connector, tmp_path):
    # Drive the executor directly (never under TestClient — the bg task + mock-gam can deadlock).
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    store = RunbookStore(tmp_path / "ob.json")
    store.set_role("Sales", ["Set up POS"], groups=["sales@example.com"])
    sig_store = SignatureStore(tmp_path / "sig.json")
    rows = [_hire(name="Ada", email="ada@example.com"),                                  # existing acct: ok
            _hire(name="Bad", email="exists@example.com", first="Bad", last="Row", create_account=True),  # 409
            _hire(role="Nope", name="X", email="x@example.com")]                          # unknown role
    cfgs = {"Sales": store.role("Sales"), "Nope": None}
    job = OnboardJob(id="t", total=3)
    await _run_bulk_onboard(job, connector, sig_store, store, [(r, cfgs[r["role"]]) for r in rows], {})
    assert job.finished and job.done == 3
    assert job.applied == 1 and job.failed_total == 2 and len(job.failed) == 2


@pytest.mark.asyncio
async def test_bulk_job_feed_is_bounded_at_scale(connector, tmp_path):
    # #9 — the live feed keeps a fixed rolling window no matter how many hires the CSV holds.
    from gamgui.web.jobs import RECENT_WINDOW as _RECENT_WINDOW
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    store = RunbookStore(tmp_path / "ob.json"); store.set_role("Sales", ["Set up POS"])
    rows = [_hire(name=f"H{i}", email=f"h{i}@example.com") for i in range(50)]
    job = OnboardJob(id="t", total=50)
    await _run_bulk_onboard(job, connector, SignatureStore(tmp_path / "sig.json"), store,
                            [(r, store.role("Sales")) for r in rows], {})
    assert job.done == 50 and len(job.recent) == _RECENT_WINDOW


def test_bulk_template_download(client):
    r = client.get("/onboard/bulk/template.csv")
    assert r.status_code == 200 and "role,name,email" in r.text
    assert "attachment" in r.headers.get("content-disposition", "")


def test_bulk_preview_summarizes_and_flags_bad_rows(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    csv = ("role,name,email,create_account,notify\n"
           "Sales,Ada,ada@example.com,yes,ada.p@example.net\n"
           "Bogus,X,x@example.com,no,\n")
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("hires.csv", csv, "text/csv")})
    assert r.status_code == 200
    assert "1 hire" in r.text and "1</strong> account" in r.text and "emailed by GAM" in r.text
    assert "unknown role" in r.text.lower()   # the Bogus row is skipped and flagged


def test_resolve_hires_pairs_rows_with_roles_and_the_tally_is_separate(tmp_path):
    # F#22: Run needs only the pairs; the preview's summary is its own step, not computed and dropped.
    store = RunbookStore(tmp_path / "ob.json")
    store.set_role("Sales", ["Set up POS"])
    store.set_role("Empty", [])
    rows = [_hire(email="a@example.com", create_account=True, notify="a.p@example.org"),
            _hire(email="b@example.com", create_account=True),
            _hire(email="c@example.com"),
            _hire(role="Empty", email="d@example.com"),
            _hire(role="Nope", email="e@example.com")]
    pairs, errors = onboarding.resolve_hires(rows, store)
    assert [h["email"] for h, _ in pairs] == ["a@example.com", "b@example.com", "c@example.com"]
    assert all(cfg.name == "Sales" for _, cfg in pairs)
    assert errors == ["d@example.com: unknown role 'Empty' (or it has no steps).",
                      "e@example.com: unknown role 'Nope' (or it has no steps)."]
    assert onboarding.tally_hires(pairs) == {"total": 3, "creates": 2, "notifies": 1, "sheets": 1,
                                             "per_role": [("Sales", 3)], "welcomes": []}


def test_bulk_run_needs_confirmation(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    r = client.post("/onboard/bulk/run", data={"csv_text": "role,name,email\nSales,Ada,ada@example.com\n"})
    assert "confirm" in r.text.lower()


def _bulk_preview_token(client, csv):
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("hires.csv", csv.encode(), "text/csv")})
    m = re.search(r'name="preview" value="([A-Za-z0-9_\-]+)"', r.text)
    assert m, r.text[:300]
    return m.group(1)


def test_bulk_run_starts_a_job(client):
    # Only assert the polling panel started; the executor is covered by the direct tests above.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    csv = "role,name,email,assignee\nSales,Ada,ada@example.com,it@example.com\n"
    r = client.post("/onboard/bulk/run", data={"csv_text": csv, "confirmed": "1",
                                               "preview": _bulk_preview_token(client, csv)})
    assert r.status_code == 200
    assert re.search(r"/onboard/bulk/status\?job=[A-Za-z0-9_\-]+", r.text), r.text[:200]


def test_bulk_run_accepts_a_crlf_csv_after_the_textarea_round_trip(client):
    # Excel and Sheets save CRLF; the preview page posts the CSV back from a <textarea>, whose value
    # a browser rewrites to LF (and drops a leading newline) — so such a file never matched its own
    # preview and every Run was refused. Replay what the browser sends.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    crlf = "role,name,email,assignee\r\nSales,Ada,ada@example.com,it@example.com\r\n"
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("hires.csv", crlf.encode(), "text/csv")})
    token = re.search(r'name="preview" value="([A-Za-z0-9_\-]+)"', r.text).group(1)
    posted = crlf.replace("\r\n", "\n")                     # what the textarea's value holds
    run = client.post("/onboard/bulk/run", data={"csv_text": posted, "confirmed": "1", "preview": token})
    assert re.search(r"/onboard/bulk/status\?job=", run.text), run.text[:300]


def test_bulk_run_executes_the_previewed_rows_and_roles(client, gam_calls):
    # Run re-parsed whatever CSV came back and re-read the role templates: a replayed POST re-sent
    # welcome emails, and a role edited after the preview changed what ran. Now it runs what the
    # preview held, once.
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    csv = "role,name,email,assignee\nSales,Ada,ada@example.com,it@example.com\n"
    token = _bulk_preview_token(client, csv)
    edited = csv + "Sales,Zed,zed@example.com,it@example.com\n"
    r = client.post("/onboard/bulk/run", data={"csv_text": edited, "confirmed": "1", "preview": token})
    assert "The CSV changed after the preview" in r.text and gam_writes(gam_calls()) == []
    token = _bulk_preview_token(client, csv)
    client.post("/onboard/role", data={"name": "Sales", "steps": "A different step"})   # edited after preview
    r = client.post("/onboard/bulk/run", data={"csv_text": csv, "confirmed": "1", "preview": token})
    job = client.app.state.gamgui.jobs[re.search(r"job=([A-Za-z0-9_\-]+)", r.text).group(1)]
    wait_for_job(client, job)
    assert any(w[-1] == "Set up POS" for w in gam_writes(gam_calls()))
    assert not any("A different step" in w for w in gam_writes(gam_calls()))
    again = client.post("/onboard/bulk/run", data={"csv_text": csv, "confirmed": "1", "preview": token})
    assert "expired or was already run" in again.text


def test_bulk_status_credentials_ttl_no_store_and_done(client):
    # The status GET is bookmarkable/re-fetchable, so the sheet must be no-store, kept only within the
    # TTL (a refresh mustn't lose every password), and dropped by an explicit Done or once the TTL
    # lapses (invariant 4 — no stranded plaintext).
    from gamgui.core import clock as _clock
    from gamgui.web.routes.onboarding import OnboardJob
    st = client.app.state.gamgui
    st.jobs["j1"] = OnboardJob(id="j1", total=1, done=1, applied=1, account_created=1, finished=True,
                               finished_at=_clock.now(),
                               credentials=[{"name": "Ada", "email": "ada@example.com",
                                             "password": "SHEETpw-1234-5678", "org_unit": "/Sales"}])
    r1 = client.get("/onboard/bulk/status?job=j1")
    assert "SHEETpw-1234-5678" in r1.text and r1.headers.get("cache-control") == "no-store"
    r2 = client.get("/onboard/bulk/status?job=j1")
    assert "SHEETpw-1234-5678" in r2.text                       # a refresh within the TTL still shows it
    r3 = client.post("/onboard/bulk/done", data={"job": "j1"})
    assert "SHEETpw-1234-5678" not in r3.text and st.jobs["j1"].credentials == []   # Done drops it
    # a job finished longer ago than the TTL: sheet gone and cleared
    st.jobs["j2"] = OnboardJob(id="j2", total=1, finished=True, finished_at=_clock.now() - 10_000,
                               credentials=[{"name": "B", "email": "b@x.com", "password": "OLDpw", "org_unit": "/"}])
    r4 = client.get("/onboard/bulk/status?job=j2")
    assert "OLDpw" not in r4.text and st.jobs["j2"].credentials == []


# --- group + calendar pickers (search while editing a role) ---

def test_search_groups_filters_by_email_and_name(client):
    r = client.get("/onboard/search/groups?q=sales")     # mock groups: Sales/Staff/IT
    assert r.status_code == 200
    assert "sales@example.com" in r.text and "staff@example.com" not in r.text
    assert client.get("/onboard/search/groups?q=IT").text.count("it@example.com") >= 1   # name match
    both = client.get("/onboard/search/groups").text     # empty query -> all
    assert "sales@example.com" in both and "it@example.com" in both


def test_search_calendars_needs_a_built_index(client):
    r = client.get("/onboard/search/calendars?q=team")
    assert r.status_code == 200 and "No calendar index yet" in r.text


def test_search_calendars_uses_the_index(client, tmp_path):
    from gamgui.core.calendar_index import CalendarIndex, IndexedCalendar
    idx = CalendarIndex(tmp_path / "cal.db")
    idx.replace_all("example.com", [
        IndexedCalendar("team@group.calendar.google.com", "Team Calendar", "o@example.com", "secondary", 3),
        IndexedCalendar("room@resource.calendar.google.com", "Aspen Room", "", "room", 0),
    ])
    client.app.state.gamgui.calendar_index = idx
    r = client.get("/onboard/search/calendars?q=team")
    assert "Team Calendar" in r.text and "team@group.calendar.google.com" in r.text
    assert "Aspen" not in r.text   # filtered by the query
    # an index built for another tenant is not served
    idx.replace_all("other.com", [IndexedCalendar("x@g.com", "X", "", "secondary", 0)])
    assert "No calendar index yet" in client.get("/onboard/search/calendars?q=x").text


@pytest.mark.asyncio
async def test_provision_hire_skips_signature_for_existing_account(connector, tmp_path):
    # Bulk must match the single flow: the role signature is applied only to an account this run
    # created — never clobbering an existing user's signature (create_account=False).
    store = RunbookStore(tmp_path / "ob.json")
    store.set_role("Sales", ["Set up POS"], signature="Classic")
    cfg = store.role("Sales")
    r = await onboarding.provision_hire(connector, SignatureStore(tmp_path / "sig.json"), store, cfg,
                                        _hire(name="Ada Byte", email="ada@example.com", create_account=False))
    assert r["ok"] and r["account_created"] is False and r["signature"] is None


@pytest.mark.asyncio
async def test_run_keeps_credentials_when_tasklist_fails(client, monkeypatch):
    # After the account is created, a task-list failure must NOT strand the one-time password.
    monkeypatch.setattr(onboarding, "generate_temp_password", lambda: "KEEPpw-1234-5678")
    async def boom(self, assignee, title, steps):
        raise RuntimeError("insufficientPermissions: Tasks scope not granted")
    monkeypatch.setattr(
        "gamgui.core.connectors.gam_connector.GAMConnector.create_onboarding_runbook", boom)
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "org_unit": "/Sales"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Ada Byte", "email": "ada@example.com",
                                    "assignee": "it@example.com", "create_account": "1"})
    assert r.status_code == 200
    assert "KEEPpw-1234-5678" in r.text                 # temp password still shown
    assert "Couldn't create the task list" in r.text    # failure surfaced, not swallowed


def test_setup_verify_busts_group_cache(client, monkeypatch):
    # A tenant switch (any successful /setup/verify) must invalidate the non-domain-tagged group
    # cache, or the onboarding group picker serves the previous tenant's groups for the TTL window.
    from gamgui.core.setup import VerifyResult
    st = client.app.state.gamgui
    client.get("/onboard/search/groups")                       # prime group_cache from the mock
    assert st.group_cache._items is not None
    async def ok_verify(self, domain, admin):
        return VerifyResult(ok=True, summary="verified")
    monkeypatch.setattr("gamgui.core.setup.SetupService.verify", ok_verify)
    client.post("/setup/verify", data={"domain": "example.com", "admin": "admin@example.com"})
    assert st.group_cache._items is None                       # busted on switch


@pytest.mark.asyncio
async def test_provision_hire_partial_failure_counts_as_failed(connector, tmp_path):
    # A hire whose group add fails is NOT "ok" — the failure reaches res['errors'] and the job feed.
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    store = RunbookStore(tmp_path / "ob.json")
    store.set_role("Sales", ["Set up POS"], groups=["missing-group@example.com"])  # 404s in the mock
    sig_store = SignatureStore(tmp_path / "sig.json")
    r = await onboarding.provision_hire(connector, sig_store, store, store.role("Sales"), _hire(email="ada@example.com"))
    assert r["ok"] is False and any("groups" in e for e in r["errors"])
    job = OnboardJob(id="t", total=1)
    await _run_bulk_onboard(job, connector, sig_store, store, [(_hire(email="ada@example.com"), store.role("Sales"))], {})
    assert job.failed_total == 1 and job.applied == 0


@pytest.mark.asyncio
async def test_failed_tasklist_create_is_audited(connector, tmp_path, monkeypatch):
    from gamgui.core.gam.errors import GAMError, GAMErrorKind
    orig = connector.runner.run_authenticated
    async def fail_tasklist(domain, argv, **kw):
        if "tasklist" in argv:
            raise GAMError(kind=GAMErrorKind.SCOPE_MISSING, exit_code=1, stderr="insufficient scope")
        return await orig(domain, argv, **kw)
    monkeypatch.setattr(connector.runner, "run_authenticated", fail_tasklist)
    with pytest.raises(GAMError):
        await connector.create_onboarding_runbook("it@example.com", "Onboard Ada", ["Step"])
    audit = (tmp_path / "audit.jsonl").read_text()
    assert '"action": "onboard_runbook"' in audit and '"ok": false' in audit   # attempt recorded


def test_split_name_single_word_has_no_fabricated_surname():
    assert onboarding.split_name("Ada", "", "") == ("Ada", "")
    assert onboarding.split_name("Ada Byte", "", "") == ("Ada", "Byte")


def test_run_single_word_name_requires_last(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Ada", "email": "ada@example.com",
                                    "assignee": "it@example.com", "create_account": "1"})
    assert "first and last name" in r.text.lower()   # single-word name no longer becomes "Ada Ada"


def test_bulk_status_ignores_foreign_job(client):
    from gamgui.web.jobs import BatchJob
    client.app.state.gamgui.jobs["foreign"] = BatchJob(id="foreign", total=3, finished=True)
    r = client.get("/onboard/bulk/status?job=foreign")
    assert r.status_code == 200 and "no longer available" in r.text   # not a 500


def test_gam_error_scrubs_password_from_stderr_and_argv():
    # GAM echoes the command line (incl. the password) on a usage error — the exception must not carry it.
    from gamgui.core.gam.errors import GAMError
    exc = GAMError.from_run(
        2, "ERROR: usage: Command: gam create user @bad.com password SEKRETpw-9999 firstname A",
        ["create", "user", "@bad.com", "password", "SEKRETpw-9999"])
    for surface in (str(exc), exc.stderr or "", " ".join(exc.argv or [])):
        assert "SEKRETpw-9999" not in surface


def test_parse_hire_csv_flags_duplicate_emails():
    rows, errors = onboarding.parse_hire_csv("role,email\nSales,a@x.com\nSales,A@X.com\nSales,b@x.com\n")
    assert [r["email"] for r in rows] == ["a@x.com", "b@x.com"]           # case-insensitive dup dropped
    assert any("duplicate email" in e and "Row 3" in e for e in errors)


def test_run_reports_actual_task_count(client):
    # The mock now 404s create-task on a wrong tasklist id, so "Created N of N" proves real creation.
    client.post("/onboard/role", data={"name": "Cashier", "steps": "A\nB\nC"})
    r = _preview_and_run(client, **{"role": "Cashier", "name": "Jo",
                                    "email": "jo@example.com", "assignee": "it@example.com"})
    assert "<strong>3</strong> of 3 tasks" in r.text


def test_run_welcome_email_sent_and_failed(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    ok = _preview_and_run(client, **{"role": "Sales", "name": "Jo", "email": "jo@example.com",
                                     "assignee": "it@example.com", "send_welcome": "1"})
    assert "sent" in ok.text and "✓" in ok.text                     # sent ✓
    bad = _preview_and_run(client, **{"role": "Sales", "name": "Jo", "email": "jo-SENDFAIL@example.com",
                                      "assignee": "it@example.com", "send_welcome": "1"})
    assert "failed to send" in bad.text


def test_run_create_account_with_groups_calendars_and_signature(client, gam_state):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "signature": "Classic",
                                        "org_unit": "/Sales", "groups": "sales@example.com\nstaff@example.com",
                                        "calendars": "team@group.calendar.google.com"})
    r = _preview_and_run(client, **{"role": "Sales", "name": "Ada Byte", "email": "ada@example.com",
                                    "assignee": "it@example.com", "create_account": "1"})
    assert "Account created" in r.text and "Classic applied" in r.text
    assert "2 of 2 group" in r.text and "1 of 1 shared calendar" in r.text and "of 1 task" in r.text


@pytest.mark.asyncio
async def test_provision_hire_notify_never_audits_password(connector, tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "generate_temp_password", lambda: "NOTIFYpw-1234-5678")
    store = RunbookStore(tmp_path / "ob.json"); store.set_role("Sales", ["Set up POS"])
    r = await onboarding.provision_hire(connector, SignatureStore(tmp_path / "sig.json"), store, store.role("Sales"),
                                        _hire(name="Ada Byte", email="ada@example.com", create_account=True,
                                              first="Ada", last="Byte", notify="ada.personal@example.net"))
    assert r["notified"] is True and r["credential"] is None
    audit = (tmp_path / "audit.jsonl").read_text()
    assert "NOTIFYpw-1234-5678" not in audit and "create_user" in audit   # notifypassword redacted too


def test_bulk_status_does_not_drain_credentials_before_finish(client):
    from gamgui.web.routes.onboarding import OnboardJob
    st = client.app.state.gamgui
    st.jobs["run"] = OnboardJob(id="run", total=2, done=1, applied=1, account_created=1, finished=False,
                                credentials=[{"name": "Ada", "email": "ada@example.com",
                                              "password": "PENDINGpw-1", "org_unit": "/Sales"}])
    r = client.get("/onboard/bulk/status?job=run")
    assert r.status_code == 200 and "PENDINGpw-1" not in r.text          # not served while running
    assert st.jobs["run"].credentials != []                             # not drained early


def test_bulk_preview_accepts_excel_utf8_bom(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    csv = "role,name,email\nSales,Ada,ada@example.com\n".encode("utf-8-sig")   # Excel "CSV UTF-8" BOM
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("hires.csv", csv, "text/csv")})
    assert r.status_code == 200 and "1 hire" in r.text                   # BOM didn't break the header


@pytest.mark.asyncio
async def test_bulk_job_failed_sample_is_capped(tmp_path):
    from gamgui.web.jobs import FAILED_SAMPLE_CAP as _FAILED_SAMPLE_CAP
    from gamgui.web.routes.onboarding import OnboardJob
    job = OnboardJob(id="t", total=_FAILED_SAMPLE_CAP + 50)
    for n in range(_FAILED_SAMPLE_CAP + 50):
        job.record_hire({"email": "h{}@x.com".format(n), "ok": False, "errors": ["boom"]})
    assert job.failed_total == _FAILED_SAMPLE_CAP + 50 and len(job.failed) == _FAILED_SAMPLE_CAP  # #9


@pytest.mark.asyncio
async def test_bulk_recent_feed_holds_no_plaintext_password(connector, tmp_path, monkeypatch):
    import json
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    monkeypatch.setattr(onboarding, "generate_temp_password", lambda: "RECENTpw-9999")
    store = RunbookStore(tmp_path / "ob.json"); store.set_role("Sales", ["Set up POS"])
    job = OnboardJob(id="t", total=1)
    await _run_bulk_onboard(job, connector, SignatureStore(tmp_path / "sig.json"), store,
                            [(_hire(name="Ada Byte", email="ada@example.com", first="Ada", last="Byte",
                                    create_account=True), store.role("Sales"))], {})
    assert "RECENTpw-9999" not in json.dumps([vars(r) for r in job.recent])  # feed never retains plaintext
    assert any(c["password"] == "RECENTpw-9999" for c in job.credentials)   # only the sheet holds it


def test_parse_hire_csv_rejects_invalid_email_targets():
    rows, errors = onboarding.parse_hire_csv(
        "role,email\nSales,oauthuser\nSales,@example.com\nSales,ok@example.com\nSales,\"a,b@example.com\"\n")
    assert [r["email"] for r in rows] == ["ok@example.com"]                 # the traps dropped
    assert sum("not a valid email" in e for e in errors) == 3               # a comma: GAM's <UserList> splits it


def test_parse_hire_csv_refuses_an_unreadable_file_instead_of_raising():
    # B1: a cell over csv's 131,072-char field limit raised csv.Error out of the row loop (a 500).
    text = "role,email,name\nSales,a@x.com,ok\nSales,b@x.com," + "x" * 140000 + "\n"
    rows, errors = onboarding.parse_hire_csv(text)
    assert rows == [] and len(errors) == 1                      # refused whole, never half-imported
    assert errors[0].startswith("Row 3: couldn't read the CSV") and "Nothing was imported" in errors[0]


def test_bulk_preview_unreadable_or_oversized_csv_is_a_friendly_error(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    long_cell = "role,email,name\nSales,a@x.com," + "x" * 140000 + "\n"
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("hires.csv", long_cell, "text/csv")})
    assert r.status_code == 200 and "couldn&#39;t read the CSV" in r.text and "Run onboarding" not in r.text
    big = "role,email\n" + "Sales,a@x.com\n" * 80000                # ~1.1 MB of otherwise-valid rows
    r = client.post("/onboard/bulk/preview", files={"csv_file": ("hires.csv", big, "text/csv")})
    assert r.status_code == 200 and "over 1 MB" in r.text and "Run onboarding" not in r.text


def test_run_rejects_invalid_email(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "groups": "sales@example.com"})
    r = client.post("/onboard/run", data={"role": "Sales", "name": "X", "email": "oauthuser",
                                          "assignee": "it@example.com"})
    assert "valid email" in r.text.lower()   # rejected before any group-add targets the admin


def test_preview_rejects_invalid_email(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    r = client.post("/onboard/preview", data={"role": "Sales", "name": "X", "email": "oauthuser"})
    assert "valid email" in r.text.lower()   # caught at preview, before Run


@pytest.mark.asyncio
async def test_a_cancelled_runbook_build_is_audited_as_interrupted(connector, monkeypatch):
    # Quitting mid-build cancels the job: the task list already exists in the assignee's Google Tasks,
    # so the audit log must say so. The per-step handlers caught only Exception and CancelledError
    # (a BaseException) slipped past them, leaving no record at all.
    import asyncio

    from gamgui.core.connectors.gam_connector import INTERRUPTED

    real = connector.runner.run_authenticated
    stall = asyncio.Event()

    async def run(domain, argv, **kw):
        if "task" in argv and "tasklist" not in argv:
            await stall.wait()                      # the first task hangs until cancelled
        return await real(domain, argv, **kw)

    monkeypatch.setattr(connector.runner, "run_authenticated", run)
    job = asyncio.create_task(connector.create_onboarding_runbook("it@example.com", "Onboard Ada", ["A", "B"]))
    await asyncio.sleep(0.5)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    [rec] = [e for e in connector.audit.tail() if e["action"] == "onboard_runbook"]
    assert rec["ok"] is False and rec["extra"]["error"] == INTERRUPTED
    assert rec["extra"]["tasks"] == 0 and rec["extra"]["tasklist_id"]


def test_the_csv_template_only_uses_reserved_example_domains():
    # The template is what an operator downloads and edits. Its sample `notify` was once a real,
    # registrable gmail.com address — keep that row by mistake and Google would email a new
    # hire's sign-in details there. RFC 2606's example.* domains deliver nowhere.
    from gamgui.core.onboarding import HIRE_CSV_TEMPLATE

    domains = set(re.findall(r"@([\w.-]+)", HIRE_CSV_TEMPLATE))
    assert domains and domains <= {"example.com", "example.net", "example.org"}, domains


@pytest.mark.parametrize("value, ok", [
    ("ada@example.com", True), ("a.b+tag@sub.example.co.uk", True), ("  ada@example.com  ", True),
    ("oauthuser", False), ("@example.com", False), ("ada@", False), ("ada@example", False),
    ("a,b@example.com", False), ("ada@exa mple.com", False), ("ada@@example.com", False),
    ("ada@example..com", False), ("ada@.example.com", False), ("ada@example.com.", False),
])
def test_looks_like_email_cases(value, ok):
    assert onboarding.looks_like_email(value) is ok


def test_looks_like_email_is_linear_on_a_hostile_address():
    # CodeQL py/polynomial-redos: `[^@\s,]+\.[^@\s,]+` let the domain match its dots two ways, so
    # "!@!." + "!." * n took seconds at n=20,000 (quadratic). Domain labels no longer contain dots.
    import time
    start = time.monotonic()
    assert onboarding.looks_like_email("!@!." + "!." * 200_000 + "@") is False
    assert time.monotonic() - start < 0.5


# --- a just-created account Google hasn't finished setting up (seen live 2026-09-30) ----------------------

CAL = "team@group.calendar.google.com"


@pytest.fixture
def new_account_lag(gam_state):
    """Arm the mock: an account `create user` makes fails its next N per-user calls as it did live."""
    def arm(n: int) -> None:
        (gam_state / "new_account_lag").write_text(str(n))
    return arm


def _new_hire_role(tmp_path, **role):
    store = RunbookStore(tmp_path / "ob.json")
    store.set_role("Sales", ["Set up POS"], **role)
    return store, SignatureStore(tmp_path / "sig.json")


def _reports():
    got: list = []
    return got, lambda step, ok, reason, _detail: got.append((step["what"], ok, reason))


@pytest.mark.asyncio
async def test_a_new_accounts_signature_and_calendar_wait_for_google_then_apply(connector, tmp_path,
                                                                                new_account_lag):
    new_account_lag(2)   # the signature and the calendar each refused once, as they were live
    store, sigs = _new_hire_role(tmp_path, signature="Classic", calendars=[CAL])
    r = await onboarding.provision_hire(connector, sigs, store, store.role("Sales"),
                                        _hire(first="Ada", last="Byte", create_account=True))
    assert r["account_created"] and r["ok"] and not r["errors"]          # parked, not failed
    assert [w["what"] for w in r["waiting"]] == ["signature", "calendar"]
    assert r["signature"] is None and r["calendars"]["waiting"] == [CAL]
    got, report = _reports()
    await onboarding.finish_new_accounts(connector, r["waiting"], report, waits=(0,))
    assert got == [("signature", True, ""), ("calendar", True, "")]
    audit = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [(a["action"], a["ok"]) for a in audit if a["action"] in ("set_signature", "subscribe_calendar")] == [
        ("set_signature", False), ("subscribe_calendar", False), ("set_signature", True), ("subscribe_calendar", True)]


@pytest.mark.asyncio
async def test_finishing_gives_up_after_its_last_round_and_says_what_to_do(connector, tmp_path, new_account_lag):
    new_account_lag(10)
    store, sigs = _new_hire_role(tmp_path, signature="Classic")
    r = await onboarding.provision_hire(connector, sigs, store, store.role("Sales"),
                                        _hire(first="Ada", last="Byte", create_account=True))
    got: list = []
    await onboarding.finish_new_accounts(connector, r["waiting"],
                                         lambda step, ok, why, detail: got.append((ok, why, detail)), waits=(0, 0))
    # GAM's last words stay with it: they can also mean a missing scope, which a wait never fixes.
    assert got == [(False, onboarding.NOT_READY_REASON, "GAM failed (unknown, exit=50): User: ada@example.com, "
                    "User Set Failed: access_denied: Requested client not authorized")]
    got, report = _reports()
    await onboarding.finish_new_accounts(connector, r["waiting"], report, stopped=lambda: True, waits=(0,))
    assert got == [("signature", False, onboarding.STOPPED_REASON)]


@pytest.mark.asyncio
async def test_an_existing_account_is_never_parked(connector, tmp_path, gam_state):
    # The same refusal on an account this run didn't create is a real failure (a service turned off, a
    # delegation scope missing), reported at once — not retried for minutes.
    (gam_state / "provisioning").mkdir()
    (gam_state / "provisioning" / "ada@example.com").write_text("5")
    store, sigs = _new_hire_role(tmp_path, calendars=[CAL])
    r = await onboarding.provision_hire(connector, sigs, store, store.role("Sales"), _hire())
    assert not r["waiting"] and r["calendars"]["failed"] == [CAL] and not r["ok"]


@pytest.mark.asyncio
async def test_the_new_hires_own_task_list_waits_too(connector, tmp_path, new_account_lag):
    new_account_lag(1)   # assignee left blank: the checklist goes to the account just created
    store, sigs = _new_hire_role(tmp_path)
    r = await onboarding.provision_hire(connector, sigs, store, store.role("Sales"),
                                        _hire(first="Ada", last="Byte", create_account=True, assignee=""))
    assert [w["what"] for w in r["waiting"]] == ["tasks"] and r["tasklist"] is None and not r["errors"]
    got, report = _reports()
    await onboarding.finish_new_accounts(connector, r["waiting"], report, waits=(0,))
    assert got == [("tasks", True, "")]


@pytest.mark.asyncio
async def test_no_license_left_skips_the_later_accounts_but_not_the_other_rows(connector, tmp_path, gam_calls):
    # Every later create would be refused the same way, so it isn't tried; a row for an existing
    # account needs no license and still runs (review of the first cut, which stopped the whole CSV).
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    store, sigs = _new_hire_role(tmp_path)
    rows = [_hire(name="A One", email="a-USERLIMIT@example.com", first="A", last="One", create_account=True),
            _hire(name="B Two", email="b@example.com", first="B", last="Two", create_account=True),
            _hire(name="Cy Three", email="cy@example.com")]
    job = OnboardJob(id="t", total=3)
    await _run_bulk_onboard(job, connector, sigs, store, [(r, store.role("Sales")) for r in rows], {})
    assert job.done == 3 and not job.error and job.applied == 1
    assert [(f.item, "no free license" in f.reason) for f in job.failed] == [
        ("a-USERLIMIT@example.com", True), ("b@example.com", True)]
    assert [c[2] for c in gam_calls() if c[:2] == ["create", "user"]] == ["a-USERLIMIT@example.com"]


def test_a_single_hire_refused_for_want_of_a_license_says_so(client):
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    r = _preview_and_run(client, role="Sales", name="Ada Byte", email="ada-USERLIMIT@example.com",
                         assignee="it@example.com", create_account="1")
    assert "Couldn&#39;t create the account. Your Google Workspace subscription has no free license" in r.text


@pytest.mark.asyncio
async def test_a_stopped_bulk_run_lists_what_waits_for_google_instead_of_retrying(connector, tmp_path,
                                                                                   new_account_lag):
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    new_account_lag(1)
    store, sigs = _new_hire_role(tmp_path, signature="Classic")
    rows = [_hire(name="Ada Byte", email="ada@example.com", create_account=True),
            _hire(name="Bo Ng", email="bo@example.com", create_account=True)]
    job = OnboardJob(id="t", total=2)

    class StopAfterFirst:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        async def create_onboarding_runbook(self, *a, **kw):
            job.cancel_requested = True
            return await self.inner.create_onboarding_runbook(*a, **kw)

    jobs: dict = {}
    await _run_bulk_onboard(job, StopAfterFirst(connector), sigs, store, [(r, store.role("Sales")) for r in rows], jobs)
    assert not job.finishing and not jobs
    assert job.error.startswith("Stopped by you — 1 not attempted.")
    assert "1 step left waiting for Google to set up the new accounts was not retried" in job.error


@pytest.mark.asyncio
async def test_bulk_hands_the_waiting_steps_to_one_finishing_job(connector, tmp_path, new_account_lag, monkeypatch):
    from gamgui.web.routes.onboarding import OnboardJob, _run_bulk_onboard
    new_account_lag(1)
    monkeypatch.setattr(onboarding, "NEW_ACCOUNT_WAITS", (0,))
    store, sigs = _new_hire_role(tmp_path, signature="Classic")
    rows = [_hire(name="Ada Byte", email="ada@example.com", create_account=True),
            _hire(name="Bo Ng", email="bo@example.com", create_account=True)]
    jobs: dict = {}
    job = OnboardJob(id="t", total=2)
    await _run_bulk_onboard(job, connector, sigs, store, [(r, store.role("Sales")) for r in rows], jobs)
    assert job.applied == 2 and job.recent[0].reason == "waiting for Google: signature"
    finishing = jobs[job.finishing]
    await finishing.task
    assert finishing.title == "Finishing setup for 2 new accounts"
    assert finishing.finished and finishing.applied == 2 and not finishing.error


def test_run_shows_what_waits_for_google_and_finishes_it(client, new_account_lag, monkeypatch):
    new_account_lag(2)
    monkeypatch.setattr(onboarding, "NEW_ACCOUNT_WAITS", (0,))
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS", "signature": "Classic",
                                        "calendars": CAL})
    r = _preview_and_run(client, role="Sales", name="Ada Byte", email="ada@example.com",
                         assignee="it@example.com", create_account="1")
    assert "Account created" in r.text and "waiting for Google — applied as soon" in r.text
    assert "0 of 1 shared calendar" in r.text and "1 waiting for Google" in r.text
    job_id = re.search(r'/onboard/finish/status\?job=([\w-]+)', r.text).group(1)
    job = client.app.state.gamgui.jobs[job_id]
    wait_for_job(client, job)
    shown = client.get(f"/onboard/finish/status?job={job_id}").text
    assert "Finishing setup — done" in shown and job.applied == 2


@pytest.mark.asyncio
async def test_stop_ends_the_wait_for_google_at_once(connector):
    # The rounds wait minutes apart: Stop must not leave the job sleeping out the rest of the wait.
    import asyncio
    from gamgui.web.routes.onboarding import FinishJob, _run_finish
    step = {"what": "calendar", "email": "ada@example.com", "calendar": CAL}
    job = FinishJob(total=1, kind="finish")
    task = asyncio.create_task(_run_finish(job, connector, [step], waits=(30,)))
    await asyncio.sleep(0.05)
    assert job.next_try_in > 25
    job.cancel_requested = True
    await asyncio.wait_for(task, 3)
    assert job.error == "Stopped by you." and [(f.item, f.reason) for f in job.failed] == [
        (onboarding.step_label(step), onboarding.STOPPED_REASON)]


# --- a store file that can't be read is kept, never saved over (failure-log 2026-11-18) ---------------------------

def _unreadable(path, how):
    if how == "not json":
        path.write_text('{"roles": {"Cashier": ["step"]')            # cut off mid-write
    elif how == "not a store":
        path.write_text('["a list, not a store"]')
    else:                                                               # a read the OS refuses
        path.write_text('{"roles": {}}')
        path.chmod(0)


@pytest.mark.parametrize("store_cls, name", [(RunbookStore, "onboarding.json"), (SignatureStore, "signatures.json")])
@pytest.mark.parametrize("how", ["not json", "not a store", "refused"])
def test_a_store_that_cant_be_read_is_set_aside_and_never_saved_over(tmp_path, store_cls, name, how):
    if how == "refused" and os.geteuid() == 0:
        pytest.skip("root reads a 0000 file")
    path = tmp_path / name
    _unreadable(path, how)
    original = None if how == "refused" else path.read_text()
    store = store_cls(path)
    assert store.set_aside is not None and store.set_aside.exists() and not path.exists()
    if store_cls is RunbookStore:
        store.set_role("Barista", ["one step"])
    else:
        store.save("Mine", "<p>hi</p>")
    assert path.exists() and store.set_aside.exists()      # the save wrote a new file beside the kept one
    if original is not None:
        assert store.set_aside.read_text() == original
    store.set_aside.chmod(0o600)


def test_a_missing_store_file_is_the_seed_and_nothing_is_set_aside(tmp_path):
    assert RunbookStore(tmp_path / "ob.json").set_aside is None
    assert SignatureStore(tmp_path / "sig.json").set_aside is None


def test_the_screens_say_a_store_file_was_set_aside(tmp_path, monkeypatch):
    monkeypatch.setenv("GAM_MOCK_FIXTURES", str(FIXTURES))
    (tmp_path / "onboarding.json").write_text("not json")
    (tmp_path / "signatures.json").write_text("not json")
    with _client(tmp_path, FIXTURES / "mock_gam.sh") as c:
        c.get("/?token=t")
        assert "The saved roles file couldn't be read, so it was moved aside" in c.get("/onboard").text
        assert "The saved templates file couldn't be read, so it was moved aside" in c.get("/signatures/templates").text


def test_a_create_that_raised_says_so_without_pointing_at_details(client, monkeypatch, caplog):
    # A create that raised before GAM could say why has no GAM line to show: the panel mustn't point at
    # details that aren't there, and Python's words go to the log, not the screen (roadmap 0.4).
    from gamgui.core.connectors.gam_connector import GAMConnector

    async def boom(*_a, **_k):
        raise OSError("/private/var/secret-path: Permission denied")

    monkeypatch.setattr(GAMConnector, "create_user", boom)
    client.post("/onboard/role", data={"name": "Sales", "steps": "Set up POS"})
    with caplog.at_level("ERROR"):
        r = _preview_and_run(client, role="Sales", name="Ada Byte", email="ada@example.com",
                             assignee="it@example.com", create_account="1")
    assert "Couldn&#39;t create the account. Something went wrong talking to GAM." in r.text
    assert "See details below" not in r.text and "<details" not in r.text
    assert "secret-path" not in r.text and "secret-path" in caplog.text


@pytest.mark.parametrize("make, first, second", [
    (RunbookStore, lambda s: s.set_role("Cashier", ["Count the drawer"]), lambda s: s.set_role("Barista", ["Learn it"])),
    (SignatureStore, lambda s: s.save("Mine", "<p>New</p>"), lambda s: s.save("Other", "<p>x</p>")),
], ids=["roles", "signatures"])
def test_a_save_that_dies_midway_leaves_the_last_one_whole(tmp_path, monkeypatch, make, first, second):
    # Written in place, a save truncated the file first, so a quit, crash or full disk partway left a cut-off file; the
    # next load set it aside and the operator's roles or templates were gone from the screen. Now the old file stands.
    path = tmp_path / "store.json"
    store = make(path)
    first(store)                                        # a first save, whole
    before = path.read_bytes()

    def full_disk(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "fsync", full_disk)
    with pytest.raises(OSError):
        second(store)
    assert path.read_bytes() == before                  # the last save, untouched
    assert sorted(p.name for p in tmp_path.iterdir()) == ["store.json"]   # no temp file left behind
    reloaded = make(path)
    assert reloaded.set_aside is None                   # read back whole, nothing moved aside
    assert oct(path.stat().st_mode & 0o777) == "0o600"
