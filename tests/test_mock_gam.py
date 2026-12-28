"""The mock `gam` must fail the way real GAM does — tripwires for the mock itself.

A mock more permissive than GAM converts a live break into a green test (CLAUDE.md, "the mock lies"):
its catch-all used to exit 0, so 23 writes with no handler, a `delete events` without `doit` and an
invalid calendar role all "succeeded". Every builder the app calls must be classified below, every
write must be accepted in exactly the shape the builder emits, and a malformed shape must fail.
"""

from __future__ import annotations

import pytest

from gamgui.core.gam.commands import CALENDAR_ACL_ROLES, GROUP_SETTINGS, GAMCommands as C, MessageId, ORG_TEXT_FIELDS, Organization, Phone
from gamgui.core.gam.errors import GAMError, GAMErrorKind
from gamgui.core.setup import DWD_SCOPES, SCOPES_NOT_AUTHORIZED_RC

CAL = "c_team@group.calendar.google.com"
DWD = [scope for scope, _ in DWD_SCOPES]

# Every write builder the app calls, with the options it can emit.
WRITES = {
    "block_device_user": [C.block_device_user("devices/0vmcarol01/deviceUsers/u1")],
    "delete_device_user": [C.delete_device_user("devices/0vmcarol01/deviceUsers/u1")],
    "create_user": [C.create_user("new@example.com", "New", "Hire", "Temp-Pa55w0rd", org_unit="/Staff",
                                  notify="alice@example.com"),
                    C.create_user("new@example.com", "New", "Hire", "Temp-Pa55w0rd", change_password=False)],
    "update_organization": [C.update_organization("alice@example.com", "Lead", "Sales"),
                            C.update_organization("alice@example.com", "", "Sales")],
    "set_suspended": [C.set_suspended("alice@example.com", True), C.set_suspended("alice@example.com", False)],
    "move_user_to_org_unit": [C.move_user_to_org_unit("/Sales", "alice@example.com")],
    "create_org_unit": [C.create_org_unit("/Sales/East"), C.create_org_unit("/Sales/East", "The east team")],
    "rename_org_unit": [C.rename_org_unit("/Sales/West", "West Coast")],
    "delete_org_unit": [C.delete_org_unit("/Sales/West")],
    "add_license": [C.add_license("alice@example.com", "Google-Vault", "Google-Vault-Former-Employee")],
    "swap_license": [C.swap_license("alice@example.com", "Google-Apps", "1010020028", "1010020025")],
    "remove_license": [C.remove_license("bob@example.com", "Google-Vault", "Google-Vault-Former-Employee")],
    "reset_password": [C.reset_password("alice@example.com")],
    "set_password": [C.set_password("alice@example.com", "Xk7m-Qp9r-2Tzv")],
    "clear_recovery": [C.clear_recovery("alice@example.com")],
    "trash_message": [C.trash_message("alice@example.com", MessageId("CAPh1sh+Notice=0001@mail.example.com"), 1)],
    "trash_messages": [C.trash_messages("alice@example.com", ["19a0c0ffee000002"])],
    "hide_from_directory": [C.hide_from_directory("alice@example.com")],
    "imap_off": [C.imap_off("alice@example.com")],
    "pop_off": [C.pop_off("alice@example.com")],
    "transfer_calendar_ownership": [C.transfer_calendar_ownership(["c_ops@group.calendar.google.com"], "alice@example.com")],
    "delete_filters": [C.delete_filters("carol@example.com", ["ANe1Bmj001"])],
    "delete_send_as": [C.delete_send_as("carol@example.com", "billing.desk@example.net")],
    "delete_messages": [C.delete_messages("carol@example.com", ["19a0c0ffee000011"])],
    "update_phones": [C.update_phones("alice@example.com", [Phone("work", "", "+1 555 0100", True)]),
                      C.update_phones("alice@example.com", [])],
    "update_profile": [C.update_profile("alice@example.com", [Organization(tuple((k, f"{k} value") for k in ORG_TEXT_FIELDS), "work",
                                                                         full_time_equivalent=100000, primary=True),
                                                            Organization((("name", "Board"),), custom_type="volunteer")],
                                        [Phone("work", "", "+1 555 0100", True)]),
                       C.update_profile("alice@example.com", None, [Phone("work", "", "+1 555 0100", True)])],
    "signout_user": [C.signout_user("alice@example.com")],
    "deprovision_user": [C.deprovision_user("alice@example.com")],
    "delete_user": [C.delete_user("alice@example.com")],
    "undelete_user": [C.undelete_user("alice@example.com")],
    "add_calendar_acl": [C.add_calendar_acl("alice@example.com", "bob@example.com"),
                         C.add_calendar_acl("alice@example.com", "group:sales@example.com", role="writer")]
                        + [C.add_calendar_acl("alice@example.com", "bob@example.com", role=r)
                           for r in CALENDAR_ACL_ROLES],
    "delete_calendar_acl": [C.delete_calendar_acl("alice@example.com", "user:bob@example.com")],
    "add_calendar_acl_cal": [C.add_calendar_acl_cal(CAL, "bob@example.com"),
                             C.add_calendar_acl_cal(CAL, "domain", role="freebusyreader", send_notifications=True)]
                            + [C.add_calendar_acl_cal(CAL, "bob@example.com", role=r) for r in CALENDAR_ACL_ROLES],
    "delete_calendar_acl_cal": [C.delete_calendar_acl_cal(CAL, "user:bob@example.com")],
    "subscribe_calendar": [C.subscribe_calendar("bob@example.com", CAL),
                           C.subscribe_calendar("bob@example.com", CAL, selected=False)],
    "remove_calendar": [C.remove_calendar("alice@example.com", CAL)],
    "delete_event": [C.delete_event(CAL, "evt-1")],
    # A leaver suspended first (SWEEPCLEAN): an active one ends exit 50 on their own calendar (a test below).
    "remove_all_calendar_acls": [C.remove_all_calendar_acls("SWEEPCLEAN-leaver@example.com")],
    "add_calendar_event": [C.add_calendar_event("alice@example.com", "Confirm", "2026-07-23", "2026-07-24"),
                           C.add_calendar_event("alice@example.com", "Confirm", "2026-07-23", "2026-07-24",
                                                description="d", attendee="it@example.com")],
    "create_datatransfer": [C.create_datatransfer("carol@example.com", "drive,calendar", "alice@example.com")]
                           + [C.create_datatransfer("carol@example.com", "drive,calendar", "alice@example.com", privacy=p)
                              for p in C.TRANSFER_PRIVACY],
    "create_tasklist": [C.create_tasklist("alice@example.com", "Onboard Ada")],
    "create_task": [C.create_task("alice@example.com", "MockTasklist_abc123", "Order a laptop", notes="n")],
    "send_email": [C.send_email("new@example.com", "Welcome", "<p>Hi</p>"),
                   C.send_email("new@example.com", "Welcome", "Hi", html=False)],
    "set_signature": [C.set_signature("alice@example.com", "Best,\nAlice"),
                      C.set_signature("alice@example.com", "", html=False)],
    "add_delegate": [C.add_delegate("carol@example.com", "alice@example.com")],
    "remove_delegate": [C.remove_delegate("alice@example.com", "assistant@example.com")],
    "set_vacation": [C.set_vacation("alice@example.com", "Away", "Back soon"),
                     C.set_vacation("alice@example.com", "Away", "Back", html=False, start="2026-07-01",
                                    end="2026-07-10", contacts_only=True, domain_only=True)],
    "vacation_off": [C.vacation_off("alice@example.com")],
    "add_forwarding_address": [C.add_forwarding_address("alice@example.com", "fwd@example.com")],
    "set_forward": [C.set_forward("alice@example.com", "fwd@example.com", a) for a in C.FORWARD_ACTIONS],
    "forward_off": [C.forward_off("alice@example.com")],
    "create_user_alias": [C.create_user_alias("a.anders@example.com", "alice@example.com")],
    "delete_alias": [C.delete_alias("a.anders@example.com")],
    "create_group": [C.create_group("new-team@example.com"),
                     C.create_group("new-team@example.com", "New team", "What it is for")],
    "add_group_member": [C.add_group_member("sales@example.com", "carol@example.com", r)
                         for r in ("member", "manager", "owner")],
    "remove_group_member": [C.remove_group_member("sales@example.com", "carol@example.com")],
    "update_group_settings": [C.update_group_settings("sales@example.com", {"whocanjoin": "invited_can_join"}),
                              C.update_group_settings("sales@example.com", {k: v[1][0] for k, v in GROUP_SETTINGS.items()})],
    "delete_admin_role": [C.delete_admin_role("9170001")],
    "set_archived": [C.set_archived("alice@example.com")],
    "move_alias": [C.move_alias("a.anders@example.com", "bob@example.com")],
    "add_drive_member": [C.add_drive_member("0AFINANCEuk9PVA", k, "carol@example.com", r)
                         for k in ("user", "group") for r in ("organizer", "fileorganizer", "writer", "commenter", "reader")],
    "set_drive_member_role": [C.set_drive_member_role("0AFINANCEuk9PVA", "07001", "reader")],
    "remove_drive_member": [C.remove_drive_member("0AFINANCEuk9PVA", "07001")],
    # Roadmap 4.8: a folder alice owns that holds only her files, so both run clean (the mixed folder's exits are tested
    # in test_shared_drives.py).
    "move_folder_to_shared_drive": [C.move_folder_to_shared_drive("alice@example.com", "1FOLDERours", "0AFINANCEuk9PVA")],
    "copy_rest_of_folder_to_shared_drive": [
        C.copy_rest_of_folder_to_shared_drive("alice@example.com", "1FOLDERours", "0AFINANCEuk9PVA")],
    # The closed list of writes (roadmap 5.1); their refusals are tested in test_closed_list_writes.py.
    "rename_user": [C.rename_user("bob@example.com", "robert@example.com")],
    "delete_group": [C.delete_group("sales@example.com")],
    "create_admin": [C.create_admin("bob@example.com", "_HELP_DESK_ADMIN_ROLE"),
                     C.create_admin("it@example.com", "_GROUPS_ADMIN_ROLE", "/Sales")],
    "create_shared_drive": [C.create_shared_drive("alice@example.com", "Finance 2027")],
    "rename_shared_drive": [C.rename_shared_drive("0AFINANCEuk9PVA", "Finance (closed)")],
}

