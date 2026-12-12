"""Catalog loader + the curated *buildable* overlay.

The shallow set (browse-only) comes from the vendored grammar via `parser.py`. The curated set
below is the only runnable surface: each command has typed slots and a `build` callable that returns
an injection-safe argv from a `GAMCommands` static method (never shell-spliced). Risk is authoritative
(it matches the connector's real `_run_write(... RiskLevel.X)`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import List, Tuple

from ..gam.commands import GAMCommands
from ..lifecycle import autoreply_html
from ..connectors.base import RiskLevel
from .describe import gloss
from .models import Catalog, CatalogCommand, CommandSlot, SlotKind
from .query_hints import (CROS_QUERY_HINTS, CROS_QUERY_NOTE, DRIVE_QUERY_HINTS, DRIVE_QUERY_NOTE,
                          USER_QUERY_HINTS, USER_QUERY_NOTE)
from .parser import parse_grammar
from .readbuilder import make_build, parse_read_template

_ROLE_MEMBER = "member"
GROUP_ROLES = [_ROLE_MEMBER, "manager", "owner"]
_SERVICE_DRIVE = "drive"
# A folder of mixed ownership into a shared drive (roadmap 4.8): the two steps, and the slots both take.
MOVE_FOLDER = "build.move_folder_to_shared_drive"
COPY_FOLDER_REST = "build.copy_rest_of_folder_to_shared_drive"
_FOLDER_SLOTS = [
    CommandSlot(key="email", label="The folder's owner (a Manager of the drive)", kind=SlotKind.TARGET_USER),
    CommandSlot(key="folder_id", label="Folder ID", kind=SlotKind.TEXT,
                placeholder="1AbC… (the end of the folder's Drive address)"),
    CommandSlot(key="drive_id", label="Shared drive ID", kind=SlotKind.TEXT,
                placeholder="0AB…Uk9PVA (Shared drives lists each one's)"),
]


def _transfer(old_owner: str, service: str, new_owner: str) -> list:
    # Drive names its privacy level so every file moves, private and shared — as offboarding does —
    # rather than whatever the Data Transfer API defaults to. GAM refuses a level for calendar alone.
    return GAMCommands.create_datatransfer(old_owner, service, new_owner,
                                           privacy="all" if "drive" in service.split(",") else "")
# "drive,calendar" is a <DataTransferServiceList> (one argv element) — offers "both" in one transfer,
# avoiding the 409 you hit when two separate same-user transfers overlap. CHOICE values render as-is.
TRANSFER_SERVICES = [_SERVICE_DRIVE, "calendar", "drive,calendar"]
_SUBCAT_DELEGATES = "Gmail - Delegates"
_SUBCAT_FORWARDING = "Gmail - Forwarding"
_SUBCAT_MESSAGES = "Gmail - Messages"
FORWARD_ACTIONS = list(GAMCommands.FORWARD_ACTIONS)
MESSAGE_DETAIL = list(GAMCommands.MESSAGE_DETAIL)

# Group the ~53 grammar categories into a short, browsable set of areas (display order below).
# Anything unmapped falls through to "Other".
AREA_ORDER = [
    "Users & Identity", "Groups", "Org & Domains", "Calendars", "Drive", "Devices", "Classroom",
    "Security & Access", "Compliance & Audit", "Reporting", "Billing & Licensing", "Messaging",
    "GAM & Meta", "Other",
]
_AREA = {
    "Users & Identity": ["Users", "Aliases", "Schemas", "Administrators", "Customer", "Contacts"],
    "Groups": ["Groups", "Cloud Identity Groups"],
    "Org & Domains": ["Organizational Units", "Domain", "Domains"],
    "Calendars": ["Calendars", "Resource Calendars"],
    "Drive": ["Shared Drives"],
    "Devices": ["ChromeOS Devices", "Mobile Devices", "Cloud Identity Devices", "Printers"],
    "Classroom": ["Classroom", "Classroom User Profiles"],
    "Security & Access": ["Authorization", "Context Aware Access", "Inbound SSO", "Verifications"],
    "Compliance & Audit": ["Vault/Takeout", "Alert Center", "Email Audit Monitor",
                           "Classification Labels", "Cloud Identity Policies"],
    "Reporting": ["Reports", "Analytics Admin"],
    "Billing & Licensing": ["Licenses", "Reseller", "Cloud Channel"],
    "Messaging": ["Chat Bot", "Send Email"],
    "GAM & Meta": ["Meta Commands", "Bulk Processing", "Check connection to Google", "Addresses",
                   "Comment", "Version and Help", "Web Resourses and Sites"],
}
_CATEGORY_TO_AREA = {cat: area for area, cats in _AREA.items() for cat in cats}


def _area_of(category: str) -> str:
    if category in _CATEGORY_TO_AREA:
        return _CATEGORY_TO_AREA[category]
    return "Devices" if category.startswith("Chrome") else "Other"


def _resource(name: str) -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:  # frozen .app
        return Path(meipass) / "resources" / "gam7" / name
    return Path(__file__).resolve().parents[2] / "resources" / "gam7" / name


def _slot(key: str, label: str, kind: SlotKind, **kw) -> CommandSlot:
    return CommandSlot(key=key, label=label, kind=kind, **kw)


def _cmd(cid, category, subcategory, name, risk, slots, build, raw, desc="") -> CatalogCommand:
    return CatalogCommand(
        id=cid, category=category, subcategory=subcategory, name=name, raw_syntax=raw,
        verb=name.split()[0].lower(), risk=risk, buildable=True, slots=slots, build=build,
        description=desc,
    )


def _org_unit(value: str) -> str:
    """A Builder org-unit slot, refused when it names the root: GAM's getOrgUnitItem reads `root` (and `/`) as the
    top-level unit, so a unit someone means to call "root" would rename or delete the whole organization's."""
    if value.strip() in ("/", "") or value.strip().lower() == "root":
        raise ValueError("That is the top-level org unit. Name the unit by its full path, such as /Sales/East.")
    return value


