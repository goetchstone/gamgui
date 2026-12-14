"""Offboarding routine — the ordered sequence of steps applied to a departing user.

Each step reuses an existing connector mutation. The "timer" is the last step: a reminder event on
the manager's calendar, so there is NO app-side scheduler or persisted state. Building the step list
is pure (and testable); ``run_offboard`` executes it into the progress record the web route guards,
starts and polls.
"""

from __future__ import annotations

import html
import logging
import re
import shlex
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Awaitable, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

from .audit import redact_argv
from .bulk import stop_requested
from .gam.commands import GAMCommands
from .gam.errors import GAMError
from .gam.models import GAMUser
from .gam.runner import DOMAIN_WIDE_TIMEOUT

logger = logging.getLogger(__name__)

# A step that raised something other than a GAM error: our words, the exception goes to the log.
_STEP_FAILED = "Something went wrong talking to GAM."

if TYPE_CHECKING:
    from .connectors.gam_connector import GAMConnector

DEFAULT_SUBJECT = "{employee} is no longer with the company"
DEFAULT_MESSAGE = (
    "Thank you for your email. {employee} is no longer with the company. "
    "For assistance, please reach out to {manager}, who will be glad to help or direct your message "
    "to the appropriate person. We appreciate your understanding."
)


# The combined <DataTransferServiceList>: ONE transfer, one argv element (a second same-user one 409s).
TRANSFER_SERVICES = "drive,calendar"
# Every Drive file the leaver owns, private and shared: left to the API's default, files they had
# shared might stay behind — and be lost when the account is deleted.
TRANSFER_PRIVACY = "all"
# What the transfer can move (grammar `<DataTransferService>`), in the order it's always sent, and its name in words.
# Drive and Calendar by default, which is TRANSFER_SERVICES: the default routine sends the same argv, byte for byte.
SERVICE_CHOICES: Tuple[Tuple[str, str], ...] = (("drive", "Drive"), ("calendar", "Calendar"), ("lookerstudio", "Looker Studio"))
DEFAULT_SERVICES: FrozenSet[str] = frozenset({"drive", "calendar"})


# The auto-reply's end (roadmap 3.4, plan P1.4): a day, held as that date from the preview to the run, never "N days from
# whenever it runs". GAM sends the start of that day in this computer's time zone (getYYYYMMDD: `time.mktime(...) * 1000`, read
# from the vendored build), so the reply stops as the day begins, and today's would switch it off as it's set: the first
# day is tomorrow. Ten years is the far end, against a typo in the year.
AUTOREPLY_END_MAX_DAYS = 3653


def autoreply_end_problem(value: str, today: date) -> str:
    """Why ``value`` can't end the auto-reply, in words; "" for an empty value (it never ends) or a good YYYY-MM-DD."""
    value = value.strip()
    if not value:
        return ""
    try:
        end = date.fromisoformat(value)
    except ValueError:
        return f"The auto-reply's end “{value}” isn't a date: pick one, or leave it empty for no end."
    if len(value) != 10:
        return f"The auto-reply's end “{value}” isn't a date: pick one, or leave it empty for no end."
    if end <= today:
        return "The auto-reply's end has to be after today: Google switches it off at the start of that day."
    if end > today + timedelta(days=AUTOREPLY_END_MAX_DAYS):
        return "The auto-reply's end is more than ten years away: check the year, or leave it empty for no end."
    return ""


def needs_manager(done: FrozenSet[str], not_applicable: FrozenSet[str], added: FrozenSet[str], recipient: str) -> List[str]:
    """The steps that will run and act on the manager, by name, in run order: the delegate, the auto-reply (it names them
    as the contact), the reminder, and the transfer and the secondary-calendars hand-over when nobody else takes them.
    Empty: this offboarding needs no manager (roadmap 3.4, plan P1.3)."""
    skipped = done | not_applicable
    keys = {k for k in ("delegate", "vacation", "reminder") if k not in skipped}
    if not recipient.strip():
        keys |= {k for k in ("transfer",) if k not in skipped}
        keys |= {k for k in ("secondary_calendars",) if k in added and k not in done}
    return [STEP_NAMES[k] for k in RUN_ORDER if k in keys]


def transfer_services(chosen: Iterable[str]) -> str:
    """The <DataTransferServiceList> for ``chosen``, in SERVICE_CHOICES order: one argv element. ValueError for none, or for
    one GAM doesn't transfer."""
    chosen = set(chosen)
    if not chosen:
        raise ValueError("pick at least one service to transfer, or leave the transfer out")
    if unknown := chosen - {key for key, _ in SERVICE_CHOICES}:
        raise ValueError(f"{sorted(unknown)[0]!r} isn't a service the transfer moves")
    return ",".join(key for key, _ in SERVICE_CHOICES if key in chosen)


