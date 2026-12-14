"""GAM command-contract + version-consistency guards.

These catch GAM *syntax/version drift* — the bug class where a GAM upgrade renames or removes a
sub-command and our builders break only against a live tenant. They need no credentials:

* ``test_required_command_tokens_present`` and ``test_builder_commands_match_a_grammar_line`` call
  every ``GAMCommands`` builder with placeholder values and check what comes out against the vendored
  command reference (``GamCommands.txt``): every keyword is a word in it, and every command's leading
  words match a real ``gam …`` line. Nothing is listed by hand, so a new builder or option is tracked
  the day it lands. They SKIP when the reference isn't vendored (fresh clone / clean-room CI), and RUN
  in the ``gam-compat`` CI job that fetches the real binary — so a renamed/removed command fails the
  build on the next version bump.
* ``test_pinned_version_consistent`` enforces the single source of truth: ``EXPECTED_GAM_VERSION`` must
  match ``scripts/fetch_gam.sh`` (TAG), the mock, and (if vendored) the ``VERSION`` file.
* ``unshaped_argv`` runs the same grammar checks on what the suite really sent the mock: conftest.py
  hands it every distinct argv when the session ends (plan T7, lite).
"""

from __future__ import annotations

import functools
import inspect
import itertools
import re
import shlex
from pathlib import Path

import pytest

from gamgui.core.gam.commands import (CALENDAR_ACL_ROLES, COURSE_STATES, DRIVE_MEMBER_TYPES, DRIVE_ROLES, EXPECTED_GAM_VERSION, GROUP_ROLES, GROUP_SETTINGS, GAMCommands,
                                     ORG_TEXT_FIELDS, Organization,
                                      MessageId, Phone)

ROOT = Path(__file__).resolve().parents[1]
GAM_COMMANDS_REF = ROOT / "gamgui" / "resources" / "gam7" / "GamCommands.txt"
needs_grammar = pytest.mark.skipif(
    not GAM_COMMANDS_REF.exists(),
    reason="vendored GAM command reference not present (clean-room; runs in the gam-compat CI job)",
)

SEARCH_ADDRESS = "person@example.com"
DEVICE_USER = "devices/D1/deviceUsers/U1"
VALIDATED_VALUES = {DEVICE_USER, "c_x@group.calendar.google.com", "F1", "987654", "M1", "send.as@example.com", "in:drafts", "in:scheduled",
                    "2026-10-19T00:00:00Z", "2026-10-20T00:00:00Z", "198.51.100.23", "1000", "DEVICE_REGISTER_UNREGISTER_EVENT",
                    "500000000002", "0AFINANCEuk9PVA", "id:07001", "id:1FOLDERmixed", "new.name@example.com", "_HELP_DESK_ADMIN_ROLE", "/Sales/East", "Finance 2027"}