def _curated() -> List[CatalogCommand]:
    U = SlotKind.TARGET_USER
    return [
        # No signature write here (roadmap 4.1): Signatures and the Users page keep each old signature before replacing
        # it, so it can be put back. A Builder write would walk around that.
        _cmd("build.add_delegate", "Users", _SUBCAT_DELEGATES, "Add mailbox delegate", RiskLevel.LOW,
             [_slot("email", "User", U), _slot("delegate", "Delegate", SlotKind.EMAIL)],
             lambda s: GAMCommands.add_delegate(s["email"], s.get("delegate", "")),
             "gam user <email> add delegate <delegate>",
             "Let another person read and send mail from this user's mailbox."),
        _cmd("build.remove_delegate", "Users", _SUBCAT_DELEGATES, "Remove mailbox delegate", RiskLevel.LOW,
             [_slot("email", "User", U), _slot("delegate", "Delegate", SlotKind.EMAIL)],
             lambda s: GAMCommands.remove_delegate(s["email"], s.get("delegate", "")),
             "gam user <email> delete delegate <delegate>",
             "Revoke a delegate's access to this user's mailbox."),
        _cmd("build.set_vacation", "Users", "Gmail - Vacation", "Set vacation auto-reply", RiskLevel.LOW,
             [_slot("email", "User", U), _slot("subject", "Subject", SlotKind.TEXT),
              _slot("message", "Message", SlotKind.TEXT)],
             # Sent as the user page's form sends it: HTML built from the text, so its line breaks hold
             # and a typed '<' or '&' is text, not markup.
             lambda s: GAMCommands.set_vacation(s["email"], s.get("subject", ""),
                                                autoreply_html(s.get("message", "")), html=True),
             "gam user <email> vacation on subject <s> message <m> html contactsonly false domainonly false "
             "start Started end NotSpecified",
             "Turn on the user's vacation auto-responder with a subject and message, for every sender and "
             "no end date (GAM would otherwise keep any earlier restriction or date)."),
        _cmd("build.vacation_off", "Users", "Gmail - Vacation", "Turn off vacation auto-reply", RiskLevel.LOW,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.vacation_off(s["email"]),
             "gam user <email> vacation off",
             "Switch off the user's vacation auto-responder."),
        _cmd("build.print_delegates", "Users", _SUBCAT_DELEGATES, "List mailbox delegates", RiskLevel.READ_ONLY,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.print_delegates(s["email"]),
             "gam user <email> print delegates",
             "Show everyone who has delegate access to this user's mailbox."),
        _cmd("build.add_forwarding_address", "Users", _SUBCAT_FORWARDING, "Add a forwarding address", RiskLevel.LOW,
             [_slot("email", "User", U), _slot("address", "Forward to", SlotKind.EMAIL)],
             lambda s: GAMCommands.add_forwarding_address(s["email"], s.get("address", "")),
             "gam user <email> add forwardingaddress <address>",
             "Register an address the user is allowed to forward mail to (does not enable forwarding)."),
        _cmd("build.set_forward", "Users", _SUBCAT_FORWARDING, "Turn on forwarding", RiskLevel.LOW,
             [_slot("email", "User", U), _slot("address", "Forward to", SlotKind.EMAIL),
              _slot("action", "Keep original as", SlotKind.CHOICE, choices=FORWARD_ACTIONS, default="keep")],
             lambda s: GAMCommands.set_forward(s["email"], s.get("address", ""), s.get("action") or "keep"),
             "gam user <email> forward on <action> <address>",
             "Auto-forward the user's incoming mail to an address, choosing what to do with the original."),
        _cmd("build.forward_off", "Users", _SUBCAT_FORWARDING, "Turn off forwarding", RiskLevel.LOW,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.forward_off(s["email"]),
             "gam user <email> forward off",
             "Stop auto-forwarding the user's incoming mail."),
        _cmd("build.search_messages", "Users", _SUBCAT_MESSAGES, "Search a mailbox", RiskLevel.READ_ONLY,
             [_slot("email", "User", U),
              _slot("query", "Gmail search", SlotKind.TEXT,
                    placeholder="rfc822msgid:<id>  ·  from:… after:2026/06/23 before:2026/06/24",
                    hints=["rfc822msgid:", "from:", "to:", "subject:", "after:2026/06/23",
                           "before:2026/06/25", "newer_than:7d", "older_than:30d",
                           "has:attachment", "is:unread", "in:anywhere", "label:"],
                    hint_note="Click a chip to insert it. Dates are YYYY/MM/DD; combine terms freely "
                              "(any Gmail search operator works). rfc822msgid: matches the Message-ID."),
              _slot("detail", "Show", SlotKind.CHOICE, choices=MESSAGE_DETAIL, default="Headers")],
             lambda s: GAMCommands.search_messages(s["email"], s.get("query", ""), s.get("detail") or "Headers"),
             "gam user <email> print messages query <q> headers all",
             "Find messages in a mailbox by Gmail search (Message-ID, sender, subject, date) and show "
             "their full headers — incl. Return-Path / Received, so an envelope or bounce sender is visible. "
             "Capped at 50 results; Spam & Trash included."),
        _cmd("build.find_users", "Users", "Users - Search", "Find users", RiskLevel.READ_ONLY,
             [_slot("query", "User search", SlotKind.TEXT,
                    placeholder="isSuspended=true · orgUnitPath=/Sales · isEnrolledIn2Sv=false",
                    hints=USER_QUERY_HINTS, hint_note=USER_QUERY_NOTE)],
             lambda s: GAMCommands.print_users(query=s.get("query") or None),
             "gam print users query <QueryUser>",
             "Search the directory for users by an Admin-SDK query — suspended, admins, by OU, "
             "2-step status, department, manager, name…"),
        _cmd("build.find_cros", "ChromeOS Devices", "Devices - Search", "Find Chromebooks", RiskLevel.READ_ONLY,
             [_slot("query", "Device search", SlotKind.TEXT,
                    placeholder="status:provisioned · asset_id:… · user:…",
                    hints=CROS_QUERY_HINTS, hint_note=CROS_QUERY_NOTE)],
             lambda s: GAMCommands.print_cros(query=s.get("query", "")),
             "gam print cros query <QueryCrOS>",
             "Search the managed ChromeOS fleet — by status, asset ID, assigned user, location, "
             "last-sync/AUE date, or model…"),
        _cmd("build.find_files", "Users", "Drive - Search", "Find a user's Drive files", RiskLevel.READ_ONLY,
             [_slot("email", "User", U),
              _slot("query", "Drive search", SlotKind.TEXT,
                    placeholder="'me' in owners and trashed=false",
                    hints=DRIVE_QUERY_HINTS, hint_note=DRIVE_QUERY_NOTE)],
             lambda s: GAMCommands.print_filelist(s["email"], s.get("query", "")),
             "gam user <email> print filelist query <QueryDriveFile>",
             "Search a user's Drive by a Drive query — by name, type, owner, sharing, or modified date…"),
        _cmd("build.create_shared_drive", "Shared Drives", "", "Create a shared drive", RiskLevel.LOW,
             [_slot("email", "Created as (its first Manager)", U), _slot("name", "Name", SlotKind.TEXT)],
             lambda s: GAMCommands.create_shared_drive(s["email"], s.get("name", "")),
             "gam user <email> create shareddrive <name>",
             "Create a shared drive as this person, who becomes its only Manager; add others on Shared drives. Google "
             "allows two drives with one name, so look there first. GAM prints the new drive's ID."),
        _cmd("build.rename_shared_drive", "Shared Drives", "", "Rename a shared drive", RiskLevel.LOW,
             [_slot("drive_id", "Shared drive ID", SlotKind.TEXT, placeholder="0AB…Uk9PVA (Shared drives lists each one's)"),
              _slot("name", "New name", SlotKind.TEXT)],
             lambda s: GAMCommands.rename_shared_drive(s.get("drive_id", ""), s.get("name", "")),
             "gam update shareddrive shareddriveid <drive ID> name <name>",
             "Rename a shared drive, as the admin: no need to be a member of it. Its files and members stay as they are."),
        _cmd("build.shared_drive_files", "Shared Drives", "", "List a shared drive's files", RiskLevel.READ_ONLY,
             [_slot("email", "A member of the drive", U),
              _slot("drive_id", "Shared drive ID", SlotKind.TEXT, placeholder="0AB…Uk9PVA (Shared drives lists each one's)")],
             lambda s: GAMCommands.print_shared_drive_files(s["email"], s.get("drive_id", "").strip()),
             "gam user <email> print filelist select shareddriveid <SharedDriveID> showownedby any",
             "Every file in a shared drive, read as one of its members: who changed each last and when. "
             "Someone who isn't a member gets Google's refusal."),
        # Roadmap 4.8: a folder of mixed ownership into a shared drive, as two steps queued in that order. The move's preview
        # counts what the folder holds by owner (web/routes/builder.py, _folder_moves). Neither has a dry run, and a run that
        # stops partway can't be undone, so the move asks for Confirm and both previews say so.
        _cmd(MOVE_FOLDER, "Shared Drives", "", "Move a folder into a shared drive", RiskLevel.DESTRUCTIVE,
             _FOLDER_SLOTS,
             lambda s: GAMCommands.move_folder_to_shared_drive(s["email"], s.get("folder_id", "").strip(),
                                                               s.get("drive_id", "").strip()),
             "gam user <email> move drivefile id:<FolderID> teamdriveparentid <SharedDriveID> retainsourcefolders "
             "duplicatefolders merge duplicatefiles skip",
             "Step 1 of 2. Moves a folder's files into a shared drive, making its folders again there. Google won't move a file "
             "owned outside the domain, or one whose owner isn't a member of the drive, so those stay where they are, and the original folders stay to hold them: queue step 2 "
             "after this one to copy them. The person must own the folder and be a Manager of the drive."),
        _cmd(COPY_FOLDER_REST, "Shared Drives", "", "Copy what didn't move into a shared drive", RiskLevel.LOW,
             _FOLDER_SLOTS,
             lambda s: GAMCommands.copy_rest_of_folder_to_shared_drive(s["email"], s.get("folder_id", "").strip(),
                                                                       s.get("drive_id", "").strip()),
             "gam user <email> copy drivefile id:<FolderID> teamdriveparentid <SharedDriveID> recursive "
             "copysubfilesownedby others duplicatefolders merge duplicatefiles skip excludetrashed suppressnotselectedmessages",
             "Step 2 of 2, after the move. Copies the files still in the folder that someone else owns into the same folders "
             "in the drive. The originals stay with their owners. A file already there by name is skipped, so running it "
             "again copies nothing twice."),
        _cmd("build.print_forwarding", "Users", _SUBCAT_FORWARDING, "List forwarding addresses", RiskLevel.READ_ONLY,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.print_forwarding_addresses(s["email"]),
             "gam user <email> print forwardingaddresses",
             "Show the addresses this user may forward mail to."),
        _cmd("build.create_alias", "Aliases", "", "Add an alias to a user", RiskLevel.LOW,
             [_slot("alias", "New alias address", SlotKind.EMAIL), _slot("email", "User", U)],
             lambda s: GAMCommands.create_user_alias(s.get("alias", ""), s["email"]),
             "gam create alias <alias> user <email>",
             "Give the user an additional email address that delivers to their mailbox."),
        _cmd("build.delete_alias", "Aliases", "", "Remove an alias", RiskLevel.LOW,
             [_slot("alias", "Alias address", SlotKind.EMAIL)],
             lambda s: GAMCommands.delete_alias(s.get("alias", "")),
             "gam delete alias <alias>",
             "Remove an email alias so it no longer delivers anywhere."),
        _cmd("build.add_group_member", "Groups", "", "Add member to group", RiskLevel.LOW,
             [_slot("group", "Group", SlotKind.GROUP), _slot("member", "Member", SlotKind.USER),
              _slot("role", "Role", SlotKind.CHOICE, choices=GROUP_ROLES, default=_ROLE_MEMBER)],
             lambda s: GAMCommands.add_group_member(s["group"], s.get("member", ""), s.get("role") or _ROLE_MEMBER),
             "gam update group <group> add <role> <member>",
             "Add someone to a group as a member, manager, or owner."),
        _cmd("build.remove_group_member", "Groups", "", "Remove member from group", RiskLevel.LOW,
             [_slot("group", "Group", SlotKind.GROUP), _slot("member", "Member", SlotKind.USER)],
             lambda s: GAMCommands.remove_group_member(s["group"], s.get("member", "")),
             "gam update group <group> remove <member>",
             "Remove someone from a group."),
        _cmd("build.create_group", "Groups", "", "Create a group", RiskLevel.LOW,
             [_slot("email", "Group email", SlotKind.EMAIL),
              _slot("name", "Display name", SlotKind.TEXT, required=False),
              _slot("description", "Description", SlotKind.TEXT, required=False)],
             lambda s: GAMCommands.create_group(s.get("email", ""), s.get("name", ""), s.get("description", "")),
             "gam create group <email> name <name> description <desc>",
             "Create a new Google Group; optionally set its display name and description."),
        # DESTRUCTIVE: members, settings, aliases and the archive go with it (roadmap 5.1).
        _cmd("build.delete_group", "Groups", "", "Delete a group", RiskLevel.DESTRUCTIVE,
             [_slot("group", "Group", SlotKind.GROUP)],
             lambda s: GAMCommands.delete_group(s.get("group", "")),
             "gam delete group <group> noactionifalias",
             "Delete a group, with its members list, settings, aliases and conversations. Named by its own address: GAM "
             "refuses one of its aliases rather than delete the group behind it."),
        # Org units (roadmap 4.2). Moving people is on Users (one from their page, many as a job); these shape the tree.
        _cmd("build.create_org_unit", "Organizational Units", "", "Create an org unit", RiskLevel.LOW,
             [_slot("path", "Path", SlotKind.TEXT, placeholder="/Sales/East"),
              _slot("description", "Description", SlotKind.TEXT, required=False)],
             lambda s: GAMCommands.create_org_unit(_org_unit(s.get("path", "")), s.get("description", "")),
             "gam create org <path> description <desc>",
             "Create an org unit at a full path. Its parent must already exist; settings it inherits come from that parent."),
        _cmd("build.rename_org_unit", "Organizational Units", "", "Rename an org unit", RiskLevel.LOW,
             [_slot("org_unit", "Org unit", SlotKind.TEXT, placeholder="/Sales/East"),
              _slot("name", "New name", SlotKind.TEXT)],
             lambda s: GAMCommands.rename_org_unit(_org_unit(s.get("org_unit", "")), s.get("name", "")),
             "gam update org <org unit> name <name>",
             "Rename an org unit. Its path changes, and so do the paths of the units inside it."),
        # DESTRUCTIVE: the unit's own settings go with it. Google refuses one that still holds people, devices or units.
        _cmd("build.delete_org_unit", "Organizational Units", "", "Delete an org unit", RiskLevel.DESTRUCTIVE,
             [_slot("org_unit", "Org unit", SlotKind.TEXT, placeholder="/Sales/East")],
             lambda s: GAMCommands.delete_org_unit(_org_unit(s.get("org_unit", ""))),
             "gam delete org <org unit>",
             "Delete an empty org unit, and the settings made on it. Google refuses one that still holds people, devices "
             "or other units: move them out first."),
        _cmd("build.set_organization", "Users", "Profile", "Set title / department", RiskLevel.LOW,
             [_slot("email", "User", U), _slot("title", "Title", SlotKind.TEXT, required=False),
              _slot("department", "Department", SlotKind.TEXT, required=False)],
             lambda s: GAMCommands.update_organization(s["email"], s.get("title", ""), s.get("department", "")),
             "gam update user <email> organization title <t> department <d> primary",
             "Set the user's job title and department on their directory profile."),
        _cmd("build.reset_password", "Users", "", "Reset password (random)", RiskLevel.LOW,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.reset_password(s["email"]),
             "gam update user <email> password random changepassword off",
             "Set the user's password to a new random value, locking out the old one."),
        _cmd("build.signout_user", "Users", "", "Sign out everywhere", RiskLevel.LOW,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.signout_user(s["email"]),
             "gam user <email> signout",
             "End all of the user's active sessions everywhere (forces re-login; does not change the password)."),
        _cmd("build.undelete_user", "Users", "", "Undelete account", RiskLevel.LOW,
             [_slot("email", "Deleted user email", SlotKind.EMAIL)],
             lambda s: GAMCommands.undelete_user(s.get("email", "")),
             "gam undelete user <email>",
             "Restore a recently deleted account (within Google's ~20-day recovery window)."),
        # DESTRUCTIVE (roadmap 5.1): the address they sign in with changes, and anything that knows them by it breaks.
        _cmd("build.rename_user", "Users", "", "Rename a user (change their address)", RiskLevel.DESTRUCTIVE,
             [_slot("email", "User (their address now)", U), _slot("new_email", "New address", SlotKind.EMAIL)],
             lambda s: GAMCommands.rename_user(s["email"], s.get("new_email", "")),
             "gam update user <email> primaryemail <new address> noactionifalias",
             "Change a user's primary address. They sign in with the new one, and Google keeps the old one as an alias so "
             "mail to it still arrives. Google refuses an address someone already has. Named by their address now: GAM "
             "refuses an alias rather than rename the account behind it."),
        # DESTRUCTIVE (roadmap 5.1): an admin role takes effect at once, up to the whole domain's (_SEED_ADMIN_ROLE).
        _cmd("build.create_admin", "Administrators", "", "Add an admin role", RiskLevel.DESTRUCTIVE,
             [_slot("email", "User or group", U),
              _slot("role", "Role", SlotKind.TEXT, placeholder="_HELP_DESK_ADMIN_ROLE"),
              _slot("org_unit", "Org unit", SlotKind.TEXT, required=False,
                    placeholder="/Sales (blank: the whole organization)")],
             lambda s: GAMCommands.create_admin(s["email"], s.get("role", ""), s.get("org_unit", "")),
             "gam create admin <email> <role> customer|org_unit <org unit>",
             "Give a user or group an admin role, over the whole organization or one org unit, in effect at once. The role "
             "is its name as Google keeps it: built-in roles read like _HELP_DESK_ADMIN_ROLE, and _SEED_ADMIN_ROLE is Super "
             "Admin. An alias counts as the account or group it belongs to. `print adminroles` lists every name. GAM prints the assignment's ID. Taking a role back isn't offered "
             "here: use the Admin console, or Close Out for a leaver."),
        # DESTRUCTIVE: handed-over ownership can't be taken back by a second transfer (see the offboarding
        # runbook), so the Builder asks for Confirm & run — and the typed word at ten in a sequence.
        _cmd("build.transfer_data", "Data Transfers", "", "Transfer Drive/Calendar ownership", RiskLevel.DESTRUCTIVE,
             [_slot("old_owner", "From user", U),
              _slot("service", "Service", SlotKind.CHOICE, choices=TRANSFER_SERVICES, default=_SERVICE_DRIVE),
              _slot("new_owner", "To user", SlotKind.USER)],
             lambda s: _transfer(s["old_owner"], s.get("service") or _SERVICE_DRIVE, s.get("new_owner", "")),
             "gam create datatransfer <old> <service> <new> [all]",
             "Hand a departing user's Drive (private and shared files) or Calendar content to another user."),
        _cmd("build.suspend_user", "Users", "", "Suspend account", RiskLevel.DESTRUCTIVE,
             [_slot("email", "User", U)],
             lambda s: GAMCommands.set_suspended(s["email"], True),
             "gam update user <email> suspended on",
             "Block the user from signing in, without deleting the account (reversible)."),
        # No account delete here (roadmap 2.9): Users → a person → Delete account refuses a Vault hold or an owned
        # secondary calendar and reads both again at the confirm. A Builder delete would walk around both.
    ]


