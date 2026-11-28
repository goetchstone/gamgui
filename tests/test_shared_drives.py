"""Shared drives (roadmap 4.7): a drive's members read with `print drivefileacls`, and one member added, re-roled or removed
at a time, each previewed. The preview reads the members again and holds the change; the click reads them a third time and
refuses one that no longer fits. A drive is never left without a manager here, and a members read that failed or came back
without the drive is unknown, never "no members" (invariant 10)."""

from __future__ import annotations

import re
from html import unescape

import pytest

from gamgui.core import shared_drives as sd
from gamgui.core.gam.commands import DRIVE_ROLES, GAMCommands
from gamgui.core.gam.errors import GAMError

from .helpers import gam_writes
from .test_users_web import client  # noqa: F401  (the fixture)

FINANCE = "0AFINANCEuk9PVA"      # mock: alice manages it, pat@partner.org contributes
LEGAL = "0ALEGALuk9PVA"          # alice its only manager; the drive takes only the domain's users
OLD = "0AOLDuk9PVA"              # bob its only manager; a group (it-admins) is a content manager
ALICE_ID, PAT_ID, BOB_ID, GROUP_ID = "100000000000000000001", "07001", "100000000000000000002", "07003"


def _text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _m(pid, role, email="", kind="user", deleted=False):
    return sd.Member(pid, kind, role, email or f"{pid}@example.com", deleted=deleted)


DRIVE = sd.SharedDrive(FINANCE, "Finance")


# --- the argv ---------------------------------------------------------------------------------------------------------------

def test_each_change_is_one_drive_one_member_and_each_value_one_element():
    assert GAMCommands.print_drive_members(FINANCE) == ["print", "drivefileacls", "shareddriveid", FINANCE, "formatjson"]
    assert GAMCommands.add_drive_member(FINANCE, "group", "it@example.com", "fileorganizer") == [
        "create", "drivefileacl", "shareddriveid", FINANCE, "group", "it@example.com", "role", "fileorganizer"]
    assert GAMCommands.set_drive_member_role(FINANCE, PAT_ID, "reader") == [
        "update", "drivefileacl", "shareddriveid", FINANCE, "id:07001", "role", "reader"]
    assert GAMCommands.remove_drive_member(FINANCE, PAT_ID) == ["delete", "drivefileacl", "shareddriveid", FINANCE, "id:07001"]


@pytest.mark.parametrize("call", [
    lambda: GAMCommands.print_drive_members("0A x"),                                   # a second word
    lambda: GAMCommands.print_drive_members("shareddrive:Finance"),                    # GAM reads a name
    lambda: GAMCommands.add_drive_member(FINANCE, "anyone", "a@example.com", "reader"),   # not a member
    lambda: GAMCommands.add_drive_member(FINANCE, "domain", "example.com", "reader"),
    lambda: GAMCommands.add_drive_member(FINANCE, "user", "alice", "reader"),          # GAM adds its domain
    lambda: GAMCommands.add_drive_member(FINANCE, "user", "a@example.com,b@example.com", "reader"),
    lambda: GAMCommands.add_drive_member(FINANCE, "user", "a@example.com", "owner"),   # GAM transfers ownership
    lambda: GAMCommands.add_drive_member(FINANCE, "user", "a@example.com", "manager"), # GAM takes it; this app sends one word each
    lambda: GAMCommands.set_drive_member_role(FINANCE, "alice@example.com", "reader"), # by ID only (Drive v2's lookup)
    lambda: GAMCommands.set_drive_member_role(FINANCE, "07001 role owner", "reader"),
    lambda: GAMCommands.remove_drive_member(FINANCE, ""),
    lambda: GAMCommands.remove_drive_member("", PAT_ID),
])
def test_what_gam_would_not_do_as_shown_is_refused(call):
    with pytest.raises(ValueError):
        call()


def test_the_roles_offered_are_drives_five_in_gams_words():
    assert [w for w, _ in sd.ROLE_CHOICES] == list(DRIVE_ROLES)
    assert [label for _, label in sd.ROLE_CHOICES] == ["Manager", "Content manager", "Contributor", "Commenter", "Viewer"]


# --- reading the members ----------------------------------------------------------------------------------------------------

def _row(perms, drive=FINANCE):
    return {"Owner": "admin@example.com", "id": drive, "permissions": perms}


def test_one_row_for_the_drive_is_its_members_managers_first():
    got = sd.members_from([_row([
        {"id": PAT_ID, "type": "user", "role": "writer", "emailAddress": "pat@partner.org"},
        {"id": ALICE_ID, "type": "user", "role": "organizer", "emailAddress": "alice@example.com", "displayName": "Alice"},
    ])], FINANCE)
    assert [(m.id, m.role, m.who) for m in got] == [(ALICE_ID, "organizer", "alice@example.com"), (PAT_ID, "writer", "pat@partner.org")]