def services_named(chosen: Iterable[str]) -> str:
    """``chosen`` in words, in SERVICE_CHOICES order: "Drive & Calendar", "Drive, Calendar & Looker Studio"."""
    names = [name for key, name in SERVICE_CHOICES if key in set(chosen)]
    return " & ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " & " + names[-1]

# What each step needs to have succeeded before it runs — a failed step stops the steps that rely on
# it rather than half-offboarding the account (the runbook's "When a step fails" table):
#   - the reset gates everything: nothing announces the departure or moves data while the account can
#     still sign in, and a first-step failure usually means every later step would fail too;
#   - the delegate is the first write to the manager, who also receives the auto-reply's contact
#     line, the transfer and the reminder, so it gates those;
#   - the reminder asks the manager to approve deletion, and deleting before the transfer loses the
#     leaver's files for good — so no transfer, no reminder.
# Revoking access (sessions, app passwords, tokens), turning off forwarding, the auto-reply and the
# calendar sweep gate nothing: their failure is reported (✗, and the run isn't "complete") and the
# routine goes on. The sweep needs only the reset — it takes the leaver off colleagues' calendars and
# never touches the manager, so a failed delegate is no reason to leave those shares in place. The revoke and the forwarding run straight after the reset, before anything is
# handed over, so a failed delegate can't stop them; they don't gate the hand-over either — the reset
# has already stopped new sign-ins, and the likeliest cause (a missing scope) would otherwise strand
# the mailbox with no delegate.
REQUIRES: Dict[str, Tuple[str, ...]] = {
    "password": (),
    "revoke": ("password",),
    "forward": ("password",),
    "delegate": ("password",),
    "vacation": ("password", "delegate"),
    "transfer": ("password", "delegate"),
    "calacls": ("password",),
    "reminder": ("password", "delegate", "transfer"),
    # The added steps need the reset, and gate nothing.
    "clear_recovery": ("password",),
    "forwarding_filters": ("password",),
    "imap_off": ("password",),
    "pop_off": ("password",),
    "secondary_calendars": ("password",),
    "hide_from_directory": ("password",),
}
# The routine every offboarding runs. The steps below it run only when added.
ROUTINE: Tuple[str, ...] = ("password", "revoke", "forward", "delegate", "vacation", "transfer", "calacls", "reminder")
# Steps an operator may add, off by default, in run order. With none added the routine is the eight, byte for byte.
ADDABLE_STEPS: Tuple[str, ...] = ("clear_recovery", "forwarding_filters", "imap_off", "pop_off", "secondary_calendars",
                                  "hide_from_directory")
RUN_ORDER: Tuple[str, ...] = ("password", "clear_recovery", "revoke", "forward", "forwarding_filters", "imap_off", "pop_off",
                              "delegate", "vacation", "transfer", "secondary_calendars", "calacls", "reminder",
                              "hide_from_directory")
# What each is for, said beside its switch.
ADDED_NOTES = {
    "clear_recovery": "So “Forgot password?” can't send a code to their own phone or address and undo the reset. The old "
                      "values aren't kept.",
    "forwarding_filters": "Deletes each Gmail filter that forwards their mail: turning forwarding off doesn't stop those. The "
                          "whole filter goes, with its other actions.",
    "imap_off": "Belt and braces: the reset and the sign-out already cut off the mail apps they had. With IMAP off, none can "
                "download their mail over IMAP.",
    "pop_off": "Belt and braces, as IMAP: no mail app can download their mail over POP. Mail already downloaded stays where it "
               "is; nothing in Gmail is deleted.",
    "secondary_calendars": "Makes the manager (or the transfer's recipient) the owner of each secondary calendar they own: Google deletes those with the "
                           "account, and the transfer doesn't move them. GAM looks each one up as you, so one not shared with "
                           "you fails and says so, and the rest still go.",
    "hide_from_directory": "Colleagues stop being offered their address; mail to it still arrives. Google can take up to a day.",
}
# The steps an operator may leave out of an offboarding ("doesn't apply"): the hand-over, the sweep and
# the reminder, for an org that doesn't delegate a leaver's mailbox, set an auto-reply or move their data
# (plan 2026-10-02). The reset, the sign-out and forwarding off are the minimum lock: they always run.
OPTIONAL_STEPS: Tuple[str, ...] = ("delegate", "vacation", "transfer", "calacls", "reminder")
# What leaving each one out costs, said in the preview beside it.
NOT_APPLICABLE_COST = {
    "delegate": "Nobody is given access to the leaver's mailbox.",
    "vacation": "No auto-reply: people who email the leaver get no notice.",
    "transfer": "Drive files and calendars are not transferred: deleting the account loses them.",
    "calacls": "Colleagues' calendars stay shared with the leaver's address.",
    "reminder": "No reminder: nothing prompts the account's deletion later.",
}