# Reads stay canned, but each one the app issues must still have a handler. The per-user ones answer
# for their target (tests/test_gam_connector.py::test_a_per_user_read_asks_gam_about_that_user).
READS = {
    "version": [C.version()],
    "check_svcacct": [C.check_svcacct("admin@example.com", DWD)],
    "print_users": [C.print_users(), C.print_users(query="isSuspended=false")],
    "print_cros": [C.print_cros("status:ACTIVE")],
    "print_filelist": [C.print_filelist("alice@example.com", "name contains 'x'")],
    "print_shared_drive_files": [C.print_shared_drive_files("alice@example.com", "0AFINANCEuk9PVA")],
    "report_users": [C.report_users("2026-06-16", ["accounts:used_quota_in_mb"])],
    "print_licenses": [C.print_licenses()],
    "print_tokens_of": [C.print_tokens_of(["alice@example.com", "bob@example.com"])],
    "print_all_admins": [C.print_all_admins()],
    "print_shared_drives": [C.print_shared_drives()],
    "print_shared_drive_acls": [C.print_shared_drive_acls()],
    "print_user_tokens": [C.print_user_tokens("carol@example.com")],
    "print_script_projects": [C.print_script_projects("carol@example.com")],
    "print_owned_calendars": [C.print_owned_calendars("carol@example.com")],
    "print_filters": [C.print_filters("carol@example.com")],
    "print_forward": [C.print_forward("carol@example.com")],
    "report_activity": [C.report_activity("login", ["carol@example.com"], 72)],
    "print_send_as": [C.print_send_as("carol@example.com")],
    "print_admins": [C.print_admins("alice@example.com")],
    "list_drafts": [C.list_drafts("carol@example.com", 5000)],
    "search_scheduled": [C.search_scheduled("carol@example.com", 500)],
    "print_vault_holds": [C.print_vault_holds("carol@example.com")],
    "print_chrome_profiles": [C.print_chrome_profiles("carol@example.com")],
    "print_mobile_devices": [C.print_mobile_devices("carol@example.com")],
    "print_devices": [C.print_devices("carol@example.com")],
    "info_user": [C.info_user("alice@example.com")],
    "print_calendar_acls": [C.print_calendar_acls("alice@example.com")],
    "print_resources": [C.print_resources()],
    "print_user_calendars": [C.print_user_calendars("alice@example.com")],
    "print_calendar_acls_cal": [C.print_calendar_acls_cal(CAL)],
    "print_calendar_data_owner": [C.print_calendar_data_owner(CAL)],
    "print_events": [C.print_events(CAL, query="standup")],
    "get_event": [C.get_event(CAL, "evt-allhands")],
    "print_datatransfers": [C.print_datatransfers("carol@example.com")],
    "show_signature": [C.show_signature("alice@example.com")],
    "print_org_units": [C.print_org_units()],
    "info_group_settings": [C.info_group_settings("sales@example.com")],
    "print_drive_members": [C.print_drive_members("0AFINANCEuk9PVA")],
    "print_signature": [C.print_signature("alice@example.com")],
    "print_delegates": [C.print_delegates("alice@example.com")],
    "print_forwarding_addresses": [C.print_forwarding_addresses("alice@example.com")],
    "search_messages": [C.search_messages("alice@example.com", "from:x")],
    "show_vacation": [C.show_vacation("alice@example.com")],
    "print_groups": [C.print_groups()],
    "print_domains": [C.print_domains()],
    "print_group_members": [C.print_group_members("sales@example.com")],
    "print_groups_member": [C.print_groups_member("alice@example.com")],
    "print_courses": [C.print_courses(teacher="alice@example.com", states=["active", "provisioned"]),
                      C.print_courses(course_ids=["500000000002"]),
                      C.print_courses(states=["active", "provisioned", "archived"], aliases=True)],
    "print_all_course_participants": [C.print_all_course_participants(["active", "provisioned", "archived"])],
    "print_course_participants": [C.print_course_participants("500000000002")],
}