def test_a_drive_read_with_no_member_is_an_answer():
    assert sd.members_from([_row([])], FINANCE) == []


@pytest.mark.parametrize("records", [
    [],                                                     # GAM passed the drive over without a word
    [_row([], drive=LEGAL)],                                # another drive's row
    [_row([]), _row([])],                                   # more than the one drive
    [{"Owner": "admin@example.com", "id": FINANCE}],        # the members left out
    [_row([{"type": "user", "role": "organizer", "emailAddress": "alice@example.com"}])],   # no ID: no change could name it
    [_row([{"id": "07001 role owner", "role": "reader"}])],
])
def test_a_read_without_its_answer_is_unknown_never_no_members(records):
    with pytest.raises(sd.Unread):
        sd.members_from(records, FINANCE)


# --- planning a change ------------------------------------------------------------------------------------------------------

MEMBERS = [_m(ALICE_ID, "organizer", "alice@example.com"), _m(PAT_ID, "writer", "pat@partner.org")]


def test_an_add_is_held_as_typed_with_its_role_and_kind():
    change, why = sd.plan(MEMBERS, DRIVE, sd.ADD, email=" carol@example.com ", kind="user", role="commenter")
    assert why == "" and change.argv == GAMCommands.add_drive_member(FINANCE, "user", "carol@example.com", "commenter")
    assert change.question == "Add carol@example.com to Finance as Commenter?"
    assert change.done == "Added carol@example.com to Finance as Commenter."


@pytest.mark.parametrize("email, kind, role, said", [
    ("PAT@partner.org", "user", "reader", "pat@partner.org is already on Finance as Contributor: change their role instead."),
    ("carol", "user", "reader", "Enter one full email address"),
    ("carol@example.com", "anyone", "reader", "person or a group"),
    ("carol@example.com", "user", "owner", "Pick a role."),
])
def test_an_add_that_cant_be_made_as_asked_says_why(email, kind, role, said):
    change, why = sd.plan(MEMBERS, DRIVE, sd.ADD, email=email, kind=kind, role=role)
    assert change is None and said in why


def test_a_role_change_and_a_removal_name_the_member_by_its_permission():
    change, _ = sd.plan(MEMBERS, DRIVE, sd.ROLE, member_id=PAT_ID, role="reader")
    assert change.argv == GAMCommands.set_drive_member_role(FINANCE, PAT_ID, "reader")
    assert change.question == "Change pat@partner.org on Finance from Contributor to Viewer?"
    change, _ = sd.plan(MEMBERS, DRIVE, sd.REMOVE, member_id=PAT_ID)
    assert change.argv == GAMCommands.remove_drive_member(FINANCE, PAT_ID)
    assert change.question == "Remove pat@partner.org (Contributor) from Finance?"


def test_the_last_manager_is_never_removed_or_demoted():
    for action, role in ((sd.REMOVE, ""), (sd.ROLE, "fileorganizer")):
        change, why = sd.plan(MEMBERS, DRIVE, action, member_id=ALICE_ID, role=role)
        assert change is None and "alice@example.com is Finance's only manager" in why
    two = MEMBERS + [_m("08", "organizer", "carol@example.com")]
    assert sd.plan(two, DRIVE, sd.REMOVE, member_id=ALICE_ID)[0] is not None


def test_a_manager_whose_account_is_gone_doesnt_count():
    members = MEMBERS + [_m("08", "organizer", "gone@example.com", deleted=True)]
    assert sd.plan(members, DRIVE, sd.REMOVE, member_id=ALICE_ID)[0] is None
    assert sd.plan(members, DRIVE, sd.REMOVE, member_id="08")[0] is not None   # removing the gone one is fine


def test_a_group_manager_counts_as_a_manager():
    members = MEMBERS + [_m("08", "organizer", "it@example.com", kind="group")]
    assert sd.plan(members, DRIVE, sd.REMOVE, member_id=ALICE_ID)[0] is not None


@pytest.mark.parametrize("action, member, role, said", [
    (sd.ROLE, PAT_ID, "writer", "already Contributor"),
    (sd.ROLE, "999", "reader", "isn't on Finance any more"),
    (sd.REMOVE, "999", "", "isn't on Finance any more"),
    ("transfer", PAT_ID, "", "Pick what to change."),
])
def test_a_change_to_a_member_that_doesnt_fit_says_why(action, member, role, said):
    change, why = sd.plan(MEMBERS, DRIVE, action, member_id=member, role=role)
    assert change is None and said in why