def left_out_line(not_applicable: FrozenSet[str]) -> str:
    """The one sentence naming the steps left out, in run order — the run log's and the audit's."""
    return "Doesn't apply, left out: " + ", ".join(STEP_NAMES[k] for k in OPTIONAL_STEPS if k in not_applicable)


def effective_requires(key: str, not_applicable: FrozenSet[str] = frozenset()) -> Tuple[str, ...]:
    """``REQUIRES[key]`` with each step that doesn't apply replaced by that step's own requirements:
    leaving the delegate out means the auto-reply and the transfer need only the reset, not that they
    can't run. A step that doesn't apply never counts as succeeded (unlike one ticked as already done),
    so it can't satisfy a dependency itself. With nothing left out this is ``REQUIRES[key]``."""
    out: List[str] = []
    for req in REQUIRES[key]:
        for r in (effective_requires(req, not_applicable) if req in not_applicable else (req,)):
            if r not in out:
                out.append(r)
    return tuple(out)


# The steps as the form's "already done" boxes name them (a re-run skips a ticked step).
STEP_NAMES = {"password": "Reset password", "revoke": "Revoke access & sign out", "forward": "Turn off forwarding",
              "delegate": "Set delegate", "vacation": "Auto-reply", "transfer": "Transfer Drive & Calendar",
              "calacls": "Remove from everyone's calendars", "reminder": "Manager reminder",
              "clear_recovery": "Clear recovery email & phone", "forwarding_filters": "Remove filters that forward",
              "imap_off": "Turn off IMAP", "pop_off": "Turn off POP", "secondary_calendars": "Hand over secondary calendars",
              "hide_from_directory": "Hide from the directory"}

# GAM's own password generators (grammar <UserBasicAttribute>): keywords, not secrets, so shown as-is.
_PASSWORD_KEYWORDS = frozenset({"random", "uniquerandom", "blocklogin", "prompt", "uniqueprompt"})


def _quote(arg: str) -> str:
    # shlex.quote spells an apostrophe '"'"' — POSIX double quotes read far better for prose.
    if "'" not in arg:
        return shlex.quote(arg)
    return '"' + re.sub(r'([\\"$`])', r"\\\1", arg) + '"'


def command_line(argv: Sequence[str]) -> str:
    """``argv`` as the gam command the operator reads before a run. Shell-quoted so each element's
    bounds show (a subject with spaces is ONE argument) — display only, never run by a shell. A value
    after a sensitive key is masked as the audit log masks it, except GAM's own password keywords."""
    masked = redact_argv(argv)
    shown = [raw if i and argv[i - 1].lower() == "password" and raw in _PASSWORD_KEYWORDS else m
             for i, (raw, m) in enumerate(zip(argv, masked, strict=True))]
    return "gam " + " ".join(_quote(a) for a in shown)


def fill_autoreply(text: str, employee: str, manager: str) -> str:
    """Substitute {employee} (the departing person) and {manager}/{contact} (who to reach instead)."""
    return ((text or "")
            .replace("{employee}", employee)
            .replace("{manager}", manager)
            .replace("{contact}", manager))


def autoreply_html(text: str) -> str:
    """The auto-reply text as the HTML body GAM sends (`html`), so senders read what the preview shows.

    In HTML a raw line break is only a space, and GAM turns just the two characters ``\\n`` into
    ``<br/>`` (setVacation) — so each line break becomes ``<br/>``, ``&``/``<``/``>`` are escaped (the
    operator typed text, not markup) and a backslash is ``&#92;`` (a typed ``\\n`` stays text)."""
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "<br/>".join(html.escape(line, quote=False).replace("\\", "&#92;") for line in lines)


class _BodyText(HTMLParser):
    """Collects an HTML body's text: ``<br>`` is a line break, a ``<div>``/``<p>`` edge starts a line."""

    def __init__(self) -> None:
        super().__init__()   # convert_charrefs: the text arrives unescaped
        self.out: List[str] = []

    def _new_line(self) -> None:
        if self.out and not self.out[-1].endswith("\n"):
            self.out.append("\n")

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "br":
            self.out.append("\n")
        elif tag in ("div", "p", "li"):
            self._new_line()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("div", "p", "li"):
            self._new_line()

    def handle_data(self, data: str) -> None:
        self.out.append(data)