# Not a command: the `todrive` argv suffix a Builder read's export appends (export_to_sheet).
NOT_A_COMMAND = {"todrive_args"}


# Reads whose exit code isn't their answer: an `all users` run's is the last user's (`GAMRunner.run_any_exit`).
ANY_EXIT_READS = {
    "find_message_copies": [C.find_message_copies(MessageId("CAPh1sh+Notice=0001@mail.example.com"))],
    "find_spam_copies": [C.find_spam_copies(MessageId("CAPh1sh+Notice=0001@mail.example.com"))],
    # Reports' mail review (roadmap 3.2): every active account, each announced on stderr; the last warning's code stands.
    # Roadmap 4.8: a folder's items by owner, whose 60 is an empty folder.
    "print_folder_files": [C.print_folder_files("alice@example.com", "1FOLDERmixed")],
}


# Commands whose data goes on standard input (roadmap 5.4): each with what the app feeds it.
STDIN_COMMANDS = {
    "set_signatures_csv": (C.set_signatures_csv(), 'User,signature\n"alice@example.com","<b>A</b>"\n'),
    "print_signatures_from_stdin": (C.print_signatures_from_stdin(), "alice@example.com\ncarol@example.com\n"),
    # The parallel mail review (docs/scale.md): the active people, a `primaryEmail` column.
    "parallel_print_forward": (C.parallel_print_forward(), "primaryEmail\nalice@example.com\ncarol@example.com\n"),
    "parallel_print_delegates": (C.parallel_print_delegates(), "primaryEmail\nalice@example.com\ncarol@example.com\n"),
    "parallel_print_tokens": (C.parallel_print_tokens(), "primaryEmail\nalice@example.com\ncarol@example.com\n"),
    "parallel_print_calendars": (C.parallel_print_calendars(), "primaryEmail\nalice@example.com\ncarol@example.com\n"),
}