def test_a_change_runs_only_against_the_members_it_was_made_from():
    add, _ = sd.plan(MEMBERS, DRIVE, sd.ADD, email="carol@example.com", kind="user", role="reader")
    assert sd.moved(add, MEMBERS) == ""
    assert "was added to Finance since the preview" in sd.moved(add, MEMBERS + [_m("08", "reader", "Carol@example.com")])
    demote, _ = sd.plan(MEMBERS, DRIVE, sd.ROLE, member_id=PAT_ID, role="reader")
    assert sd.moved(demote, MEMBERS) == ""
    assert "isn't on Finance any more" in sd.moved(demote, MEMBERS[:1])
    assert "role on Finance changed since the preview, to Manager" in sd.moved(demote, [MEMBERS[0], _m(PAT_ID, "organizer")])
    two = MEMBERS + [_m("08", "organizer", "carol@example.com")]
    remove, _ = sd.plan(two, DRIVE, sd.REMOVE, member_id=ALICE_ID)
    assert "only manager" in sd.moved(remove, MEMBERS)     # the other manager went meanwhile
    promote, _ = sd.plan(two, DRIVE, sd.ROLE, member_id="08", role="writer")
    assert "only manager" in sd.moved(promote, [MEMBERS[1], two[2]])


# --- the screen ---------------------------------------------------------------------------------------------------------------

def _preview(client, **form):  # noqa: F811
    r = client.post("/drives/preview", data={"drive": FINANCE, **form})
    token = re.search(r'name="preview" value="([^"]+)"', r.text)
    return r, (token.group(1) if token else "")


def _apply(client, token):  # noqa: F811
    return client.post("/drives/apply", data={"preview": token, "confirmed": "1"})


def test_the_finder_lists_the_drives_and_groups_links_to_it(client, gam_calls):  # noqa: F811
    assert 'href="/drives"' in client.get("/groups").text
    page = client.get("/drives").text
    assert "Finance" in page and "Legal hold" in page and f"/drives/members?id={FINANCE}" in page
    assert "Finance" in client.get("/drives/search?q=fin").text and "Legal hold" not in client.get("/drives/search?q=fin").text
    assert gam_writes(gam_calls()) == []


def test_a_list_that_couldnt_be_read_says_so_never_no_drives(client, gam_state):  # noqa: F811
    (gam_state / "drive_token_silent").touch()
    page = _text(client.get("/drives/search?refresh=1").text)
    assert "Couldn't list the shared drives" in page and "has no shared drive" not in page
    (gam_state / "drive_token_silent").unlink()
    (gam_state / "nodrives").touch()
    assert "The domain has no shared drive." in _text(client.get("/drives/search?refresh=1").text)   # GAM's own none (60)


def test_the_panel_shows_each_member_and_offers_each_change(client, gam_calls):  # noqa: F811
    panel = client.get(f"/drives/members?id={FINANCE}").text
    text = _text(panel)
    assert "alice@example.com" in text and "pat@partner.org" in text and "Manager" in text and "Contributor" in text
    assert f'name="member" value="{PAT_ID}"' in panel and 'hx-post="/drives/preview"' in panel
    assert gam_writes(gam_calls()) == []


def test_members_that_couldnt_be_read_are_unknown_never_none(client, gam_state):  # noqa: F811
    (gam_state / "acl_dropped").mkdir()
    (gam_state / "acl_dropped" / FINANCE).touch()
    text = _text(client.get(f"/drives/members?id={FINANCE}").text)
    assert "Couldn't read Finance's members" in text and "has no members" not in text
    (gam_state / "acl_dropped" / FINANCE).unlink()
    (gam_state / "drive_token_silent").touch()     # the titles alone, exit 0: no row for the drive
    text = _text(client.get(f"/drives/members?id={FINANCE}").text)
    assert "GAM answered without the drive's members" in text and "has no members" not in text


def test_the_preview_holds_the_change_and_writes_nothing(client, gam_calls):  # noqa: F811
    r, token = _preview(client, action="add", email="carol@example.com", kind="user", role="reader")
    text = _text(r.text)
    assert token and "Add carol@example.com to Finance as Viewer?" in text
    assert "gam create drivefileacl shareddriveid 0AFINANCEuk9PVA user carol@example.com role reader" in text
    assert gam_writes(gam_calls()) == []


def test_an_add_runs_and_the_list_shows_it(client, gam_state, gam_calls):  # noqa: F811
    _, token = _preview(client, action="add", email="carol@example.com", kind="user", role="reader")
    text = _text(_apply(client, token).text)
    assert "Added carol@example.com to Finance as Viewer." in text and "carol@example.com" in text
    assert gam_writes(gam_calls()) == [GAMCommands.add_drive_member(FINANCE, "user", "carol@example.com", "reader")]
    assert "already on Finance as Viewer" in _text(_preview(client, action="add", email="carol@example.com", kind="user",
                                                            role="reader")[0].text)


def test_a_role_change_and_a_removal_run_as_previewed(client, gam_state, gam_calls):  # noqa: F811
    _, token = _preview(client, action="role", member=PAT_ID, role="commenter")
    assert "pat@partner.org is now Commenter on Finance." in _text(_apply(client, token).text)
    _, token = _preview(client, action="remove", member=PAT_ID)
    text = _text(_apply(client, token).text)
    assert "Removed pat@partner.org from Finance." in text and "pat@partner.org (" not in text
    assert gam_writes(gam_calls()) == [GAMCommands.set_drive_member_role(FINANCE, PAT_ID, "commenter"),
                                       GAMCommands.remove_drive_member(FINANCE, PAT_ID)]