def _load_shallow() -> Tuple[List[CatalogCommand], str]:
    js = _resource("command_catalog.json")
    if js.exists():
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
            return [CatalogCommand.from_json(c) for c in data.get("commands", [])], str(data.get("version", ""))
        except Exception:  # noqa: BLE001, S110 — fall back to a live parse below
            pass
    txt = _resource("GamCommands.txt")
    if txt.exists():
        return parse_grammar(txt.read_text(encoding="utf-8", errors="replace")), ""
    return [], ""


def _make_reads_buildable(commands: List[CatalogCommand]) -> None:
    """Attach a generic, injection-safe builder to every read-only command not already curated.

    Read-only commands can't mutate, so making the whole read surface runnable carries no write risk
    — and argv is still assembled token-by-token (never shell). Gated strictly to READ_ONLY +
    confident risk so a mis-classified verb can never become runnable here."""
    for c in commands:
        if c.buildable or c.risk != RiskLevel.READ_ONLY or c.uncertain:
            continue
        try:
            slots, template = parse_read_template(c.raw_syntax)
        except Exception:  # noqa: BLE001, S112 — leave an un-parseable line browse-only
            continue
        c.slots = slots
        c.build = make_build(template)
        c.buildable = True


# Sensitive reads stay buildable (operator decision D3) and every run is audited. Two kinds:
#
# Downloads, by rule: `get` is GAM's download verb. Every `gam … get <object>` stanza in the grammar
# saves what it fetches to a local file (each takes `[targetfolder <FilePath>]`; without it the file
# lands in GAM's drive_dir): a user's Drive file or Doc, Keep note attachments, ChromeOS device files,
# user and contact photos. A hand list once named only drivefile/document and missed the rest (review
# F4/F27), so the verb decides, and a `get` read a GAM bump adds is audited from its first run.
# test_command_contract.py::test_the_download_verb_is_what_saves_a_local_file pins the premise.
DOWNLOAD_VERB = "get"
# Secrets, by name: reads whose output is itself account-takeover material — 2SV backup codes and
# Chrome browser enrollment tokens. Nothing in the grammar marks a secret, so these are named, on the
# grammar's verb + object (the raw.<line> ids move on a GAM bump).
SECRET_READS = {("show", "backupcodes"), ("print", "backupcodes"), ("show", "browsertokens"),
                ("print", "browsertokens")}
# test_builder.py::test_sensitive_reads_are_flagged_and_still_buildable pins what both resolve to.


def _is_sensitive(c: CatalogCommand) -> bool:
    toks = c.raw_syntax.split()
    if c.risk != RiskLevel.READ_ONLY or c.verb not in toks[:-1]:
        return False
    if c.verb == DOWNLOAD_VERB:
        return True
    obj = toks[toks.index(c.verb) + 1]
    return any((c.verb, alt) in SECRET_READS for alt in obj.split("|"))


def load_catalog() -> Catalog:
    shallow, version = _load_shallow()
    commands = _curated() + shallow
    _make_reads_buildable(commands)
    for c in commands:
        c.sensitive = _is_sensitive(c)
        c.area = _area_of(c.category)
        if not c.description:                 # vendored/curated text wins; else a grammar-derived gloss
            c.description = gloss(c)
    return Catalog(commands=commands, version=version)