def test_every_builder_is_classified():
    # A new builder must land in WRITES (and get a strict mock handler) or READS before it ships.
    builders = {name for name, v in vars(C).items() if isinstance(v, staticmethod)}
    assert builders - set(WRITES) - set(READS) - set(ANY_EXIT_READS) - set(STDIN_COMMANDS) - NOT_A_COMMAND == set()


async def test_mock_loops_over_what_the_app_feeds_on_stdin(runner, domain):
    argv, rows = STDIN_COMMANDS["set_signatures_csv"]
    out = await runner.run_authenticated(domain, argv, serialize=True, stdin=rows)
    assert "User: alice@example.com, Signature: alice@example.com, Set" in out
    argv, emails = STDIN_COMMANDS["print_signatures_from_stdin"]
    res = await runner.run_any_exit(domain, argv, stdin=emails)
    assert res.returncode == 0 and "Getting Signatures for carol@example.com (2/2)" in res.stderr
    assert res.stdout.splitlines()[0].startswith("User,") and len(res.stdout.splitlines()) == 3


@pytest.mark.parametrize("argv,stdin,needle", [
    (C.set_signatures_csv(), 'User,body\nalice@example.com,x\n', 'Header "signature" not found'),   # GAM's csvFieldErrorExit
    # The order #193 shipped: openCSVFileReader checks each option once, in its own order, so `noescapechar` after
    # `quotechar` is left over and `gam` is refused (failure-log 2026-11-27).
    (["csv", "-", "columndelimiter", ",", "quotechar", '"', "noescapechar", "true", "gam", "user", "~User", "signature",
      "~signature", "html"], "User,signature\n", "Invalid choice (noescapechar): Expected <gam>"),
    (["csv", "-", "noescapechar", "true", "columndelimiter", ",", "gam", "user", "~User", "signature", "~signature",
      "html"], "User,signature\n", "Invalid choice (columndelimiter): Expected <gam>"),
    (["csv", "-", "gam", "user", "~User", "print", "signature"], "User\n", "isn't modelled"),
    (["file", "-", "print", "signature", "compact"], "alice@example.com\n", "isn't modelled"),
])
@pytest.mark.hand_built_argv   # malformed on purpose
async def test_mock_refuses_a_stdin_loop_it_doesn_t_model(runner, domain, argv, stdin, needle):
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, argv, serialize=True, stdin=stdin)
    assert needle in ei.value.stderr and ei.value.exit_code != 0


@pytest.mark.parametrize("argv", [a for cases in ANY_EXIT_READS.values() for a in cases], ids=lambda a: " ".join(a)[:60])
async def test_mock_answers_each_any_exit_read_on_stderr_or_stdout(runner, domain, argv):
    res = await runner.run_any_exit(domain, argv)
    assert res.returncode in (0, 50, 51, 60, 73) and "alice@example.com" in res.stderr + res.stdout


def test_every_builder_has_a_caller_in_the_app():
    # A builder nothing calls is argv no flow reviews or runs, yet the contract and the mock vouch for
    # it; six once sat here (plan Q11), one in two grammar forms at once. Build it when a flow needs it.
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "gamgui"
    src = "\n".join(p.read_text() for p in root.rglob("*.py") if p.name != "commands.py")
    builders = {name for name, v in vars(C).items() if isinstance(v, staticmethod)}
    assert {b for b in builders if not re.search(rf"\bGAMCommands\.{b}\b", src)} == set()