def test_the_last_manager_is_refused_at_the_preview(client, gam_calls):  # noqa: F811
    r, token = _preview(client, drive=OLD, action="remove", member=BOB_ID)
    assert not token and "bob@example.com is Old projects's only manager" in _text(r.text)
    r, token = _preview(client, drive=OLD, action="remove", member=GROUP_ID)
    assert token     # a content manager may go: bob still manages it
    assert gam_writes(gam_calls()) == []


def test_a_change_made_since_the_preview_is_never_run(client, gam_state, gam_calls):  # noqa: F811
    _, demote = _preview(client, action="role", member=PAT_ID, role="reader")
    _, remove = _preview(client, action="remove", member=PAT_ID)
    _apply(client, remove)
    text = _text(_apply(client, demote).text)
    assert "pat@partner.org isn't on Finance any more. Nothing is changed: preview it again." in text
    assert gam_writes(gam_calls()) == [GAMCommands.remove_drive_member(FINANCE, PAT_ID)]


def test_the_confirm_step_runs_once_and_only_with_its_token(client, gam_state, gam_calls):  # noqa: F811
    _, token = _preview(client, action="role", member=PAT_ID, role="reader")
    assert "preview the change again" in _text(client.post("/drives/apply", data={"preview": "forged", "confirmed": "1"}).text)
    client.post("/drives/apply", data={"preview": token})            # not from its confirm step
    assert gam_writes(gam_calls()) == []
    _, token = _preview(client, action="role", member=PAT_ID, role="reader")
    _apply(client, token)
    assert "already run" in _text(_apply(client, token).text)
    assert gam_writes(gam_calls()) == [GAMCommands.set_drive_member_role(FINANCE, PAT_ID, "reader")]


def test_a_members_read_that_fails_at_the_click_runs_nothing(client, gam_state, gam_calls):  # noqa: F811
    _, token = _preview(client, action="remove", member=PAT_ID)
    (gam_state / "acl_dropped").mkdir()
    (gam_state / "acl_dropped" / FINANCE).touch()
    assert "Couldn't read Finance's members again, so nothing is changed." in _text(_apply(client, token).text)
    assert gam_writes(gam_calls()) == []


def test_googles_refusal_reaches_the_screen_and_nothing_reads_as_done(client, gam_state, gam_calls):  # noqa: F811
    r, token = _preview(client, drive=LEGAL, action="add", email="pat@partner.org", kind="user", role="reader")
    text = _text(_apply(client, token).text)
    assert "Couldn't add pat@partner.org to Legal hold as Viewer." in text and "Added" not in text
    assert "only allows members from its own domain" in text   # GAM's error, one click away


def test_a_write_gam_skipped_without_a_word_isnt_done(client, gam_state, gam_calls):  # noqa: F811
    _, token = _preview(client, action="remove", member=PAT_ID)
    original = client.app.state.gamgui.connector.drive_members

    async def read_then_go_silent(drive_id):
        found = await original(drive_id)
        (gam_state / "drive_token_silent").touch()   # Google refuses the token between the read and the write
        return found
    client.app.state.gamgui.connector.drive_members = read_then_go_silent
    text = _text(_apply(client, token).text)
    assert "GAM exited without saying it did this" in text and "Removed" not in text
    audit = (client.app.state.gamgui.connector.audit.path).read_text()
    assert '"action": "remove_drive_member"' in audit and '"ok": false' in audit


# --- the orphan check: drives a leaver is the only active manager of ------------------------------------------------------

class _U:
    def __init__(self, email, suspended=False):
        self.primary_email, self.suspended = email, suspended


def _acl(drive, email, role="organizer", kind="user", deleted=False):
    return {"id": drive, "permission": {"id": "1", "emailAddress": email, "role": role, "type": kind, "deleted": deleted}}


FIN, LEG = sd.SharedDrive(FINANCE, "Finance"), sd.SharedDrive(LEGAL, "Legal hold")
PEOPLE = [_U("alice@example.com"), _U("carol@example.com"), _U("bob@example.com", suspended=True)]


def test_a_drive_only_they_manage_is_at_risk_and_one_someone_else_manages_isnt():
    found = sd.managed_alone("Alice@example.com", [FIN, LEG], [
        _acl(FINANCE, "alice@example.com"), _acl(FINANCE, "pat@partner.org", role="writer"),
        _acl(LEGAL, "alice@example.com"), _acl(LEGAL, "carol@example.com")], PEOPLE)
    assert [(a.drive.id, a.why) for a in found.at_risk] == [(FINANCE, "no other manager")] and found.unread == ()