# What marks a body as HTML: a tag in an email's vocabulary written as a tag (a name, then only
# ``name=value`` attributes — so "a <b and c> d" is text), or an entity that stands for something.
_BODY_TAG = re.compile(
    r"</?(?:a|b|blockquote|body|br|center|code|del|div|em|font|h[1-6]|head|hr|html|i|img|ins|li|meta|ol|"
    r"p|pre|s|small|span|strike|strong|style|sub|sup|table|tbody|td|th|thead|tr|tt|u|ul)"
    r"""(?:\s+[a-z][\w:-]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'<>=`]+))*\s*/?>""",
    re.IGNORECASE)
_BODY_ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);")


def _looks_like_html(body: str) -> bool:
    return bool(_BODY_TAG.search(body)) or any(
        html.unescape(m.group()) != m.group() for m in _BODY_ENTITY.finditer(body))


def autoreply_text(body: str) -> str:
    """The inverse of ``autoreply_html``, for a form pre-filled from ``show vacation`` — which prints the
    stored body as it is, HTML or plain text, and doesn't say which (review 2: R10).

    An HTML body (a tag, or an entity, in it): each ``<br>`` back to a line break, other tags dropped,
    entities unescaped — so the operator edits the text, and saving it unchanged sends the same body,
    not an escaped copy of its markup. A body written in Gmail (``<div>`` per line) reads the same way.
    Anything else is plain text (Gmail's plain-text mode, or set without ``html``) and is the text
    verbatim: read as HTML, a ``<`` in it started a "tag" and the rest was lost. The form sends either
    back through ``autoreply_html``, so the reply reads the same."""
    if not _looks_like_html(body or ""):
        return (body or "").strip()
    parser = _BodyText()
    parser.feed(body or "")
    parser.close()
    return "".join(parser.out).strip()


@dataclass
class AddressCheck:
    """The directory's verdict on an offboarding's two addresses: errors block it, warnings are shown."""
    user: Optional[GAMUser] = None
    manager: Optional[GAMUser] = None
    recipient: Optional[GAMUser] = None   # who the transfer goes to, when it isn't the manager (roadmap 3.4)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def check_addresses(directory: Sequence[GAMUser], user: str, manager: str,
                    connected_admin: str = "", recipient: str = "") -> AddressCheck:
    """Find the departing user and the manager in the directory, by primary address.

    Unknown is an error: a typo'd manager would have the mailbox, Drive and reminder handed to nobody
    after the password was already reset. So is an alias (the calendar sweep matches ACLs by primary
    address), the same person twice (GAM refuses a transfer to oneself), and the admin GamGUI is
    connected as (``connected_admin``): revoking that account's access deletes GamGUI's own OAuth
    token mid-run, so every step after it would fail."""
    by_email = {u.primary_email.lower(): u for u in directory}
    by_alias = {a.lower(): u for u in directory for a in u.aliases}
    check = AddressCheck()

    def find(addr: str, role: str) -> Optional[GAMUser]:
        found = by_email.get(addr.lower())
        if found is None:
            owner = by_alias.get(addr.lower())
            check.errors.append(
                f"{addr} is an alias of {owner.primary_email} — enter the primary address as the {role}."
                if owner else
                f"{addr} isn't in the directory — check the {role}'s address (an account created in the "
                f"last few minutes shows after Users → Refresh).")
        return found

    # No manager is allowed when no step that runs needs one (needs_manager): then there's nobody to look up.
    check.user, check.manager = find(user, "departing user"), find(manager, "manager") if manager.strip() else None
    # A transfer recipient other than the manager is checked as the manager is: in the directory, by primary address.
    if recipient.strip() and recipient.strip().lower() != manager.strip().lower():
        check.recipient = find(recipient.strip(), "transfer recipient")
    leaver, mgr = check.user, check.manager
    if leaver and connected_admin and leaver.primary_email.lower() == connected_admin.lower():
        check.errors.append(f"GamGUI is connected as {leaver.primary_email}, so it can't offboard that account: "
                            f"revoking its access would delete GamGUI's own authorization partway through. "
                            f"Run the offboarding from another admin's GamGUI setup.")
        return check
    if leaver and mgr and leaver.primary_email.lower() == mgr.primary_email.lower():
        check.errors.append("The departing user and the manager are the same account — enter the manager "
                            "who takes over the mailbox and files.")
        return check
    if leaver and check.recipient and leaver.primary_email.lower() == check.recipient.primary_email.lower():
        check.errors.append("The departing user and the transfer recipient are the same account — GAM refuses a "
                            "transfer to oneself. Enter who takes over the files, or leave it empty for the manager.")
        return check
    if check.recipient and check.recipient.suspended:
        check.warnings.append(f"The transfer recipient {check.recipient.primary_email} is suspended — the transfer "
                              f"will likely fail.")
    if leaver and leaver.is_admin:
        check.warnings.append(
            f"{leaver.primary_email} is a super admin. Offboarding doesn't remove the role — revoke it in the "
            f"Admin console. If GamGUI is connected as this account, “{STEP_NAMES['revoke']}” deletes GamGUI's "
            f"own authorization (its OAuth token) and the later steps fail.")
    elif leaver and leaver.is_delegated_admin:
        check.warnings.append(f"{leaver.primary_email} holds a delegated admin role — offboarding doesn't "
                              f"remove it; revoke it in the Admin console.")
    if leaver and leaver.suspended:
        check.warnings.append(f"{leaver.primary_email} is already suspended — the mailbox steps (delegate, "
                              f"auto-reply) and “{STEP_NAMES['revoke']}” may fail for a suspended account.")
    if mgr and mgr.suspended:
        check.warnings.append(f"The manager {mgr.primary_email} is suspended — the delegate, the Drive & "
                              f"Calendar transfer and the reminder all go to this account and will likely fail.")
    return check