@pytest.mark.parametrize("argv", [a for cases in {**WRITES, **READS}.values() for a in cases],
                         ids=lambda a: " ".join(a)[:60])
async def test_mock_accepts_every_shape_the_app_emits(runner, domain, argv):
    await runner.run_authenticated(domain, argv, serialize=True)


async def test_mock_sweep_of_an_active_leaver_ends_on_their_own_calendar_as_live_gam_did(runner, domain):
    # Live, 2026-10-07 (GAM 7.48.14): `all users` includes the still-active leaver, so the sweep's last
    # word is GAM refusing to change their own primary calendar — exit 50, tolerated by the connector.
    with pytest.raises(GAMError) as err:
        await runner.run_authenticated(domain, C.remove_all_calendar_acls("carol@example.com"), serialize=True)
    assert err.value.exit_code == 50 and err.value.kind == GAMErrorKind.OWN_ACL
    assert ("Calendar: carol@example.com, Calendar ACL: (Scope: user:carol@example.com), "
            "Delete Failed: Cannot change your own access level.") in err.value.stderr


@pytest.mark.hand_built_argv   # partial `vacation` shapes (set_vacation names every field) to seed the merge
async def test_mock_vacation_merges_like_gam(runner, domain, gam_state):
    # GAM's setVacation updates only the fields the command names; a stateless mock (or one that
    # replaced the settings) would hide a leftover "domain only" or end date behind a green test.
    await runner.run_authenticated(domain, ["user", "a@example.com", "vacation", "on", "domainonly", "true",
                                            "end", "2025-08-15"], serialize=True)
    await runner.run_authenticated(domain, ["user", "a@example.com", "vacation", "on", "subject", "S"],
                                   serialize=True)
    shown = await runner.run_authenticated(domain, C.show_vacation("a@example.com"))
    assert "Domain Only: True" in shown and "End Date: 2025-08-15" in shown and "Subject: S" in shown
    await runner.run_authenticated(domain, ["user", "a@example.com", "vacation", "on", "domainonly", "false",
                                            "end", "NotSpecified"], serialize=True)
    shown = await runner.run_authenticated(domain, C.show_vacation("a@example.com"))
    assert "Domain Only: False" in shown and "End Date: NotSpecified" in shown


@pytest.mark.parametrize("argv,needle", [
    # Without doit GAM only reports what it would delete — "Event deleted." would be a lie.
    (["calendars", CAL, "delete", "events", "eventid", "evt-1", "sendupdates", "none"], "Use doit"),
    # The builders refuse a bad role now (ValueError); the mock must still reject one GAM would.
    (["user", "alice@example.com", "add", "calendaracls", "primary", "admin", "bob@example.com"],
     "Invalid choice (admin)"),
    (["calendars", CAL, "add", "calendaracls", "viewer", "bob@example.com"], "Invalid choice (viewer)"),
    (["user", "alice@example.com", "signature"], "Missing argument"),
    (["user", "alice@example.com", "add", "delegate"], "Missing argument"),
    (C.set_vacation("alice@example.com", "Away", "Back", start="July 1"), "Invalid date"),
    (["update", "user", "alice@example.com", "organization", "title", "T"], "Missing argument"),
    (["update", "group", "sales@example.com", "add", "admin", "carol@example.com"], "Invalid argument"),
    (["create", "datatransfer", "carol@example.com", "drive,mail", "alice@example.com"], "Invalid choice (mail)"),
    # A privacy level is a Drive parameter: GAM (_assignAppParameter) refuses it when no listed app takes it.
    (["create", "datatransfer", "carol@example.com", "calendar", "alice@example.com", "all"],
     "No data transfer application for key PRIVACY_LEVEL"),
    (["user", "alice@example.com", "forward", "on", "bounce", "fwd@example.com"], "Invalid choice (bounce)"),
    (["user", "alice@example.com", "signout", "now"], "Invalid argument"),
    (["user", "alice@example.com", "deprovision", "signout", "now"], "Invalid argument"),
    (["delete", "calendars", CAL], "mock: unhandled argv"),       # the catch-all fails now
    (["user", "alice@example.com", "delete", "calendars", CAL], "mock: unhandled argv"),
    # The per-user reads take only what the grammar gives them (formatjson is the classic trap).
    (["user", "alice@example.com", "print", "delegates", "formatjson"], "Invalid argument"),
    (["user", "alice@example.com", "show", "signature", "formatjson"], "Invalid argument"),
    (["user", "alice@example.com", "show", "vacation", "formatjson"], "Invalid argument"),
    (["print", "groups", "member", "alice@example.com", "bogus"], "Invalid argument"),
    (["user", "alice@example.com", "print", "calendaracls", "primary", "formatjson", "x"], "Invalid argument"),
    # `todrive <ToDriveAttribute>*`: only on a print/report read, and only in the shape the Builder emits.
    (["user", "alice@example.com", "show", "vacation", "todrive"], "Invalid argument"),
    (C.info_user("alice@example.com") + ["todrive"], "Invalid argument: todrive"),
    (C.check_svcacct("admin@example.com", DWD) + ["todrive", "tduser", "boss@example.com"],
     "Invalid argument: todrive"),
    # admin.directory.* are client-access (admin-token) scopes: GAM refuses them as service-account ones.
    (C.check_svcacct("admin@example.com", ["https://www.googleapis.com/auth/admin.directory.user"]),
     "Invalid choice (https://www.googleapis.com/auth/admin.directory.user)"),
    (["user", "admin@example.com", "check", "serviceaccount", "scopes"], "Missing argument"),
    (["user", "admin@example.com", "check", "serviceaccount", "scopes", ""], "Empty argument"),
    (C.print_delegates("alice@example.com") + ["todrive", "tdshare", "x@example.com", "writer"], "Invalid argument"),
    # Since plan F4 the Builder never names another Drive (tduser) and always passes tdnobrowser true tdnoemail true.
    (C.print_delegates("alice@example.com") + ["todrive", "tduser", "boss@example.com"], "Invalid argument: tduser"),
    (C.print_delegates("alice@example.com") + ["todrive"], "Invalid argument: todrive"),
    (C.print_users() + ["todrive", "tdtitle"], "Missing argument"),
    (C.print_users() + C.todrive_args("T") + ["extra"], "Invalid argument: extra"),
    (C.print_users() + ["todrive", "tdtitle", "T", "tdnobrowser", "false", "tdnoemail", "true"], "Invalid argument: false"),
    (C.print_users() + ["todrive", "tdnobrowser", "true", "tdnoemail"], "Invalid argument: tdnoemail"),
    (C.print_users() + ["todrive", "tdtitle", "T", "tduser", "boss@example.com"], "Invalid argument: tduser"),
])
@pytest.mark.hand_built_argv   # malformed on purpose: the grammar sweep would (rightly) refuse every one
async def test_mock_rejects_a_malformed_shape(runner, domain, argv, needle):
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, argv, serialize=True)
    assert needle in ei.value.stderr
    assert ei.value.exit_code != 0