@pytest.mark.parametrize("other, why", [
    (_acl(FINANCE, "bob@example.com"), "bob@example.com: suspended"),
    (_acl(FINANCE, "gone@example.com"), "gone@example.com: not in the directory"),
    (_acl(FINANCE, "carol@example.com", deleted=True), "no other manager"),             # its account is gone
    (_acl(FINANCE, "carol@example.com", role="fileOrganizer"), "no other manager"),     # not a manager
])
def test_another_manager_who_cant_act_doesnt_count(other, why):
    found = sd.managed_alone("alice@example.com", [FIN], [_acl(FINANCE, "alice@example.com"), other], PEOPLE)
    assert [a.why for a in found.at_risk] == [why]


def test_a_group_manager_counts_and_a_drive_they_dont_manage_isnt_listed():
    rows = [_acl(FINANCE, "alice@example.com"), _acl(FINANCE, "it@example.com", kind="group"),
            _acl(LEGAL, "alice@example.com", role="writer")]
    assert sd.managed_alone("alice@example.com", [FIN, LEG], rows, PEOPLE).at_risk == ()


def test_a_drive_the_permissions_read_left_out_is_unknown_never_not_theirs():
    found = sd.managed_alone("alice@example.com", [FIN, LEG], [_acl(FINANCE, "carol@example.com")], PEOPLE)
    assert found.at_risk == () and found.unread == (LEG,)
    found = sd.managed_alone("alice@example.com", [FIN], [{"id": FINANCE}], PEOPLE)   # read, no member at all
    assert found.at_risk == () and found.unread == ()


def test_the_check_names_each_drive_they_manage_alone_and_links_it(client, gam_calls):  # noqa: F811
    page = client.get("/drives/orphans?email=alice@example.com").text
    text = _text(page)
    assert "alice@example.com is the only active manager of 2 shared drives." in text
    assert "Finance" in text and "Legal hold" in text and f'href="/drives?id={FINANCE}"' in page
    assert "isn't the only active manager" in _text(client.get("/drives/orphans?email=carol@example.com").text)
    assert "Old projects" in _text(client.get("/drives/orphans?email=bob@example.com").text)
    text = _text(client.get("/drives/orphans?email=a.anders@example.com").text)    # alice's alias: read as alice
    assert "alice@example.com is the only active manager of 2 shared drives." in text
    text = _text(client.get("/drives/orphans?email=nobody@example.com").text)
    assert "Couldn't check which shared drives" in text and "isn't the only active manager" not in text
    assert gam_writes(gam_calls()) == []


def test_a_check_that_couldnt_read_says_so_never_none(client, gam_state):  # noqa: F811
    (gam_state / "drive_token_silent").touch()
    text = _text(client.get("/drives/orphans?email=alice@example.com").text)
    assert "Couldn't check which shared drives alice@example.com manages alone." in text
    assert "isn't the only active manager" not in text
    (gam_state / "drive_token_silent").unlink()
    (gam_state / "acl_dropped").mkdir()
    (gam_state / "acl_dropped" / FINANCE).touch()     # GAM passes it over without a word
    text = _text(client.get("/drives/orphans?email=alice@example.com").text)
    assert "only active manager of 1 shared drive" in text and "Legal hold" in text
    assert "GAM didn't read the members of Finance" in text


def test_adding_a_manager_clears_the_warning(client, gam_state):  # noqa: F811
    _, token = _preview(client, action="add", email="carol@example.com", kind="user", role="organizer")
    _apply(client, token)
    text = _text(client.get("/drives/orphans?email=alice@example.com").text)
    assert "only active manager of 1 shared drive" in text and "Finance" not in text


def test_the_delete_and_close_out_run_the_check_and_its_link_opens_the_drive(client):  # noqa: F811
    confirm = client.post("/users/delete/confirm", data={"email": "alice@example.com"}).text
    assert 'hx-get="/drives/orphans?email=alice%40example.com"' in confirm
    # Each sits outside its form: inside, it inherited the form's hx-target (the warning landed in the wrong box) and
    # hx-disabled-elt (left htmx-request on it, so the page never settled).
    assert confirm.index('id="del-drives"') < confirm.index("<form")
    check = client.get("/lifecycle/closeout/check?user=carol@example.com").text
    assert check.index('id="closeout-drives"') < check.index('<form id="closeout-picks"')
    assert "/drives/orphans?email=carol%40example.com" in check
    assert f'hx-get="/drives/members?id={FINANCE}"' in client.get(f"/drives?id={FINANCE}").text
    assert "Reading the drive's members" not in client.get("/drives?id=0A x").text   # not a drive ID: nothing opened


# --- the Builder's "List a shared drive's files" ----------------------------------------------------------------------------