# Arguments a builder validates or branches on: every accepted value is tried, and one that lands in
# the argv is a keyword like any other. A new validated argument fails with ValueError until listed.
ENUM_ARGS = {
    ("add_group_member", "role"): GROUP_ROLES,
    ("add_calendar_acl", "role"): CALENDAR_ACL_ROLES,
    ("add_calendar_acl_cal", "role"): CALENDAR_ACL_ROLES,
    ("set_forward", "action"): GAMCommands.FORWARD_ACTIONS,
    ("search_messages", "detail"): GAMCommands.MESSAGE_DETAIL,
    ("create_datatransfer", "privacy"): ("", *GAMCommands.TRANSFER_PRIVACY),
    # filter_address refuses a placeholder: these go inside a search value, so they take a real address.
    ("find_message_copies", "message"): (MessageId(SEARCH_ADDRESS),),
    ("find_spam_copies", "message"): (MessageId(SEARCH_ADDRESS),),
    ("trash_message", "message"): (MessageId(SEARCH_ADDRESS),),
    ("trash_message", "copies"): (987654,),
    ("trash_messages", "ids"): (["F1"],),
    ("transfer_calendar_ownership", "calendar_ids"): (["c_x@group.calendar.google.com"],),
    ("print_tokens_of", "users"): ([SEARCH_ADDRESS],),
    ("delete_send_as", "address"): ("send.as@example.com",),
    ("report_activity", "application"): GAMCommands.REPORT_APPLICATIONS,
    ("report_activity", "users"): ((), (SEARCH_ADDRESS,), (SEARCH_ADDRESS, SEARCH_ADDRESS)),
    ("report_activity", "hours"): (72,),
    ("report_activity", "start"): ("2026-10-19T00:00:00Z",),
    ("report_activity", "end"): ("2026-10-20T00:00:00Z",),
    ("report_activity", "ip"): ("", "198.51.100.23"),
    ("report_activity", "events"): ((), ("DEVICE_REGISTER_UNREGISTER_EVENT",)),
    ("report_activity", "max_activities"): (1000,),
    ("report_activity", "chrome"): ("profile", "device"),
    ("report_activity", "admin"): ("actor", "affected"),
    ("delete_messages", "ids"): (["M1"],),
    ("list_drafts", "most"): (5000,),
    ("search_scheduled", "most"): (500,),
    ("delete_filters", "filter_ids"): (["F1"],),
    ("update_phones", "phones"): ([], [Phone("work", "", "<value>", True)], [Phone("custom", "<name>", "<value>", False)],
                                  [Phone("", "", "<value>", False)]),
    # Roadmap 4.6: a person's whole organizations list and phones in one `update user`, each field GAM sends back.
    ("update_profile", "organizations"): (
        [Organization((("title", "<value>"), ("department", "<value>")), primary=True)],
        [Organization(tuple((k, "<value>") for k in ORG_TEXT_FIELDS), "work", full_time_equivalent=100000, primary=True),
         Organization((("name", "<value>"),), custom_type="<name>")]),
    ("update_profile", "phones"): (None, [Phone("work", "", "<value>", True)]),
    ("print_chrome_profiles", "user"): (SEARCH_ADDRESS,),
    ("print_mobile_devices", "user"): (SEARCH_ADDRESS,),
    ("print_devices", "user"): (SEARCH_ADDRESS,),
    ("print_script_projects", "user"): (SEARCH_ADDRESS,),
    ("print_user_tokens", "user"): (SEARCH_ADDRESS,),
    ("block_device_user", "name"): (DEVICE_USER,),
    ("delete_device_user", "name"): (DEVICE_USER,),
    # Classroom reads (plan 2026-11-11 C1): a course ID is digits only, a teacher or student one address.
    ("print_courses", "teacher"): ("", SEARCH_ADDRESS),
    ("print_courses", "student"): ("", SEARCH_ADDRESS),
    ("print_courses", "states"): ((), ("active",), ("active", "provisioned"), ("active", "provisioned", "archived"),
                                    COURSE_STATES),   # every state: the audit run's Classroom read (F3)
    ("print_courses", "course_ids"): ((), ["500000000002"], ["500000000002", "500000000002"]),
    ("print_course_participants", "course_id"): ("500000000002",),
    ("print_all_course_participants", "states"): (("active",), ("active", "provisioned", "archived")),
    # A group's settings (roadmap 4.4): each setting, and every value each takes, as the builder sends them.
    ("info_group_settings", "group"): (SEARCH_ADDRESS,),   # one address: a list would read several groups
    ("update_group_settings", "group"): (SEARCH_ADDRESS,),
    ("delete_admin_role", "assignment_id"): ("9170001",),   # roadmap 4.5: the numeric ID `print admins` lists
    ("move_alias", "alias"): (SEARCH_ADDRESS,),              # one address each: a list would move several
    ("move_alias", "to"): (SEARCH_ADDRESS,),
    ("update_group_settings", "changes"): tuple({k: v} for k, (_, values) in GROUP_SETTINGS.items() for v in values),
    # A shared drive's members (roadmap 4.7): the drive and a member by the IDs Drive gives, each role and kind offered.
    ("print_drive_members", "drive_id"): ("0AFINANCEuk9PVA",),
    ("add_drive_member", "drive_id"): ("0AFINANCEuk9PVA",),
    ("add_drive_member", "kind"): DRIVE_MEMBER_TYPES,
    ("add_drive_member", "email"): (SEARCH_ADDRESS,),
    ("add_drive_member", "role"): DRIVE_ROLES,
    ("set_drive_member_role", "drive_id"): ("0AFINANCEuk9PVA",),
    ("set_drive_member_role", "permission_id"): ("07001",),
    ("set_drive_member_role", "role"): DRIVE_ROLES,
    ("remove_drive_member", "drive_id"): ("0AFINANCEuk9PVA",),
    ("remove_drive_member", "permission_id"): ("07001",),
    ("print_shared_drive_files", "email"): (SEARCH_ADDRESS,),
    ("print_shared_drive_files", "drive_id"): ("0AFINANCEuk9PVA",),
    # A folder into a shared drive (roadmap 4.8): the folder by its ID (sent as `id:<ID>`) and the drive by Drive's.
    **{(b, a): v for b in ("print_folder_files", "move_folder_to_shared_drive", "copy_rest_of_folder_to_shared_drive")
       for a, v in (("email", (SEARCH_ADDRESS,)), ("folder_id", ("1FOLDERmixed",)), ("drive_id", ("0AFINANCEuk9PVA",)))
       if not (b == "print_folder_files" and a == "drive_id")},
    # The closed list of writes (roadmap 5.1): one address each, a drive by Drive's ID, a role by its name.
    ("rename_user", "email"): (SEARCH_ADDRESS,),
    ("rename_user", "new_email"): ("new.name@example.com",),
    ("delete_group", "group"): (SEARCH_ADDRESS,),
    ("create_admin", "email"): (SEARCH_ADDRESS,),
    ("create_admin", "role"): ("_HELP_DESK_ADMIN_ROLE",),
    ("create_admin", "org_unit"): ("", "/Sales/East"),
    ("create_shared_drive", "email"): (SEARCH_ADDRESS,),
    ("create_shared_drive", "name"): ("Finance 2027",),
    ("rename_shared_drive", "drive_id"): ("0AFINANCEuk9PVA",),
    ("rename_shared_drive", "name"): ("Finance 2027",),
}
# Argv suffixes appended to another command, not commands: keywords checked, leading words not.
SUFFIXES = {"todrive_args"}
# The argv prefixes that name who a command acts on; the command's own words follow them.
ENTITY_PREFIXES = (("user", None), ("file", None), ("all", "users"), ("calendars", None), ("update", "group", None))


# Values a builder writes literally, never keywords (roadmap 5.4): `-` is a <FileName> read from standard input (setFilePath
# leaves it alone, openFile reads stdin), `,` and `"` are <Character>s, and `~Field` is a `gam csv` column substitution
# (getSubFields: a whole argument starting with `~` names a header field).
LITERAL_VALUES = {"-", ",", '"'}
# `<Config>`'s `<VariableName>`s a builder sets for one call (gam.cfg's, documented in GamUpdate.txt, not GamCommands.txt).
CONFIG_VARIABLES = {"num_threads"}