@pytest.mark.parametrize("argv", [
    C.delete_user("missing@example.com"),
    C.update_organization("nonexistent@example.com", "T", "D"),
    C.remove_group_member("missing-group@example.com", "carol@example.com"),
    C.remove_delegate("alice@example.com", "missing@example.com"),
    C.delete_event(CAL, "missing-evt"),
    C.info_user("nobody@example.com"),        # info user is keyed on the address, not "always Alice"
    # So are the per-user Gmail/Calendar reads: GAM can't get a token for an address that isn't a user.
    C.print_delegates("nobody@example.com"),
    C.show_signature("nobody@example.com"),
    C.show_vacation("nobody@example.com"),
    C.print_calendar_acls("nobody@example.com"),
])
async def test_mock_reports_a_missing_entity_as_not_found(runner, domain, argv):
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, argv)
    assert ei.value.kind is GAMErrorKind.NOT_FOUND


async def test_info_user_is_keyed_on_the_address(connector):
    assert (await connector.get_user("carol@example.com")).given_name == "Carol"
    assert (await connector.get_user("bob@example.com")).suspended is True


async def test_mock_refuses_a_call_without_materialized_credentials(runner, tmp_path):
    # A GAMCFGDIR with no credentials in it (as `version` gets): an authenticated command there must
    # fail like GAM with no oauth2service.json, not answer from fixtures.
    bare = tmp_path / "bare"
    bare.mkdir()
    res = await runner._exec(C.print_users(), bare, 15)
    assert res.returncode != 0 and "oauth2service.json" in res.stderr
    assert (await runner._exec(C.version(), bare, 15)).returncode == 0   # needs no credentials


async def test_argv_recorder_sees_exactly_what_ran(runner, domain, gam_calls):
    tricky = "Best,\nAlice <a href='x'>  two  spaces</a>"
    await runner.run_authenticated(domain, C.set_signature("alice@example.com", tricky), serialize=True)
    assert gam_calls() == [["user", "alice@example.com", "signature", tricky, "html"]]


async def test_mock_fails_a_per_user_read_of_an_unknown_address_as_gam_does(runner, domain):
    # GAM 7.48.11, read from the vendored build: the token request for an address that isn't a user
    # fails and is reported against it (handleOAuthTokenError → entityActionFailedWarning, exit 50);
    # `print groups member` gets the Directory API's "Invalid Input: memberKey" (invalidMember →
    # entityActionFailedExit). Real wording approximate — not captured from a tenant.
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.show_vacation("nobody@example.com"))
    assert ei.value.exit_code == 50
    assert "User: nobody@example.com, User:, Show Failed: invalid_grant: Invalid email or User ID" in ei.value.stderr
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.print_groups_member("nobody@example.com"))
    assert ei.value.exit_code == 50 and "Invalid Input: memberKey" in ei.value.stderr