def test_the_file_list_is_read_as_a_member_with_no_owner_filter():
    assert GAMCommands.print_shared_drive_files("alice@example.com", FINANCE) == [
        "user", "alice@example.com", "print", "filelist", "select", "shareddriveid", FINANCE, "showownedby", "any",
        "fields", "id,name,mimeType,modifiedTime,lastModifyingUser,webViewLink", "formatjson"]
    for email, drive in (("alice", FINANCE), ("alice@example.com", "0A x"), ("alice@example.com", "")):
        with pytest.raises(ValueError):
            GAMCommands.print_shared_drive_files(email, drive)


def test_the_builder_lists_a_drives_files_for_a_member_and_googles_refusal_for_anyone_else(client, gam_calls):  # noqa: F811
    from gamgui.core.catalog.catalog import load_catalog   # noqa: PLC0415 — the curated entry, as the Builder reads it
    cmd = load_catalog().by_id("build.shared_drive_files")
    assert cmd and cmd.buildable and cmd.risk.name == "READ_ONLY"
    text = _text(client.post("/builder/run", data={"cid": "build.shared_drive_files", "email": "alice@example.com",
                                                    "drive_id": FINANCE}).text)
    assert "Budget 2027" in text and "Invoices" in text
    text = _text(client.post("/builder/run", data={"cid": "build.shared_drive_files", "email": "carol@example.com",
                                                    "drive_id": FINANCE}).text)
    assert "Budget 2027" not in text and "Shared drive not found" in text
    text = _text(client.post("/builder/run", data={"cid": "build.shared_drive_files", "email": "alice@example.com",
                                                    "drive_id": "0A x"}).text)
    assert "letters, digits" in text
    assert gam_writes(gam_calls()) == []


# --- a folder of mixed ownership into a shared drive (roadmap 4.8) ----------------------------------------------------------
MIXED = "1FOLDERmixed"   # mock: alice's; Plan and Draft 1 hers, Notes bob's (not a FINANCE member), Quote.pdf pat@partner.org's,
#                          Old notes bob's in the trash; a Drafts folder
MOVE, COPY = "build.move_folder_to_shared_drive", "build.copy_rest_of_folder_to_shared_drive"


def _item(name, owner, mime="application/pdf"):
    return {"id": f"1{name}", "name": name, "mimeType": mime, "owners": [{"emailAddress": owner}]}


def test_the_folder_is_named_by_id_and_neither_step_can_overwrite():
    assert GAMCommands.print_folder_files("alice@example.com", MIXED) == [
        "user", "alice@example.com", "print", "filelist", "select", f"id:{MIXED}", "showparent", "showownedby", "any",
        "excludetrashed", "fields", "id,name,mimeType,owners", "formatjson"]
    assert GAMCommands.move_folder_to_shared_drive("alice@example.com", MIXED, FINANCE) == [
        "user", "alice@example.com", "move", "drivefile", f"id:{MIXED}", "teamdriveparentid", FINANCE,
        "retainsourcefolders", "duplicatefolders", "merge", "duplicatefiles", "skip"]
    assert GAMCommands.copy_rest_of_folder_to_shared_drive("alice@example.com", MIXED, FINANCE) == [
        "user", "alice@example.com", "copy", "drivefile", f"id:{MIXED}", "teamdriveparentid", FINANCE, "recursive",
        "copysubfilesownedby", "others", "duplicatefolders", "merge", "duplicatefiles", "skip", "excludetrashed",
        "suppressnotselectedmessages"]
    # `root` would be the whole My Drive (a Drive API alias, even as `id:root`); an address list, a path or a query isn't one.
    for email, folder, drive in (("alice@example.com", "root", FINANCE), ("alice@example.com", "ROOT", FINANCE),
                                 ("alice@example.com", "rootid", FINANCE),
                                 ("alice@example.com", "appDataFolder", FINANCE), ("alice@example.com", "a/b", FINANCE),
                                 ("alice@example.com", "", FINANCE), ("alice@example.com", MIXED, "0A x"),
                                 ("alice@example.com,bob@example.com", MIXED, FINANCE)):
        for build in (GAMCommands.move_folder_to_shared_drive, GAMCommands.copy_rest_of_folder_to_shared_drive):
            with pytest.raises(ValueError):
                build(email, folder, drive)
    with pytest.raises(ValueError):
        GAMCommands.print_folder_files("alice@example.com", "root")


def test_the_preview_reads_the_person_folder_and_drive_off_the_argv_it_holds():
    for build in (GAMCommands.move_folder_to_shared_drive, GAMCommands.copy_rest_of_folder_to_shared_drive):
        assert sd.folder_move_of(build("alice@example.com", MIXED, FINANCE)) == ("alice@example.com", MIXED, FINANCE)
    assert sd.folder_move_of(GAMCommands.print_folder_files("alice@example.com", MIXED)) is None
    assert sd.folder_move_of(GAMCommands.remove_drive_member(FINANCE, PAT_ID)) is None