def _value(tok: str) -> bool:
    # A `<param>` placeholder this test passed in, alone or joined into a list, the address joined into a search, or an
    # ID a builder validates: a real one stands in for the placeholder it would refuse.
    return ("<" in tok or SEARCH_ADDRESS in tok or tok in VALIDATED_VALUES or tok in LITERAL_VALUES or tok in CONFIG_VARIABLES
            or re.fullmatch(r"~\w+", tok) is not None)


def _refused_on_purpose(name: str, args: dict) -> bool:
    """A combination the builder raises on: it can never be sent, so it has no shape."""
    if name == "print_courses":   # classes by ID take no teacher, student or state filter
        return bool(args["course_ids"]) and bool(args["teacher"] or args["student"] or args["states"])
    if name == "print_all_course_participants":   # a states list is required
        return not args["states"]
    return name == "report_activity" and args["application"] == "chrome" and len(args["users"]) > 1


def builder_argvs():
    """Every argv each builder can emit: a `<param>` placeholder per value, both sides of each flag,
    each accepted enum, and each optional value both given and omitted."""
    for name, attr in vars(GAMCommands).items():
        if not isinstance(attr, staticmethod):
            continue
        fn, choices = getattr(GAMCommands, name), []
        for p in inspect.signature(fn).parameters.values():
            if p.kind is p.VAR_KEYWORD:
                continue
            if (name, p.name) in ENUM_ARGS:
                vals = list(ENUM_ARGS[name, p.name])
            elif "bool" in str(p.annotation):
                vals = [True, False]
            else:
                vals = [[f"<{p.name}>"]] if "Sequence" in str(p.annotation) else [f"<{p.name}>"]
                if p.default is not p.empty and not p.default:
                    vals.append(p.default)   # omitted: exercises the builder's default branch
            choices.append([(p.name, v) for v in vals])
        for combo in itertools.product(*choices):
            if not _refused_on_purpose(name, dict(combo)):
                yield name, fn(**dict(combo))


@functools.lru_cache(maxsize=None)
def _definitions():
    """Each `<Name> ::= …` definition's right-hand side, its continuation lines joined on."""
    text = GAM_COMMANDS_REF.read_text(errors="replace")
    rhs, name = {}, None
    for line in text.splitlines():
        m = re.match(r"(<[^>]+>)\s*:*=+(.*)", line)   # the grammar also spells it `=`, `::=`, `:==`
        if m:
            name = m.group(1)
            rhs.setdefault(name, []).append(m.group(2).strip())
        elif name and line[:1].isspace() and line.strip():
            rhs[name][-1] += line.strip()
        else:
            name = None
    return rhs


@functools.lru_cache(maxsize=None)
def _grammar():
    text = GAM_COMMANDS_REF.read_text(errors="replace")
    words = set(re.findall(r"[\w-]+", text))
    heads = [line.split()[1:] for line in text.splitlines() if line.startswith("gam ")]
    # `<Name> ::= a|b|<Other>` definitions that are only a choice of words, resolved to those words
    # (`<Boolean>` → true|on|…|false|off|…), so `vacation on` can match `vacation [<Boolean>]`.
    rhs = _definitions()

    def choices(n, seen=()):
        out, seen = set(), (*seen, n)
        for item in "|".join(rhs.get(n, ())).split("|"):
            if re.fullmatch(r"[\w+-]+", item):     # `google+`, among the activity logs
                out.add(item)
            elif not (re.fullmatch(r"<[^<>]+>", item) and item not in seen and (sub := choices(item, seen))):
                return None
            else:
                out |= sub
        return out or None

    enums = {n: c for n in rhs if (c := choices(n))}
    return words, {w.lower() for w in words}, heads, enums


def _head_accepts(head, argv, enums) -> int:
    """How many leading argv elements a grammar line accepts, reading its tokens up to the first
    multi-token clause (`[todrive …]`, `(…)*`) or the first mismatch."""
    i = 0
    for tok in head:
        opt = tok[:1] == "[" and tok[-1:] == "]"
        body = tok[1:-1] if opt else tok
        if re.search(r"[][()*+{}]", body) or i >= len(argv):
            return i
        if body == "<UserTypeEntity>":
            n = 2 if argv[i:i + 2] == ["all", "users"] or (
                argv[i] in ("user", "file") and len(argv) > i + 1 and _value(argv[i + 1])) else 0
        else:
            alts = body.split("|")
            if _value(argv[i]):   # a value fills a slot, never a keyword
                n = int(any(a.startswith("<") for a in alts))
            else:                 # a keyword matches a keyword, or a choice-of-words slot
                n = int(any(argv[i] == a or argv[i] in enums.get(a, ()) for a in alts))
        if n:
            i += n
        elif not opt:
            return i
    return i


def _command_words(argv) -> int:
    """How many leading elements name the command: an entity prefix, then the next two elements
    through the last keyword among them (`user <e> print calendaracls`, `update user`, `vacation on`)."""
    start = next((len(p) for p in ENTITY_PREFIXES if len(argv) >= len(p)
                  and all(w == a or (w is None and _value(a)) for w, a in zip(p, argv, strict=False))), 0)
    return max((j + 1 for j in range(start, min(start + 2, len(argv))) if not _value(argv[j])),
               default=start)