@pytest.mark.parametrize("todrive", [C.todrive_args(), C.todrive_args("example.com - Delegates"), C.todrive_args(title="")],
                         ids=lambda a: " ".join(a))
@pytest.mark.parametrize("read", [C.print_delegates("alice@example.com"), C.print_users(), C.print_groups(),
                                  C.print_calendar_acls("alice@example.com")], ids=lambda a: " ".join(a[:4]))
async def test_mock_accepts_the_todrive_shapes_the_builder_emits(runner, domain, read, todrive):
    # GAM prints the new file's link instead of the read's CSV (writeCSVToDrive, plan F4; tests/test_sheet_export.py)
    assert (await runner.run_authenticated(domain, read + todrive)).startswith("Data uploaded to Drive File:\nhttps://")


@pytest.mark.parametrize("delegate", ["delegate-exists@example.com", "assistant@example.com"])
async def test_mock_refuses_a_delegate_that_already_exists(runner, domain, delegate):
    # GAM's processDelegates catches Gmail's alreadyExists and reports it against the pair
    # (entityActionFailedWarning, ACTION_FAILED_RC), read from the vendored build. *exists* is the
    # mock's trigger; a delegate the user already has (the `print delegates` data) fails the same way.
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.add_delegate("alice@example.com", delegate), serialize=True)
    assert ei.value.exit_code == 50
    assert f"User: alice@example.com, Delegate: {delegate}, Add Failed: Delegate already exists." in ei.value.stderr


async def test_mock_delegates_persist_like_gmail_with_state(connector, gam_state):
    # With GAM_MOCK_STATE the mock keeps each user's delegates the way Gmail does: an add shows in the
    # next `print delegates`, a second add of the same address fails, and a removal really removes it.
    alice = "alice@example.com"
    assert (await connector.add_delegate(alice, "carol@example.com")).ok
    assert await connector.list_delegates(alice) == ["assistant@example.com", "backup@example.com", "carol@example.com"]
    again = await connector.add_delegate(alice, "Carol@Example.com")
    assert not again.ok and "already exists" in again.detail
    assert (await connector.remove_delegate(alice, "assistant@example.com")).ok
    assert await connector.list_delegates(alice) == ["backup@example.com", "carol@example.com"]
    assert (await connector.add_delegate(alice, "assistant@example.com")).ok


async def test_mock_check_serviceaccount_reports_the_scopes_asked_as_gam_does(runner, domain):
    # It listed admin.directory.user/group as delegation PASS lines — client-access scopes in GAM, which
    # `check serviceaccount` never checks. GAM (checkServiceAccount, vendored 7.48.11) prints each scope
    # asked, lowercased and sorted, as "  {scope:73} PASS (j/n)".
    out = await runner.run_authenticated(domain, C.check_svcacct("admin@example.com", [s.upper() for s in DWD]))
    rows = [line.split() for line in out.splitlines() if line.startswith("  https://")]
    assert [r[0] for r in rows] == sorted(DWD)
    assert [r[1:] for r in rows] == [["PASS", f"({j}/{len(DWD)})"] for j in range(1, len(DWD) + 1)]
    assert "admin.directory" not in out and "All scopes PASSED!" in out


@pytest.mark.hand_built_argv   # the bare form: the app never sends it now, but GAM accepts it
async def test_mock_bare_check_serviceaccount_fails_on_gams_larger_default_set(runner, domain):
    # A bare check asks about GAM's own default scopes; the simulated tenant authorized only DWD_SCOPES,
    # so GAM prints FAIL for the rest, the Admin-console link, and exits SCOPES_NOT_AUTHORIZED_RC.
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, ["user", "admin@example.com", "check", "serviceaccount"])
    assert ei.value.exit_code == SCOPES_NOT_AUTHORIZED_RC
    # GAM prints the whole answer on stdout (printLine), not stderr — the error must carry it.
    assert "https://www.googleapis.com/auth/keep" in ei.value.stdout and " FAIL (" in ei.value.stdout
    assert "Some scopes FAILED or should be DISABLED!" in ei.value.stdout and ei.value.stderr == ""


# The simulated tenant behind a `*partialdwd*` admin authorized all of DWD_SCOPES but these two.
PARTIAL_MISSING = ["https://www.googleapis.com/auth/gmail.settings.sharing", "https://www.googleapis.com/auth/tasks"]