def test_the_count_splits_files_by_owner_and_counts_folders_apart():
    records = [_item("Top", "alice@example.com", sd.FOLDER), _item("Mine", "Alice@Example.com"), _item("Sub", "x@eu.example.com"), _item("Theirs", "bob@example.com"), _item("Sub", "alice@example.com",
               sd.FOLDER)] + [_item(f"Out{i}", "pat@partner.org") for i in range(7)]
    count = sd.count_folder(records, "alice@example.com", ("example.com",), "1Top")
    assert (count.mine, count.domain, count.outside, count.folders, count.files) == (1, 2, 7, 1, 10)   # the folder isn't counted
    assert count.outside_names == ("Out0", "Out1", "Out2", "Out3", "Out4")    # bounded; the rest are counted
    assert sd.count_folder(records[:1], "alice@example.com", ("example.com",), "1Top").files == 0   # read, and empty
    # A file's ID names that one file, which is counted.
    assert sd.count_folder([_item("Solo", "pat@partner.org")], "alice@example.com", ("example.com",), "1Solo").outside == 1


def test_a_count_without_the_folders_own_row_is_unknown_never_empty():
    # GAM exits 60 for an empty folder and for one it couldn't find alike, so only the folder's own row (showparent) says
    # the folder was read.
    for records in ([], [_item("Other", "alice@example.com")]):
        with pytest.raises(sd.Incomplete):
            sd.count_folder(records, "alice@example.com", ("example.com",), "1Top")


@pytest.mark.parametrize("record", [{"id": "1x", "name": "x", "mimeType": "application/pdf"},           # no owner
                                    {"id": "1x", "name": "x", "mimeType": "application/pdf", "owners": []},
                                    {"id": "1x", "name": "x", "mimeType": "application/pdf", "owners": [{}]},
                                    {"name": "x", "mimeType": "application/pdf"},                       # no ID
                                    {"id": "1x", "name": "x"}])                                         # no kind
def test_an_item_that_cant_be_placed_makes_the_count_unknown_never_a_guess(record):
    with pytest.raises(sd.Incomplete):
        sd.count_folder([_item("Top", "alice@example.com", sd.FOLDER), record], "alice@example.com", ("example.com",), "1Top")


def test_only_a_manager_in_their_own_name_counts():
    members = [_m("1", "organizer", "alice@example.com"), _m("2", "organizer", "team@example.com", kind="group"),
               _m("3", "writer", "pat@partner.org"), _m("4", "organizer", "gone@example.com", deleted=True)]
    assert sd.manages_directly("Alice@example.com", members)
    assert not sd.manages_directly("team@example.com", members)   # a group: GAM asks for the person's own permission
    assert not sd.manages_directly("pat@partner.org", members)
    assert not sd.manages_directly("gone@example.com", members)


def test_the_move_preview_counts_by_owner_says_what_cant_be_undone_and_asks_for_confirm(client, gam_calls):  # noqa: F811
    from gamgui.core.catalog.catalog import load_catalog   # noqa: PLC0415 — the curated entries, as the Builder reads them
    catalog = load_catalog()
    assert catalog.by_id(MOVE).risk.name == "DESTRUCTIVE" and catalog.by_id(COPY).risk.name == "LOW"
    page = client.post("/builder/preview", data={"cid": MOVE, "email": "alice@example.com", "folder_id": MIXED,
                                                 "drive_id": FINANCE}).text
    text = _text(page)
    assert f"gam user alice@example.com move drivefile id:{MIXED} teamdriveparentid {FINANCE}" in text
    assert f"Folder {MIXED} holds 4 files in 1 folder below it" in text
    assert "2 alice@example.com owns: the move takes them into the drive." in text
    assert "1 someone else in the domain owns: Google moves it only if alice@example.com may and the owner is a member" in text
    assert "1 owned outside example.com" in text and "(Quote.pdf)" in text and "Old notes" not in text   # trash left out
    assert "no dry run" in text and "can't be undone" in text
    assert "Confirm &amp; run" in page and '"preview": "' in page
    assert gam_writes(gam_calls()) == []


def test_a_person_who_isnt_a_manager_of_the_drive_is_refused_at_the_preview(client):  # noqa: F811
    page = client.post("/builder/preview", data={"cid": MOVE, "email": "alice@example.com", "folder_id": MIXED,
                                                 "drive_id": OLD}).text   # bob alone manages OLD
    assert "isn&#39;t a Manager of that shared drive" in page and '"preview": "' not in page
    assert "Confirm &amp; run" not in page


def test_a_count_that_failed_is_unknown_never_an_empty_folder(client):  # noqa: F811
    # bob manages OLD, but Google shows him no folder by that ID: the count is unknown, and GAM's own refusal still stands.
    text = _text(client.post("/builder/preview", data={"cid": MOVE, "email": "bob@example.com", "folder_id": MIXED,
                                                       "drive_id": OLD}).text)
    assert f"Couldn't count what folder {MIXED} holds" in text and "is unknown" in text
    assert "holds no files" not in text
    text = _text(client.post("/builder/preview", data={"cid": MOVE, "email": "alice@example.com", "folder_id": "1FOLDERempty",
                                                       "drive_id": FINANCE}).text)
    assert "Folder 1FOLDERempty holds no files." in text