def _attributes(name, seen=()):
    """An attribute list's `(word <Slot>|a|b)` alternatives (`<GroupSettingsAttribute>`), through the lists it names: each word
    and the values it takes, or None where any value fills it."""
    rhs, enums, out = _definitions(), _grammar()[3], {}
    for group, ref in re.findall(r"\(([^()]*)\)|(<[^<>]+>)", "|".join(rhs.get(name, ()))):
        if ref:
            if ref not in seen:
                out.update(_attributes(ref, (*seen, name)))
            continue
        words, _, value = group.partition(" ")
        value = value.strip()
        takes = enums.get(value) or (None if re.fullmatch(r"<[^<>]+>", value) else set(value.split("|")))
        out.update(dict.fromkeys(words.split("|"), takes))
    return out


def _group_attributes_ok(pairs) -> bool:
    """`update group <GroupEntity> <GroupAttribute>*`: the reference puts the list on the line after the head, so its words
    are read from `<GroupAttribute>`'s own definition, a word and the value it takes at a time."""
    attrs = _attributes("<GroupAttribute>")
    return bool(pairs) and len(pairs) % 2 == 0 and all(
        w in attrs and (_value(v) if attrs[w] is None else v in attrs[w]) for w, v in zip(pairs[::2], pairs[1::2], strict=True))


def _without_prefixes(argv):
    """The command after GamCommands.txt's `<Config>` (`config (<VariableName> <Value>)*`) and `<Redirect>`
    (`redirect csv <FileName> multiprocess`), which come before any command, in that order."""
    if argv[:1] == ["config"]:
        i = 1
        while i + 1 < len(argv) and argv[i] in CONFIG_VARIABLES:
            i += 2
        argv = argv[i:]
    if argv[:2] == ["redirect", "csv"] and argv[3:4] == ["multiprocess"]:
        argv = argv[4:]
    return argv


def _matches_grammar(argv) -> bool:
    _, _, heads, enums = _grammar()
    argv = _without_prefixes(list(argv))
    # `gam csv <CSVLoopContent> … gam <GAMArgumentList>` (roadmap 5.4): the loop's own head, and the command it runs per
    # row held to the grammar as a command of its own.
    if argv[:1] == ["csv"] and "gam" in argv:
        inner = argv.index("gam")
        return (any(_head_accepts(h, argv[:inner], enums) >= 2 for h in heads if h[:1] == ["csv"])
                and _matches_grammar(argv[inner + 1:]))
    if argv[:2] == ["update", "group"] and len(argv) > 3 and _value(argv[2]) and _group_attributes_ok(argv[3:]):
        return True
    # The reference says `calendars <CalendarEntity> transfer <UserItem>`, but GAM's own source and comment at the pin take
    # `transfer ownership`, and anything else is an invalid choice: the source is the authority (back-port plan C3).
    if len(argv) > 3 and argv[0] == "calendars" and argv[2:4] == ["transfer", "ownership"]:
        argv = [*argv[:3], *argv[4:]]
    return any(_head_accepts(h, argv, enums) >= _command_words(argv) for h in heads)


def _keywords(argv):
    return [t for t in argv if t and not _value(t) and not t.isdigit()]


# Field names GAM's own source accepts at the pin though the reference omits them; the source is the authority, as for
# `transfer ownership` above. dataowner: CALENDAR_SETTINGS_FIELDS_CHOICE_MAP at 7.52.01 (print_calendar_data_owner).
SOURCE_ONLY_FIELDS = {"dataowner"}


def _is_grammar_word(tok) -> bool:
    """A whole word in the grammar; a comma field list field by field, case-insensitively as GAM reads it."""
    words, lower, _, _ = _grammar()
    if "," in tok:
        return all(f.lower() in lower or f.lower() in SOURCE_ONLY_FIELDS for f in tok.split(","))
    return tok in words


@needs_grammar
def test_required_command_tokens_present():
    # Every keyword any builder can emit is a whole word in the grammar (a comma field list: each
    # field, case-insensitively as GAM reads them). Generated, so an option can't go untracked.
    seen, missing = set(), set()
    for name, argv in builder_argvs():
        for tok in _keywords(argv):
            seen.add(tok)
            if not _is_grammar_word(tok):
                missing.add(f"{name}: {tok}")
    assert {"doit", "eventid", "returnidonly", "notifypassword", "sendupdates"} <= seen
    assert not missing, (
        f"GAM {EXPECTED_GAM_VERSION} command reference lacks keywords our builders emit: "
        f"{sorted(missing)}. A GAM upgrade likely renamed/removed an option — fix commands.py (and the "
        "mock's handler), and re-run the live acceptance pass."
    )


@needs_grammar
def test_builder_commands_match_a_grammar_line():
    # The checker must bite: a renamed verb or noun, or a keyword in a slot's place, matches nothing.
    for wrong in (["user", "<e>", "delete", "calendar", "<c>"], ["calendars", "<c>", "remove", "events"],
                  ["user", "<e>", "vacation", "maybe"], ["update", "group", "<g>", "insert", "<m>"],
                  ["create", "users", "<e>"], ["user", "<e>", "zzz", "delegate", "<d>"],
                  ["update", "group", "<g>", "whocanjoin", "sometimes"], ["update", "group", "<g>", "whocanfly", "true"],
                  ["update", "group", "<g>", "isarchived", "maybe"], ["update", "group", "<g>", "isarchived"],
                  ["csv", "-", "gam", "user", "~User", "zzz", "~signature"], ["csvv", "-", "gam", "user", "<e>", "signature", "<s>"]):
        assert not _matches_grammar(wrong), wrong
    unmatched = {f"{name}: {' '.join(argv[:_command_words(argv)])}"
                 for name, argv in builder_argvs() if name not in SUFFIXES and not _matches_grammar(argv)}
    assert not unmatched, (
        f"no `gam …` line in the GAM {EXPECTED_GAM_VERSION} reference starts like these builder "
        f"commands: {sorted(unmatched)}. A GAM upgrade likely renamed/moved a sub-command."
    )