async def test_mock_check_serviceaccount_fails_a_scope_the_tenant_did_not_authorize(runner, domain):
    # What the vendored 7.48.11 checkServiceAccount does when a scope asked for fails: every row still
    # prints ("  {scope:73} FAIL (j/n)"), then authorizeScopes(SCOPE_AUTHORIZATION_FAILED) prints the
    # short link and the admin.google.com link — whose clientScopeToAdd is the scopes checked plus
    # userinfo.email, sorted — all on stdout, and GAM exits SCOPES_NOT_AUTHORIZED_RC.
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.check_svcacct("partialdwd@example.com", DWD))
    err = ei.value
    assert err.exit_code == SCOPES_NOT_AUTHORIZED_RC and err.stderr == ""
    rows = {line.split()[0]: line.split()[1] for line in err.stdout.splitlines() if line.startswith("  https://")}
    assert sorted(rows) == sorted(DWD)
    assert sorted(s for s, st in rows.items() if st == "FAIL") == PARTIAL_MISSING
    lines = err.stdout.splitlines()
    at = lines.index("Some scopes FAILED or should be DISABLED!")
    assert lines[at + 1] == "To update authorization, please go to the following link in your browser:"
    assert lines[at + 2].startswith("https://gam-shortn.appspot.com/")
    long_url = lines[at + 3].strip()
    wanted = ",".join(sorted(DWD + ["https://www.googleapis.com/auth/userinfo.email"]))
    assert long_url.startswith(f"https://admin.google.com/ac/owl/domainwidedelegation?clientScopeToAdd={wanted}&")
    assert long_url.endswith("&overwriteClientId=true&authuser=partialdwd@example.com")


async def test_mock_fails_a_just_created_account_as_google_did_until_it_is_set_up(runner, domain, gam_state):
    # Captured live 2026-09-30: 1 s after `create user` a signature set failed with Google's token
    # refusal (exit 50), 7 s after it a calendar subscribe with "Service/App not enabled" (exit 73).
    (gam_state / "new_account_lag").write_text("2")
    await runner.run_authenticated(domain, C.create_user("new@example.com", "New", "Hire", "Temp-Pa55w0rd"),
                                   serialize=True)
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.set_signature("new@example.com", "<b>New</b>"), serialize=True)
    assert ei.value.exit_code == 50
    assert "User: new@example.com, User Set Failed: access_denied: Requested client not authorized" in ei.value.stderr
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.subscribe_calendar("new@example.com", CAL), serialize=True)
    assert ei.value.exit_code == 73 and ei.value.kind is GAMErrorKind.SERVICE_NOT_ENABLED
    # Set up now: the same calls go through, and an account the mock didn't just create never lagged.
    await runner.run_authenticated(domain, C.set_signature("new@example.com", "<b>New</b>"), serialize=True)
    await runner.run_authenticated(domain, C.subscribe_calendar("alice@example.com", CAL), serialize=True)


async def test_mock_refuses_a_new_account_when_no_license_is_left(runner, domain):
    with pytest.raises(GAMError) as ei:
        await runner.run_authenticated(domain, C.create_user("USERLIMIT@example.com", "New", "Hire", "Temp-Pa55w0rd"),
                                       serialize=True)
    assert ei.value.exit_code == 50 and ei.value.kind is GAMErrorKind.LICENSE_LIMIT
    assert "Create Failed: Domain user limit reached. Contact Support." in ei.value.stderr


async def test_a_csv_row_the_reader_refuses_runs_no_row(runner, domain, gam_state):
    # doCSV reads every row before it runs one; 7.57.04's CSVRowReader makes a row the csv module refuses (a cell past its
    # 131072-character field limit) FILE_ERROR_RC 6, so the row before it never ran either.
    stdin = "User,signature\nalice@example.com,first\nbob@example.com," + "x" * 131073 + "\n"
    res = await runner.run_any_exit(domain, C.set_signatures_csv(), stdin=stdin)
    assert res.returncode == 6 and "ERROR: field larger than field limit (131072)" in res.stderr
    assert not (gam_state / "signatures" / "alice@example.com").exists()
    await runner.run_authenticated(domain, C.set_signatures_csv(), serialize=True, stdin="User,signature\nalice@example.com,first\n")
    assert (gam_state / "signatures" / "alice@example.com").exists()   # where a run keeps it


@pytest.mark.hand_built_argv   # the bare `csv -` form on purpose: GAM accepts it with its default reader
async def test_without_noescapechar_gam_s_reader_eats_a_backslash(runner, domain, gam_state):
    # GAM's csv reader escapes with a backslash unless told noescapechar: the mock reads as GAM does, so leaving the option
    # out can't pass here and mangle a signature live.
    argv = ["csv", "-", "gam", "user", "~User", "signature", "~signature", "html"]
    await runner.run_authenticated(domain, argv, serialize=True, stdin='User,signature\n"alice@example.com","a\\\\b\\c"\n')
    assert (gam_state / "signatures" / "alice@example.com").read_text() == "a\\bc"
    await runner.run_authenticated(domain, C.set_signatures_csv(), serialize=True,
                                   stdin='User,signature\n"alice@example.com","a\\\\b\\c"\n')
    assert (gam_state / "signatures" / "alice@example.com").read_text() == "a\\\\b\\c"