def test_the_two_steps_in_a_sequence_move_what_google_allows_then_copy_the_rest(client, gam_state, gam_calls):  # noqa: F811
    from .helpers import wait_for_job   # noqa: PLC0415
    from .test_builder import _seq_preview   # noqa: PLC0415
    slots = {"email": "alice@example.com", "folder_id": MIXED, "drive_id": FINANCE}
    client.post("/builder/sequence/add", data={"cid": MOVE, **slots})
    client.post("/builder/sequence/add", data={"cid": COPY, **slots})
    page, token = _seq_preview(client)
    assert "1 owned outside example.com" in _text(page) and token
    run = client.post("/builder/sequence/run", data={"confirmed": "1", "preview": token})
    job = client.app.state.gamgui.jobs[re.search(r"status\?job=([A-Za-z0-9_\-]+)", run.text).group(1)]
    wait_for_job(client, job)
    # Google refused bob's file (he isn't a member of the drive) and the one owned outside the domain, and the trashed one
    # can't move: the move reads as failed with alice's files moved, and the copy step copied the two refused files, not the
    # trashed one. What's left in the folder is those two originals and the folders GAM kept.
    assert job.applied == 1 and len(job.failed) == 1
    assert [c[2] for c in gam_writes(gam_calls())] == ["move", "copy"]
    assert sorted((gam_state / "folder_moved.tsv").read_text().split()) == ["1MIXdraft1", "1MIXplan"]
    assert sorted((gam_state / "folder_copied.tsv").read_text().split()) == ["1MIXnotes", "1MIXquote"]
    text = _text(client.post("/builder/preview", data={"cid": COPY, **slots}).text)
    assert f"Folder {MIXED} holds 2 files in 1 folder below it" in text and "(Quote.pdf)" in text


# --- from SwiftGamGui 4.8's review (2026-11-28) ------------------------------------------------------------------------

def test_an_alias_typed_for_the_person_is_refused_and_names_their_primary(client):  # noqa: F811
    # Google lists drive members and file owners by the primary: an alias once read as "not a Manager", and the person's own
    # files as someone else's. The preview holds the argv that runs, so it asks for the primary rather than rewriting it.
    page = client.post("/builder/preview", data={"cid": MOVE, "email": "a.anders@example.com", "folder_id": MIXED,
                                                 "drive_id": FINANCE}).text
    text = _text(page)
    assert "a.anders@example.com is an alias of alice@example.com" in text and '"preview": "' not in page
    assert "isn't a Manager" not in text and "Confirm &amp; run" not in page


def test_a_person_no_one_has_or_whose_account_cant_be_read_is_refused(client, monkeypatch):  # noqa: F811
    page = client.post("/builder/preview", data={"cid": MOVE, "email": "nobody@example.com", "folder_id": MIXED,
                                                 "drive_id": FINANCE}).text
    assert "No user has nobody@example.com" in _text(page) and '"preview": "' not in page

    async def unreadable(email):
        raise GAMError.from_run(1, "ERROR: backendError\n", ["info", "user", email])
    monkeypatch.setattr(client.app.state.gamgui.connector, "primary_address", unreadable)
    page = client.post("/builder/preview", data={"cid": MOVE, "email": "alice@example.com", "folder_id": MIXED,
                                                 "drive_id": FINANCE}).text
    assert "Couldn't read alice@example.com's account" in _text(page) and '"preview": "' not in page


@pytest.mark.parametrize("build", [GAMCommands.move_folder_to_shared_drive, GAMCommands.copy_rest_of_folder_to_shared_drive])
async def test_an_unknown_drive_is_gam_s_not_performed_before_any_file(runner, domain, build):
    # moveDriveFile and copyDriveFile resolve the target (_getDriveFileParentInfo) before fetching any file, and a drive the
    # person can't see is entityActionNotPerformedWarning, exit 51: whoever owns the folder, nothing is read.
    with pytest.raises(GAMError) as err:
        await runner.run_authenticated(domain, build("bob@example.com", MIXED, "0ANOSUCHDRIVEuk9PVA"), serialize=True)
    assert err.value.exit_code == 51 and "shareddriveparentid: 0ANOSUCHDRIVEuk9PVA" in err.value.stderr


def test_a_file_name_s_control_and_bidi_characters_are_dropped():
    out = sd.count_folder([
        {"id": MIXED, "mimeType": "application/vnd.google-apps.folder", "owners": [{"emailAddress": "alice@example.com"}]},
        {"id": "f1", "name": "Quo\u202ete\x00\n.pdf", "mimeType": "application/pdf", "owners": [{"emailAddress": "pat@partner.org"}]},
    ], "alice@example.com", ("example.com",), MIXED)
    assert out.outside_names == ("Quote.pdf",)