# --- what the suite really sent the mock (plan T7, lite) -----------------------------------------
# conftest.py records every argv each test sends the mock `gam` and hands the distinct ones to
# `unshaped_argv` when the session ends. The grammar matcher above needs to know which tokens are values;
# a recorded argv doesn't say, so each is traced to the shape that emits it — a builder's placeholder argv,
# or a Builder catalog read's — whose literals are its keywords. An argv no shape accounts for is a
# finding in itself (invariant #1: every GAM argv comes from a GAMCommands builder).

MOCK_TRIGGERS = {"MOCKFAIL", "MOCKSLEEP"}   # the mock's own test verbs (mock_gam.sh), not GAM commands


def _pattern(tok):
    """A shape token to match a sent one: a `<param>` stands for any value (`group:<scope>` too)."""
    if not _value(tok):
        return tok
    return re.compile("".join(".*" if p[:1] == "<" else re.escape(p) for p in re.split(r"(<[^<>]*>)", tok) if p),
                      re.S)


def _fits(argv, pattern) -> bool:
    return len(argv) == len(pattern) and all(
        p == a if isinstance(p, str) else p.fullmatch(a) for p, a in zip(pattern, argv, strict=True))


@functools.lru_cache(maxsize=None)
def _shapes():
    """Every argv shape the app emits: each builder's, and each Builder catalog read's with every optional
    slot given and omitted (curated catalog commands call the builders). {length: [(name, shape, pattern)]}"""
    from gamgui.core.catalog import load_catalog

    shapes = [(name, ["<id>" if t in VALIDATED_VALUES else t.replace(SEARCH_ADDRESS, "<user>") for t in argv])
              for name, argv in builder_argvs()]
    for c in load_catalog().commands:
        if c.buildable and c.id.startswith("raw."):
            optional = [s.key for s in c.slots if not s.required]
            for given in itertools.product((True, False), repeat=len(optional)):
                keys = {s.key for s in c.slots if s.required} | {k for k, g in zip(optional, given, strict=True) if g}
                shapes.append((c.id, c.build({k: f"<{k}>" for k in keys})))
    by_len: dict = {}
    for name, argv in shapes:
        by_len.setdefault(len(argv), []).append((name, tuple(argv), [_pattern(t) for t in argv]))
    return by_len


@functools.lru_cache(maxsize=None)
def _offers_todrive(shape) -> bool:
    lines, argv = GAM_COMMANDS_REF.read_text(errors="replace").splitlines(), list(shape)
    _, _, _, enums = _grammar()
    return any(line.startswith("gam ") and _head_accepts(line.split()[1:], argv, enums) >= _command_words(argv)
               and "todrive" in _stanza(lines, i) for i, line in enumerate(lines))


@functools.lru_cache(maxsize=None)
def _shape_problem(shape, todrive: bool) -> str:
    if not _matches_grammar(list(shape)):
        return f"no `gam …` line starts like `{' '.join(shape[:_command_words(shape)])}`"
    missing = [t for t in _keywords(shape) if not _is_grammar_word(t)]
    if missing:
        return f"not a word in the grammar: {missing}"
    if todrive and not _offers_todrive(shape):
        return "`todrive` after a command whose grammar line doesn't take it"
    return ""


def _argv_problem(argv) -> str:
    # A Builder export is a read plus GAMCommands.todrive_args: split at each `todrive`, and each side must
    # be a shape. Any reading that passes the grammar clears the argv.
    problem = "no GAMCommands builder or Builder read emits this shape, so its keywords can't be told from its values"
    if len(argv) > 3 and tuple(argv[:2]) == ("update", "group") and _group_attributes_ok(list(argv[3:])):
        return ""   # a group's settings: each pair a word `<GroupAttribute>` defines and a value it takes, so none is unsure
    by_len = _shapes()
    for cut in [len(argv)] + [i for i, a in enumerate(argv) if a == "todrive"]:
        head, tail = argv[:cut], argv[cut:]
        fits = [shape for name, shape, pat in by_len.get(len(head), ()) if name not in SUFFIXES and _fits(head, pat)]
        if not fits:
            continue
        if tail and not any(name in SUFFIXES and _fits(tail, pat) for name, _, pat in by_len.get(len(tail), ())):
            problem = "a `todrive` tail GAMCommands.todrive_args doesn't emit"
            continue
        problems = [_shape_problem(shape, bool(tail)) for shape in fits]
        if "" in problems:
            return ""
        problem = problems[0]
    return problem


def unshaped_argv(sent) -> list:
    """``sent`` maps each distinct argv (a tuple) to the first test that sent it; the ones the grammar
    doesn't vouch for, one line each, naming the test. Empty when the grammar isn't vendored."""
    if not GAM_COMMANDS_REF.exists():
        return []

    def show(argv):
        return " ".join(shlex.quote(a if len(a) <= 40 else a[:37] + "...") for a in argv)

    return sorted(f"{test}: gam {show(argv)}\n    -> {problem}" for argv, test in sent.items()
                  if not MOCK_TRIGGERS & set(argv[:1]) and (problem := _argv_problem(argv)))