@dataclass
class OffboardStep:
    key: str
    label: str
    summary: str  # human description shown in the preview
    action: Callable[[GAMConnector], Awaitable]  # conn -> awaitable returning a ChangeResult-like object
    # The exact argv(s) ``action`` runs, in order, for the preview. Built from the same GAMCommands
    # builders and values as the connector call (test_offboard_preview_commands_are_what_runs).
    commands: List[List[str]] = field(default_factory=list)
    # Keys of the steps that must have succeeded first; otherwise this one is not run (REQUIRES).
    requires: Tuple[str, ...] = ()

    @property
    def command_lines(self) -> List[str]:
        return [command_line(argv) for argv in self.commands]


@dataclass(frozen=True)
class OwnedCalendar:
    id: str
    label: str


@dataclass(frozen=True)
class ForwardingFilter:
    id: str
    forward: str     # where it sends the mail


@dataclass(frozen=True)
class VaultHold:
    matter: str
    hold: str
    org_unit: str = ""   # the org unit it covers them through, "" for a hold on their account


def owned_calendars_from(records: Iterable[Mapping[str, object]]) -> List[OwnedCalendar]:
    return [OwnedCalendar(id=str(r.get("id") or ""), label=str(r.get("summary") or r.get("id") or ""))
            for r in records if r.get("id")]


def forwarding_filters_from(records: Iterable[Mapping[str, object]]) -> List[ForwardingFilter]:
    """The filters that forward: `forward off` doesn't stop those."""
    found = []
    for r in records:
        action = r.get("action")
        forward = action.get("forward") if isinstance(action, dict) else None
        if r.get("id") and forward:
            found.append(ForwardingFilter(id=str(r["id"]), forward=str(forward)))
    return found


def vault_holds_from(records: Iterable[Mapping[str, object]]) -> List[VaultHold]:
    return [VaultHold(matter=str(r.get("matterName") or ""), hold=str(r.get("name") or ""), org_unit=str(r.get("orgUnitPath") or ""))
            for r in records]