@needs_grammar
def test_the_sent_argv_sweep_bites():
    C, a = GAMCommands, "alice@example.com"
    good = [C.set_signature(a, "Best,\nAlice"), C.add_calendar_acl(a, "group:sales@example.com", "writer"),
            C.print_delegates(a) + C.todrive_args("example.com - Delegates"), C.print_users() + C.todrive_args(),
            ["print", "groups"], ["user", a, "print", "backupcodes"],   # Builder catalog reads
            ["MOCKFAIL", "scope"]]
    assert unshaped_argv({tuple(argv): "t" for argv in good}) == []
    good.append(C.update_group_settings("sales@example.com", {"whocanjoin": "invited_can_join", "isarchived": "false"}))
    assert unshaped_argv({tuple(argv): "t" for argv in good}) == []
    bad = {("user", a, "vacation", "on", "subject", "S"): "no GAMCommands builder",     # hand-built
           ("update", "group", "sales@example.com", "whocanjoin", "sometimes"): "no GAMCommands builder",
           ("update", "group", "sales@example.com", "isarchived", "false", "whocanjoin"): "no GAMCommands builder",
           (*C.show_vacation(a), *C.todrive_args()): "doesn't take it",
           (*C.info_user(a), *C.todrive_args("T")): "doesn't take it",
           (*C.print_users(), "todrive"): "todrive_args doesn't emit",   # GAM would open a browser (plan F4)
           (*C.print_users(), "todrive", "tdshare", "x@example.com", "writer"): "todrive_args doesn't emit",
           (*C.print_users(), "todrive", "tduser", "boss@example.com", "tdnobrowser", "true", "tdnoemail", "true"):
               "todrive_args doesn't emit"}
    for argv, why in bad.items():
        [found] = unshaped_argv({argv: "tests/test_x.py::t"})
        assert found.startswith("tests/test_x.py::t: gam ") and why in found, found
    # And a shape itself is held to the builder contract's two checks.
    assert "no `gam …` line" in _shape_problem(("user", "<e>", "zzz", "delegate", "<d>"), False)
    assert "not a word" in _shape_problem(("print", "users", "queryy", "<q>"), False)


@needs_grammar
def test_catalog_matches_grammar():
    # The committed command catalog (Builder data) must be regenerated when GAM is bumped:
    # its version + command count must equal a fresh parse of the vendored grammar.
    import json

    from gamgui.core.catalog.parser import parse_grammar

    cat_json = ROOT / "gamgui" / "resources" / "gam7" / "command_catalog.json"
    if not cat_json.exists():
        pytest.skip("command_catalog.json not generated")
    data = json.loads(cat_json.read_text())
    fresh = parse_grammar(GAM_COMMANDS_REF.read_text(errors="replace"))
    assert data["version"] == EXPECTED_GAM_VERSION, "regenerate command_catalog.json (scripts/build_command_catalog.py)"
    assert len(data["commands"]) == len(fresh), "command_catalog.json is stale — regenerate it after the GAM bump"


# GAM options that write a command's output to a local file (or pick where it lands).
_LOCAL_FILE_OPTIONS = {"targetfolder", "targetname", "drivedir", "downloadfile", "saveattachments"}


def _stanza(lines, i):
    """Grammar line ``i`` (a `gam …` head) with its indented continuation lines, as one string."""
    out = [lines[i]]
    for line in lines[i + 1:]:
        if not line[:1].isspace() or not line.strip():
            break
        out.append(line)
    return " ".join(out)


@needs_grammar
def test_the_download_verb_is_what_saves_a_local_file():
    """The sensitive-read audit flags downloads by GAM's verb (catalog.DOWNLOAD_VERB), not a hand list
    (review F4/F27). Both halves of that rule, against the grammar: every `get` stanza takes
    `targetfolder <FilePath>` (it saves a file — to GAM's drive_dir when none is given), and no other
    buildable read can reach a local-file option, because the read builder drops an entry's optional
    groups (`info cros … [downloadfile …]`, `show messages … [saveattachments …]`)."""
    from gamgui.core.catalog import load_catalog
    from gamgui.core.catalog.catalog import DOWNLOAD_VERB
    from gamgui.core.connectors.base import RiskLevel

    lines = GAM_COMMANDS_REF.read_text(errors="replace").splitlines()
    heads = [i for i, line in enumerate(lines) if line.startswith("gam ")]
    gets = [i for i in heads if DOWNLOAD_VERB in lines[i].split()]
    assert gets and all("targetfolder" in _stanza(lines, i) for i in gets), [lines[i] for i in gets]
    for c in load_catalog().commands:
        if not (c.buildable and c.risk == RiskLevel.READ_ONLY and c.id.startswith("raw.")):
            continue
        n = int(c.id.split(".")[1])
        assert c.raw_syntax.split() == _stanza(lines, n).split(), c.id   # the id is the entry's first line
        argv = c.build({s.key: f"<{s.key}>" for s in c.slots})
        if c.verb == DOWNLOAD_VERB:
            assert c.sensitive, c.raw_syntax
        else:
            assert not _LOCAL_FILE_OPTIONS & set(argv), (c.raw_syntax, argv)


def test_calendar_acl_roles_match_grammar_and_mock():
    # The builders validate against CALENDAR_ACL_ROLES; the strict mock must reject exactly the same
    # set, and (when vendored) the grammar's every <CalendarACLRole> definition must equal it.
    import re

    from gamgui.core.gam.commands import CALENDAR_ACL_ROLES

    mock = (ROOT / "tests" / "fixtures" / "mock_gam.sh").read_text()
    assert f'ACL_ROLES="{"|".join(CALENDAR_ACL_ROLES)}"' in mock
    if GAM_COMMANDS_REF.exists():
        defs = re.findall(r"<CalendarACLRole> ::=\s*(\S+)", GAM_COMMANDS_REF.read_text(errors="replace"))
        assert defs and {tuple(d.split("|")) for d in defs} == {CALENDAR_ACL_ROLES}


def test_pinned_version_consistent():
    # Committed sources of the pin must agree. (The vendored VERSION file is checked in the gam-compat
    # CI step instead — after a real fetch — since locally it may be a placeholder.)
    fetch = (ROOT / "scripts" / "fetch_gam.sh").read_text()
    assert f'TAG="v{EXPECTED_GAM_VERSION}"' in fetch, "scripts/fetch_gam.sh TAG must match EXPECTED_GAM_VERSION"

    mock = (ROOT / "tests" / "fixtures" / "mock_gam.sh").read_text()
    assert EXPECTED_GAM_VERSION in mock, "mock_gam.sh must echo EXPECTED_GAM_VERSION"


# The connector functions that may record() or run a write outside `_run_write`, each with its reason.
AUDITED_OUTSIDE_RUN_WRITE = {
    "create_onboarding_runbook": "a two-step tasklist build; records `onboard_runbook` itself",
    "audit_sequence_export": "a Builder sequence written as a gam batch file (roadmap 5.3): records "
                             "`sequence_export`, runs no gam",
}
# Reads that record() — never the output (plan S9, operator decision D3).
AUDITED_READS = {
    "catalog_read": "records every Builder read: `read`, or `sensitive_read` for a sensitive command "
                    "(SECRET_READS, DOWNLOAD_VERB) — the command, domain, origin and row count",
    "audit_sensitive_csv": "records `sensitive_csv_export` for the CSV download of a sensitive read's "
                           "result — no GAM call",
    "audit_read": "records every audit-run step (plan F3): `read` of origin `audit_run`, the run and step, the "
                  "domain and the row count — never the output",
}
# Functions that run an argv the tripwire can't trace to one builder, each proven a read another way.
READ_BY_CONTRACT = {
    "catalog_read": "refuses a non-READ_ONLY catalog command "
                    "(test_builder.py::test_catalog_read_and_export_refuse_a_write_command)",
    "audit_read": "runs only a `print` read without `todrive`, built by core/audit_runs.step_argv "
                  "(test_audit_runs.py::test_an_audit_read_refuses_anything_but_a_print_read_before_gam_runs)",
}


# Audit records written outside the connector: local changes that run no gam, so they have no
# _run_write to go through. Each names its function; a new one elsewhere fails below.
AUDITED_OUTSIDE_CONNECTOR = {
    ("gamgui/core/setup.py", "remove_domain"): "Setup's Remove deletes a domain's Keychain credentials",
    ("gamgui/web/routes/lifecycle.py", "offboard_run"): "`offboard_plan`: the steps left out of an offboarding",
    ("gamgui/web/routes/incident.py", "secure_apply"): "`incident_secure`: the steps one Secure run planned",
    ("gamgui/web/routes/closeout.py", "apply"): "`closeout`: the steps one Close Out run planned",
    ("gamgui/web/routes/roster.py", "_keep"): "`roster_import`: a SIS roster (student data) kept on this computer, from an "
                                               "export or a mapped spreadsheet — counts, "
                                               "never rows",
    ("gamgui/web/routes/roster.py", "purge"): "`roster_purge`: the kept roster deleted from this computer",
    ("gamgui/web/routes/roster.py", "handover"): "`roster_handover`: the change list handed over as files run outside "
                                                 "GamGUI — counts, never rows",
}


def test_every_audit_record_names_its_domain():
    """F1: every record says which domain it belongs to (``extra.domain``), so the Audit screen can
    filter by it and an audit run's reads file under the tenant they read. Every ``audit.record(``
    in the app passes ``domain=``, a record written without one being unknown, never some domain."""
    import ast
    missing = []
    for path in sorted((ROOT / "gamgui").rglob("*.py")):
        src = path.read_text()
        if ".record(" not in src:
            continue
        for node in ast.walk(ast.parse(src)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "record"
                    and "audit" in ast.unparse(node.func.value)
                    and not any(k.arg == "domain" for k in node.keywords)):
                missing.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not missing, f"audit.record() without domain=: {missing}"


def test_audit_record_outside_the_connector_only_in_its_allowlist():
    """The connector test below sees one file; a record written anywhere else in the package would
    slip past it (Setup's Remove was the first). Every ``audit.record(`` outside the connector must
    sit in a function named in ``AUDITED_OUTSIDE_CONNECTOR``, so a new one is a decision, not an accident."""
    import ast
    offenders = []
    for path in sorted((ROOT / "gamgui").rglob("*.py")):
        rel = str(path.relative_to(ROOT))
        if rel in ("gamgui/core/connectors/gam_connector.py", "gamgui/core/audit.py"):
            continue
        src = path.read_text()
        if "audit.record(" not in src:
            continue
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                own = [n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                       and n.func.attr == "record" and "audit" in ast.unparse(n.func.value)]
                if own and (rel, node.name) not in AUDITED_OUTSIDE_CONNECTOR:
                    offenders.append(f"{rel}:{node.name}")
    assert not offenders, f"audit.record() outside the connector and its allowlist: {sorted(set(offenders))}"
    for rel, fn in AUDITED_OUTSIDE_CONNECTOR:
        assert f"def {fn}(" in (ROOT / rel).read_text(), f"stale allowlist entry {rel}:{fn}"