def _named(names: Sequence[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def secondary_calendars_warning(user: str, owned: Sequence[OwnedCalendar]) -> str:
    """The transfer doesn't move them, and Google deletes them with the account."""
    if not owned:
        return ""
    one = len(owned) == 1
    return (f"{user} owns {len(owned)} secondary calendar{'' if one else 's'}: {_named([f'“{c.label}”' for c in owned])}. The Drive "
            f"& Calendar transfer doesn't move {'it' if one else 'them'}, and Google deletes {'it' if one else 'them'} with the "
            f"account: add “{STEP_NAMES['secondary_calendars']}”, or hand {'it' if one else 'each'} over before the account is deleted.")


def secondary_calendars_unread(user: str, reason: str, asked: bool = False) -> str:
    return (f"Couldn't check whether {user} owns secondary calendars ({reason}), so {'none will be handed over' if asked else 'none is listed'}. "
            f"Google deletes the secondary calendars a deleted account owns: check before the account is deleted.")


def vault_holds_warning(user: str, holds: Sequence[VaultHold], transfer_runs: bool) -> str:
    """Google says held data can't be transferred, and a held account can't be deleted."""
    if not holds:
        return ""
    named = _named([f"“{h.hold}” in “{h.matter}”" + (f" (through the org unit {h.org_unit})" if h.org_unit else "") for h in holds])
    held = "a Vault hold" if len(holds) == 1 else f"{len(holds)} Vault holds"
    moved = ", so the Drive & Calendar transfer may move nothing" if transfer_runs else ""
    return f"{user} is under {held}: {named}. Google doesn't transfer held data{moved}, and the account can't be deleted while it's held."


def delete_refusal(user: str, holds: Sequence[VaultHold], owned: Sequence[OwnedCalendar]) -> str:
    """Why the account delete refuses, "" when nothing does (roadmap 2.9, SwiftGamGui's Off3): Google won't delete an
    account on hold, and it deletes the secondary calendars a deleted account owns, events and all, with nothing to
    transfer them from after. Only what a read found: a read that failed is said as unread, never as none."""
    why = []
    if holds:
        named = _named([f"“{h.hold}” in “{h.matter}”" + (f" (through the org unit {h.org_unit})" if h.org_unit else "")
                        for h in holds])
        held = "a Vault hold" if len(holds) == 1 else f"{len(holds)} Vault holds"
        why.append(f"{user} is under {held}: {named}. Google won't delete an account on hold: release it in Google Vault "
                   f"first (that can take a day or two to take effect).")
    if owned:
        one = len(owned) == 1
        why.append(f"{user} owns {len(owned)} secondary calendar{'' if one else 's'}: "
                   f"{_named([f'“{c.label}”' for c in owned])}. Google deletes {'it' if one else 'them'} with the account, "
                   f"events and all: hand {'it' if one else 'each'} over first (Offboard's "
                   f"“{STEP_NAMES['secondary_calendars']}”).")
    return " ".join(why)


def vault_holds_unread(user: str, reason: str, transfer_runs: bool) -> str:
    transfer = "the Drive & Calendar transfer and " if transfer_runs else ""
    return f"Couldn't check {user} for Vault holds ({reason}). A hold stops {transfer}the account's deletion: check in Google Vault."


def build_offboard_steps(
    user: str, manager: str, subject: str, message: str, days: int, today: date,
    notify: str = "", employee_name: str = "", manager_contact: str = "",
    not_applicable: FrozenSet[str] = frozenset(), added: FrozenSet[str] = frozenset(),
    calendars: Sequence[OwnedCalendar] = (), filters: Sequence[ForwardingFilter] = (),
    recipient: str = "", services: Iterable[str] = DEFAULT_SERVICES, autoreply_end: str = "",
    release_resources: bool = False,
) -> List[OffboardStep]:
    """Turn the offboard parameters into the ordered step list (the user's exact sequence).

    ``not_applicable`` are the steps left out of this offboarding (only ``OPTIONAL_STEPS``): every step
    is still returned, for the preview to show, but the others' ``requires`` route around them
    (:func:`effective_requires`) and the reminder doesn't claim a transfer that won't happen. The caller
    runs only the steps not left out. With nothing left out the list is today's, byte for byte.

    ``employee_name`` / ``manager_contact`` are the directory-resolved display forms used only in the
    auto-reply TEXT; the raw ``manager`` email is still what the delegate/transfer/reminder steps act on.

    ``recipient`` takes the transfer and the secondary calendars instead of the manager ("" is the manager), and ``services``
    are what the transfer moves; the privacy level is a Drive parameter, sent only with Drive (GAM refuses it otherwise).
    ``autoreply_end`` (YYYY-MM-DD, checked by :func:`autoreply_end_problem`) is the day the auto-reply stops; "" never.
    """
    if not added <= set(ADDABLE_STEPS):
        raise ValueError(f"only {', '.join(ADDABLE_STEPS)} can be added")
    if not not_applicable <= set(OPTIONAL_STEPS):
        raise ValueError(f"only {', '.join(OPTIONAL_STEPS)} can be left out; the reset, the sign-out and "
                         f"forwarding off always run")
    employee = employee_name or user
    contact = manager_contact or manager
    subject = fill_autoreply(subject, employee, contact)
    message = fill_autoreply(message, employee, contact)
    body = autoreply_html(message)   # what's sent; the preview and the step summary show `message`
    due = today + timedelta(days=days)
    to = recipient.strip() or manager
    services = frozenset(services)
    service_list = transfer_services(services)
    privacy = TRANSFER_PRIVACY if "drive" in services else ""
    if release_resources and "calendar" not in services:
        raise ValueError("releasing the rooms their events booked is part of the Calendar transfer: transfer Calendar too")
    moving = services_named(services)
    transfer_label = ("Transfer Drive & Calendar ownership" if services == DEFAULT_SERVICES
                      else f"Transfer {moving} ownership")
    reminder_summary = f"Offboarding {user}: confirm with IT whether to delete the account"
    moved = ("nothing transferred" if "transfer" in not_applicable
             else f"data + calendars transferred to {manager}" if (to, services) == (manager, DEFAULT_SERVICES)
             else f"{moving} transferred to {to}")
    reminder_desc = (
        f"{user} was offboarded on {today.isoformat()} (password reset; {moved}). When you're sure it's "
        f"safe, tell IT to delete the account."
    )
    start, end = due.isoformat(), (due + timedelta(days=1)).isoformat()
    steps = [
        OffboardStep("password", "Reset password",
                     f"Set {user}'s password to a random one nobody is shown, so the old password stops "
                     f"working (the mailbox stays live)",
                     lambda c: c.reset_password(user),
                     [GAMCommands.reset_password(user)]),
        OffboardStep("revoke", STEP_NAMES["revoke"],
                     f"Sign {user} out of every web and device session, delete their app passwords, "
                     f"invalidate their 2-Step Verification backup codes and revoke every connected app's "
                     f"access (OAuth tokens). 2-Step Verification itself is left on",
                     lambda c: c.revoke_access(user),
                     [GAMCommands.deprovision_user(user)]),
        # Always, not only when the preview saw it on: the leaver can switch it on until the sign-out.
        OffboardStep("forward", STEP_NAMES["forward"],
                     f"Turn off automatic forwarding of {user}'s incoming mail (harmless if it's already off). "
                     f"Gmail filters that forward mail are not changed",
                     lambda c: c.forward_off(user),
                     [GAMCommands.forward_off(user)]),
        OffboardStep("delegate", "Set delegate",
                     f"Give {manager} delegate access to {user}'s mailbox",
                     lambda c: c.add_delegate(user, manager),
                     [GAMCommands.add_delegate(user, manager)]),
        OffboardStep("vacation", "Set auto-responder",
                     f"Auto-reply — “{subject}”: {message}" + (f" (until {autoreply_end})" if autoreply_end else ""),
                     lambda c: c.set_vacation(user, subject, body, end=autoreply_end or None),
                     [GAMCommands.set_vacation(user, subject, body, end=autoreply_end or None)]),
        OffboardStep("transfer", transfer_label,
                     (f"Transfer {user}'s Drive/Docs (private and shared files) and calendars to {manager}"
                      if (to, services) == (manager, DEFAULT_SERVICES) else
                      f"Transfer {user}'s {moving} to {to}" + (" (private and shared Drive files)" if "drive" in services else ""))
                     + ("; the rooms and resources their events booked are released" if release_resources else ""),
                     lambda c: c.transfer_data(user, service_list, to, privacy=privacy, release_resources=release_resources),
                     [GAMCommands.create_datatransfer(user, service_list, to, privacy=privacy,
                                                      release_resources=release_resources)]),
        OffboardStep("calacls", "Remove from everyone's calendars",
                     f"Remove {user}'s access to every active user's primary calendar — one "
                     f"domain-wide call that visits every user, so it can take many minutes (stopped and "
                     f"reported failed after {DOMAIN_WIDE_TIMEOUT / 60:g} min). Secondary calendars "
                     f"shared with {user}, and suspended users' calendars, are not swept",
                     lambda c: c.remove_from_all_calendars(user),
                     [GAMCommands.remove_all_calendar_acls(user)]),
        OffboardStep("reminder", f"{days}-day reminder for {manager or 'the manager'}",
                     f"Add a calendar reminder on {manager}"
                     + (f" (also invites {notify}, who gets an invitation email)" if notify else "")
                     + f" for {due.isoformat()} to confirm deletion",
                     lambda c: c.add_calendar_event(
                         manager, reminder_summary, start, end, description=reminder_desc, attendee=notify),
                     [GAMCommands.add_calendar_event(
                         manager, reminder_summary, start, end, description=reminder_desc, attendee=notify)]),
    ]
    calendar_ids = [c.id for c in calendars]
    filter_ids = [f.id for f in filters]
    adding = {
        "clear_recovery": lambda: OffboardStep(
            "clear_recovery", STEP_NAMES["clear_recovery"],
            f"Empty {user}'s recovery email and phone, so “Forgot password?” can't reach their own. The old values aren't kept",
            lambda c: c.clear_recovery(user), [GAMCommands.clear_recovery(user)]),
        "forwarding_filters": lambda: OffboardStep(
            "forwarding_filters", STEP_NAMES["forwarding_filters"],
            f"Delete {len(filters)} Gmail filter{'' if len(filters) == 1 else 's'} of {user}'s that forward mail, to "
            f"{_named(sorted({f.forward for f in filters}))}. The whole filter goes, with its other actions",
            lambda c: c.delete_filters(user, filter_ids), [GAMCommands.delete_filters(user, filter_ids)]),
        "imap_off": lambda: OffboardStep(
            "imap_off", STEP_NAMES["imap_off"], f"Turn off IMAP for {user}",
            lambda c: c.imap_off(user), [GAMCommands.imap_off(user)]),
        "pop_off": lambda: OffboardStep(
            "pop_off", STEP_NAMES["pop_off"], f"Turn off POP for {user}. Nothing in Gmail is deleted",
            lambda c: c.pop_off(user), [GAMCommands.pop_off(user)]),
        "secondary_calendars": lambda: OffboardStep(
            "secondary_calendars", STEP_NAMES["secondary_calendars"],
            f"Make {to} the owner of {_named([f'“{c.label}”' for c in calendars])}. A failure leaves the rest done",
            lambda c: c.transfer_calendar_ownership(user, calendar_ids, to),
            [GAMCommands.transfer_calendar_ownership(calendar_ids, to)]),
        "hide_from_directory": lambda: OffboardStep(
            "hide_from_directory", STEP_NAMES["hide_from_directory"],
            f"Take {user} out of the Global Address List and autocomplete. Mail to them still arrives",
            lambda c: c.hide_from_directory(user), [GAMCommands.hide_from_directory(user)]),
    }
    steps += [adding[key]() for key in ADDABLE_STEPS if key in added]
    steps.sort(key=lambda step: RUN_ORDER.index(step.key))
    for step in steps:
        step.requires = effective_requires(step.key, not_applicable)
    return steps


async def run_offboard(job, conn, steps: List[OffboardStep], done: FrozenSet[str] = frozenset(),
                       not_applicable: FrozenSet[str] = frozenset()) -> None:
    """Run the steps in order into ``job`` (a ``web/jobs.py`` ``BatchJob``, which the route polls). A
    step whose ``requires`` did not all succeed is not run (logged "–"), so a failed reset or delegate
    stops the routine instead of half-offboarding the account. ``done`` are the steps ticked as
    already done by an earlier run: they satisfy ``requires``. ``not_applicable`` were left out of this
    offboarding: named in the log and ``job.not_applicable``, never counted as succeeded, and not
    "not run" either, so a routine without them can still be complete. Stop (``job.cancel_requested``)
    ends it between steps, never during one; the rest are "not run: stopped"."""
    if not_applicable:
        job.not_applicable.extend(k for k in OPTIONAL_STEPS if k in not_applicable)
        job.log.append("· " + left_out_line(not_applicable))
    succeeded = set(done)
    labels = {s.key: s.label for s in steps}
    handled = 0   # steps fully accounted for (run or deliberately skipped)
    stopped = False
    try:
        for step in steps:
            if stop_requested(job):
                stopped = True
                break
            unmet = [k for k in step.requires if k not in succeeded]
            if unmet:
                job.log.append(f"– {step.label} — not run: “{labels.get(unmet[0], unmet[0])}” didn't succeed")
                job.skipped.append(step.label)
                job.done += 1
                handled += 1
                continue
            job.current = step.label
            try:
                res = await step.action(conn)
                ok = res is None or bool(getattr(res, "ok", True))
                detail = "" if res is None else (getattr(res, "detail", "") or "")
                # Never GAM's line as the headline, even from a result that carries no remediation.
                why = "" if ok else (getattr(res, "remediation", "") or _STEP_FAILED)
            except Exception as exc:  # noqa: BLE001 - a raising step is a failed step, reported like one
                ok = False
                why = exc.remediation if isinstance(exc, GAMError) else _STEP_FAILED
                detail = str(exc) if isinstance(exc, GAMError) else ""
                if not isinstance(exc, GAMError):
                    logger.exception("offboarding step %r raised", step.label)
            # The log line says what to do in words; GAM's own line stays one click away on the
            # finished panel (job.failed), never the headline (roadmap 0.4).
            mark = "✓ " if ok else "✗ "
            job.log.append(mark + step.label + (f" — {why}" if (not ok and why) else ""))
            job.record(step.label, ok, reason=why if not ok else "", detail=detail)
            if ok:
                succeeded.add(step.key)
            handled += 1
    finally:
        # Stopped, or cut off (the app quit mid-run): every step not accounted for is "not run", so the
        # panel can't call a half-done routine complete — or tell the manager about a reminder never added.
        job.interrupted = handled < len(steps) and not stopped
        for i, step in enumerate(steps[handled:]):
            cut = not stopped and i == 0 and job.current == step.label
            why = "not run: stopped" if stopped else ("interrupted before it finished" if cut else "not run: interrupted")
            job.log.append(f"– {step.label} — {why}")
            job.skipped.append(step.label)
        job.finish()