def test_audit_record_only_in_run_write_or_allowlist():
    """Invariant #2: every ``self.audit.record(`` in the connector is inside ``_run_write`` or a small,
    named allowlist of documented non-chokepoint audited paths. A NEW audited write path outside them
    fails here — surfacing a mutation that skipped ChangePreview -> guard.evaluate."""
    import ast
    src = (ROOT / "gamgui" / "core" / "connectors" / "gam_connector.py").read_text()
    allow = {"_run_write", *AUDITED_OUTSIDE_RUN_WRITE, *AUDITED_READS}
    offenders = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            seg = ast.get_source_segment(src, node) or ""
            if "self.audit.record(" in seg and node.name not in allow:
                offenders.append(node.name)
    assert not offenders, (
        "audit.record() outside _run_write / the allowlist — a mutation may be skipping the "
        "ChangePreview->guard chokepoint (invariant #2): {}".format(sorted(set(offenders))))


def _own_calls(fn):
    """The calls in ``fn``'s own body — a nested def/lambda is its own scope, counted on its own."""
    import ast
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            yield node
        stack.extend(ast.iter_child_nodes(node))


def _builder_of(node, fn):
    """The ``GAMCommands`` builder an argv expression comes from: a direct call, or a local assigned
    exactly once from one. None when it can't be traced."""
    import ast
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "GAMCommands"):
        return node.func.attr
    if isinstance(node, ast.Name):
        values = [n.value for n in ast.walk(fn) if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == node.id for t in n.targets)]
        if len(values) == 1:
            return _builder_of(values[0], fn)
    return None


def test_every_run_authenticated_call_is_the_chokepoint_or_a_read():
    """Invariant #2 (plan Q6): ``runner.run_authenticated`` is how every credentialed GAM call runs, so
    each call site must be one of: ``_run_write``; a named, hand-audited path; a function proven a read
    another way (``READ_BY_CONTRACT``); or a read — its argv traced to a builder classified as a read in
    ``tests/test_mock_gam.py`` and not taking the write lock. The audit.record() tripwire above can't
    see a write that is simply never audited (the Builder's todrive export, and once reset_password's
    follow-up sign-out); this one can."""
    import ast

    from .test_mock_gam import READS

    allowed = {"_run_write", *AUDITED_OUTSIDE_RUN_WRITE, *READ_BY_CONTRACT}
    offenders, seen, expected = [], 0, 0
    for path in sorted((ROOT / "gamgui").rglob("*.py")):
        src = path.read_text()
        expected += src.count(".run_authenticated(")
        for fn in ast.walk(ast.parse(src)):
            if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            for call in _own_calls(fn):
                if not (isinstance(call.func, ast.Attribute) and call.func.attr == "run_authenticated"):
                    continue
                seen += 1
                if fn.name in allowed:
                    continue
                argv = call.args[1] if len(call.args) > 1 else next(
                    (k.value for k in call.keywords if k.arg == "argv"), None)
                builder = _builder_of(argv, fn)
                serialized = any(k.arg == "serialize" and not (isinstance(k.value, ast.Constant)
                                                               and k.value.value is False)
                                 for k in call.keywords)
                if builder not in READS or serialized:
                    offenders.append(f"{path.relative_to(ROOT)}::{fn.name} ({builder or 'untraced argv'})")
    assert seen == expected, "a run_authenticated( call outside any function body escaped the scan"
    assert not offenders, (
        "run_authenticated() with a write, an untraceable argv or the write lock, outside _run_write and "
        "the named allowlists — route the mutation through _run_write (invariant #2): {}".format(offenders))


# The only functions that may spawn gam (`GAMRunner._exec`): `run_authenticated`'s body, which wraps
# the call in EphemeralConfig and is policed above, and `version`, which needs no credentials.
SPAWNS_GAM = {("gamgui/core/gam/runner.py", "_do"), ("gamgui/core/gam/runner.py", "version"),
              ("gamgui/core/gam/runner.py", "run_any_exit")}   # reads only: tests/test_phishing.py holds its callers


def test_gam_is_spawned_only_through_run_authenticated_or_version():
    """The run_authenticated tripwire above sees only calls to ``run_authenticated``. A side door to
    ``_exec`` — ``run_in_cfgdir`` ran any argv against any dir, with no caller in the app — would
    run a write it never sees, and hand gam a dir EphemeralConfig never wipes."""
    import ast

    offenders, seen, expected = [], 0, 0
    for path in sorted((ROOT / "gamgui").rglob("*.py")):
        src, rel = path.read_text(), str(path.relative_to(ROOT))
        expected += src.count("._exec(")
        for fn in ast.walk(ast.parse(src)):
            if isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
                for call in _own_calls(fn):
                    if isinstance(call.func, ast.Attribute) and call.func.attr == "_exec":
                        seen += 1
                        if (rel, fn.name) not in SPAWNS_GAM:
                            offenders.append(f"{rel}::{fn.name}")
    assert seen == expected, "an _exec( call outside any function body escaped the scan"
    assert not offenders, f"gam spawned outside run_authenticated/version: {offenders}"
