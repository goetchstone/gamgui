"""User management routes: list/search, detail, and the actions (signature, delegate, suspend).

Reads render full pages; actions are HTMX posts that swap a small result region. Suspend and the
bulk department job go through the guard: preview (resolve + confirm) then apply, and the apply
route itself refuses a POST without the confirmation (``guard.enforce``).

GAM reads can raise ``GAMError`` (auth expired, rate limited, not found, …); every connector call
is wrapped so the user sees a friendly message instead of a 500. Mutations return a ``ChangeResult``
whose ``ok`` flag is always checked before reporting success.
"""

from __future__ import annotations

import asyncio
import logging
import math
import shlex
from typing import Annotated
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from ...core import bulk, guard, lifecycle, person_reads
from ...core.connectors.base import ChangePreview, ConnectorID, RiskLevel
from ...core.gam.commands import GAMCommands, signature_read_as_file
from ...core.gam.errors import GAMError, GAMErrorKind
from ...core.setup import classroom_readable
from ...core.lifecycle import autoreply_html, autoreply_text
from ...core.onboarding import generate_temp_password, looks_like_email
from ...core.phones import plan_phone_change, shown_phone
from ...core.signatures import smart_quote_warning
from ..jobs import retry_key, retry_of, start_job
from ..previews import TOKEN_FIELD
from ..server import TEMPLATES
from ._common import NOT_CONNECTED, GAM_TROUBLE, as_of, connector, error_partial, friendly, write_failed
from ._common import gam_detail, signature_backups, unread_why

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/users")

PAGE_SIZES = (15, 25, 50)   # rows per page: 15 fit the fixed 13" window; a longer page scrolls inside the table
PAGE_SIZE = PAGE_SIZES[0]
SCOPES = ("all", "active", "suspended")
# Each sortable column's key over the cached list (plan U8). A blank (no title) sorts last either way.
SORTS = {
    "name": lambda u: u.full_name.casefold(),
    "email": lambda u: u.primary_email.casefold(),
    "title": lambda u: (u.title or "").casefold(),
    "ou": lambda u: (u.org_unit_path or "").casefold(),
    "status": lambda u: "suspended" if u.suspended else "active",
}
_DEFAULTS = {"q": "", "scope": "all", "sort": "name", "desc": 0, "size": PAGE_SIZE, "page": 1}
# The controls whose click re-renders the whole list: focus goes to its count line, not <body>.
_PAGER_IDS = ("users-prev", "users-next", "users-clear")

_USERS_PAGE = "users.html"
_DELETE_ZONE = "_delete_zone.html"
_DELETE_FLOW = "user_delete"   # the confirm step's single-use token: which reads answered there
_BULK_STORE_PAGE = "bulk_store.html"
_TRY_AGAIN = f"{GAM_TROUBLE} Please try again."


def _filter_users(users, q: str, scope: str):
    """In-memory filter over the cached list — instant, no GAM call per keystroke."""
    out = users
    if scope == "active":
        out = [u for u in out if not u.suspended]
    elif scope == "suspended":
        out = [u for u in out if u.suspended]
    q = (q or "").strip().lower()
    if q:
        out = [u for u in out if any(q in (field or "").lower() for field in (
            u.primary_email, u.full_name, u.title, u.department, u.org_unit_path))]
    return out


def _sort_users(users, sort: str, desc: bool):
    """Sorted by one column, ties by name then address whichever way it runs; blanks last."""
    key = SORTS[sort]
    rows = sorted(users, key=lambda u: (u.full_name.casefold(), u.primary_email.casefold()))
    blank = [u for u in rows if not key(u)]
    rows = [u for u in rows if key(u)]
    rows.sort(key=key, reverse=desc)   # stable, so the tie order above survives a reverse
    return rows + blank


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _list_state(q="", scope="all", sort="name", desc=0, size=PAGE_SIZE, page=1) -> dict:
    """The list's view with every value checked: an unknown scope, column or size is the default."""
    size = _as_int(size, PAGE_SIZE)
    return {
        "q": (q or "").strip(),
        "scope": scope if scope in SCOPES else "all",
        "sort": sort if sort in SORTS else "name",
        "desc": 1 if _as_int(desc, 0) else 0,
        "size": size if size in PAGE_SIZES else PAGE_SIZE,
        "page": max(1, _as_int(page, 1)),
    }


def _list_url(path: str, state: dict, **changes) -> str:
    """``path`` with the view as its query — only what differs from the default, so /users stays /users."""
    query = urlencode({k: v for k, v in {**state, **changes}.items() if v != _DEFAULTS[k]})
    return f"{path}?{query}" if query else path


def _list_url_from(back: str) -> str:
    """/users as a detail link's ``back`` query left it. Only the list's own keys pass, each re-checked,
    so the link can only ever reopen the list."""
    got = {k: v[-1] for k, v in parse_qs(back or "").items() if k in _DEFAULTS}
    return _list_url("/users", _list_state(**got))


def _table_context(users, q: str = "", scope: str = "all", page: object = 1, sort: str = "name",
                   desc: object = 0, size: object = PAGE_SIZE) -> dict:
    state = _list_state(q, scope, sort, desc, size, page)
    rows = _sort_users(_filter_users(users, state["q"], state["scope"]), state["sort"], bool(state["desc"]))
    per, total = state["size"], len(rows)
    pages = max(1, math.ceil(total / per))
    state["page"] = min(state["page"], pages)
    start = (state["page"] - 1) * per
    return {
        **state, "users": rows[start:start + per], "pages": pages, "total": total, "start": start,
        "sizes": PAGE_SIZES, "list_url": _list_url("/users", state), "back": _list_url("", state).lstrip("?"),
        "table_url": lambda **changes: _list_url("/users/table", state, **changes),
    }


def _error_page(request: Request, message: str) -> HTMLResponse:
    """A full-page friendly error (for full-page GET routes)."""
    return TEMPLATES.TemplateResponse(request, "error.html", {"message": message})


@router.get("", response_class=HTMLResponse)
async def users_page(request: Request, q: str = "", scope: str = "all", page: str = "1", sort: str = "name",
                     desc: str = "0", size: str = str(PAGE_SIZE)) -> HTMLResponse:
    """The list, opened at the view its URL names (the table's requests keep the URL current). Every
    view value arrives as text and ``_list_state`` checks it, so a hand-edited or cut-off URL opens the
    default view rather than FastAPI's 422 (review 2: R6)."""
    st = request.app.state.gamgui
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _USERS_PAGE, {"connected": False})
    view = (q, scope, page, sort, desc, size)
    try:
        users = await st.users(stale_ok=True)   # the table footer says how old it is
    except Exception as exc:
        return TEMPLATES.TemplateResponse(
            request, _USERS_PAGE,
            {"connected": True, "domain": st.connector.domain.lower(), "error": friendly(exc, _TRY_AGAIN),
             **_table_context([], *view)},
        )
    return TEMPLATES.TemplateResponse(
        request, _USERS_PAGE,
        {"connected": True, "domain": st.connector.domain.lower(), **_table_context(users, *view), **as_of(st.user_cache)},
    )


@router.get("/table", response_class=HTMLResponse)
async def users_table(
    request: Request, q: str = "", scope: str = "all", page: str = "1", sort: str = "name", desc: str = "0",
    size: str = str(PAGE_SIZE), refresh: str = "0",
) -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return error_partial(request, "Not connected — run setup first.")
    try:
        users = await st.users(force=bool(_as_int(refresh, 0)), stale_ok=True)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    ctx = {**_table_context(users, q, scope, page, sort, desc, size), **as_of(st.user_cache)}
    ctx["focus"] = request.headers.get("HX-Trigger") in _PAGER_IDS
    # The address bar follows the view (plan U8), so Back from a user, or a reload, reopens it. Replaced,
    # not pushed: a search typed a pause at a time would otherwise leave a Back step per pause.
    return TEMPLATES.TemplateResponse(request, "_users_table.html", ctx, headers={"HX-Replace-Url": ctx["list_url"]})


@router.get("/detail", response_class=HTMLResponse)
async def user_detail(request: Request, email: str, back: str = "", refresh: int = 0) -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return TEMPLATES.TemplateResponse(request, _USERS_PAGE, {"connected": False, "users": []})
    age: dict = {}
    try:
        # Serve identity/role/security from the cached directory (reliable JSON path) so opening a
        # user is instant, past the TTL too: the page says how old the list is while one refresh runs
        # behind it (plan U12b), as Users and Reports do. Delegates and mail settings load lazily.
        # Refresh — or a user not in the cached list (a deep link) — is a direct lookup of that one
        # account, never a full `print users`.
        user = None
        if not refresh:
            users = await st.users(stale_ok=True)
            user = next((u for u in users if u.primary_email.lower() == email.lower()), None)
            age = as_of(st.user_cache) if user is not None else {}
        if user is None:
            user = await conn.get_user(email)
    except Exception as exc:
        return _error_page(request, friendly(exc, _TRY_AGAIN))
    refresh_url = "/users/detail?" + urlencode({"email": user.primary_email, **({"back": back} if back else {}),
                                                 "refresh": 1})
    return TEMPLATES.TemplateResponse(
        request, "user_detail.html",
        {"user": user, "email": user.primary_email, "suspended": user.suspended, "list_url": _list_url_from(back),
         "refresh_url": refresh_url,
         # Classroom (school domains): the Classes card is left off when the admin token is known not to read Classroom.
         "classroom": classroom_readable(st.vault, st.audit_domain) is not False, **age},
    )


@router.post("/signature", response_class=HTMLResponse)
async def set_signature(
    request: Request,
    email: Annotated[str, Form()],
    signature: Annotated[str, Form()] = "",
    html: Annotated[str, Form()] = "off",
) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    if word := signature_read_as_file(signature):   # GAM would load a file, not set this (failure log 2026-11-20)
        return error_partial(request, f"“{word}” can't be a signature: GAM reads it as a file to load. Change the text.")
    # Gmail keeps no copy of the one this replaces (roadmap 4.1): read it exactly and keep it first, as a Signatures run
    # does. One that can't be read, or kept, isn't replaced.
    try:
        previous = await conn.signature_exact(email)
    except Exception as exc:  # noqa: BLE001 — unread is unknown: nothing is replaced
        return error_partial(request, "Couldn't read their current signature, so it wasn't replaced: there'd be nothing to "
                                      "put back. " + unread_why(exc, _TRY_AGAIN), gam_detail(exc))
    try:
        kept = signature_backups(request.app.state.gamgui).start(email.strip())
        try:
            kept.keep(email.strip(), previous, signature)
        except OSError:
            kept.close()
            raise
    except OSError as exc:
        logger.warning("keeping a signature copy failed", exc_info=exc)
        return error_partial(request, "Couldn't keep a copy of their current signature on this computer, so it wasn't replaced.")
    try:
        result = await conn.set_signature(email, signature, html=(html == "on"))
    finally:
        kept.close()
    if not result.ok:
        return TEMPLATES.TemplateResponse(
            request, "_action_result.html",
            {"ok": False, "message": "Couldn't set the signature. " + result.remediation, "details": result.detail},
        )
    note = smart_quote_warning(signature)
    return TEMPLATES.TemplateResponse(
        request, "_action_result.html",
        {"ok": True, "message": "Signature updated. The old one is kept: Signatures → Kept signatures puts it back."
                                + (" " + note if note else "")},
    )


@router.post("/signout", response_class=HTMLResponse)
async def signout_user(request: Request, email: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    result = await conn.signout_user(email)
    if not result.ok:
        return write_failed(request, f"Couldn't sign {email} out.", result)
    return TEMPLATES.TemplateResponse(
        request, "_action_result.html", {"ok": True, "message": f"Signed {email} out of all sessions."})


@router.get("/signature/current", response_class=HTMLResponse)
async def signature_current(request: Request, email: str) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    try:
        sig = await conn.get_signature(email)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    return TEMPLATES.TemplateResponse(request, "_sig_current.html", {"signature": sig})


# --- group membership, from the person's side (the Groups board is routes/groups.py) ----
@router.get("/groups", response_class=HTMLResponse)
async def user_groups(request: Request, email: str) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    return await _groups_partial(request, conn, email)


async def _groups_partial(request: Request, conn, email: str) -> HTMLResponse:
    """The person's groups (a live per-user read) and, for the add picker, the rest of the cached
    ``st.groups()`` — not a live ``gam print groups`` on each open of the tab."""
    try:
        member_of = await conn.list_user_groups(email)
        all_groups = await request.app.state.gamgui.groups()
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    member_set = set(member_of)
    available = [g for g in all_groups if g.email not in member_set]
    return TEMPLATES.TemplateResponse(
        request, "_groups.html", {"email": email, "member_of": member_of, "available": available}
    )


@router.post("/groups/add", response_class=HTMLResponse)
async def groups_add(request: Request, email: Annotated[str, Form()], group: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    result = await conn.add_group_member(group.strip(), email)
    if not result.ok:
        return write_failed(request, f"Couldn't add {email} to {group.strip()}.", result)
    return await _groups_partial(request, conn, email)


@router.post("/groups/remove/preview", response_class=HTMLResponse)
async def groups_remove_preview(request: Request, email: Annotated[str, Form()] = "",
                                group: Annotated[str, Form()] = "") -> HTMLResponse:
    """The confirm step for leaving a group — the Groups board's, posting back here. Writes nothing."""
    if not looks_like_email(group) or not looks_like_email(email):
        return error_partial(request, "Pick a group to remove.")
    return TEMPLATES.TemplateResponse(request, "_group_remove_confirm.html", {
        "group": group.strip(), "email": email.strip(), "post": "/users/groups/remove",
        "target": "#user-groups", "zone": "user-group-confirm"})


@router.post("/groups/remove", response_class=HTMLResponse)
async def groups_remove(request: Request, email: Annotated[str, Form()], group: Annotated[str, Form()]) -> HTMLResponse:
    """Leave one group — only from its confirm step (guard.enforce, confirm_step), as on the Groups board."""
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    refusal = guard.enforce(guard.changes([email], RiskLevel.LOW, f"Remove from {group.strip()}"),
                            await request.form(), confirm_step=True)
    if refusal:
        return error_partial(request, refusal)
    result = await conn.remove_group_member(group.strip(), email)
    if not result.ok:
        return write_failed(request, f"Couldn't remove {email} from {group.strip()}.", result)
    return await _groups_partial(request, conn, email)


async def _check_delegate(st, email: str, delegate: str) -> "tuple[str, str]":
    """(error, warning) for a new delegate: an error blocks the add, a warning needs the operator's OK.
    GAM reads the value as a <UserList>, so a bare name becomes name@<domain> and a comma adds several."""
    if not delegate:
        return "Enter a delegate email.", ""
    if not looks_like_email(delegate):
        return f"“{delegate}” isn't an email address — enter the delegate's full address, like name@example.com.", ""
    if delegate.lower() == email.strip().lower():
        return "A mailbox can't be delegated to its own owner.", ""
    try:
        directory = await st.users()
    except Exception as exc:  # noqa: BLE001 — can't check: ask, don't guess
        return "", f"Couldn't check {delegate} against the directory — {friendly(exc, _TRY_AGAIN)}"
    key = delegate.lower()
    found = next((u for u in directory if u.primary_email.lower() == key), None)
    if found is None:
        owner = next((u for u in directory if key in (a.lower() for a in u.aliases)), None)
        if owner:
            return f"{delegate} is an alias of {owner.primary_email} — enter the primary address.", ""
        return "", (f"{delegate} isn't in the directory. Gmail only accepts a delegate from your own "
                    f"organization — check for a typo. (An account created in the last few minutes shows "
                    f"after Users → Refresh.)")
    if found.suspended:
        return "", f"{delegate} is suspended — Gmail may refuse the delegation, and the account can't sign in to use it."
    return "", ""


@router.post("/delegate/add", response_class=HTMLResponse)
async def add_delegate(request: Request, email: Annotated[str, Form()], delegate: Annotated[str, Form()],
                       confirmed: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    delegate = delegate.strip()
    error, warning = await _check_delegate(st, email, delegate)
    if error:
        return await _delegates_partial(request, conn, email, notice={"ok": False, "message": error}, typed=delegate)
    if warning and confirmed != "1":
        return await _delegates_partial(request, conn, email, warning=warning, pending=delegate)
    result = await conn.add_delegate(email, delegate)
    if not result.ok:
        return await _delegates_partial(request, conn, email, typed=delegate, notice={
            "ok": False, "message": "Couldn't add the delegate. " + result.remediation, "details": result.detail})
    # Enter re-renders the form with the list, and focus lands on its new Add button: say the result.
    return await _delegates_partial(request, conn, email, notice={"ok": True, "message": f"Added {delegate}.",
                                                                  "announce": "delegates"})


@router.post("/delegate/remove", response_class=HTMLResponse)
async def remove_delegate(request: Request, email: Annotated[str, Form()], delegate: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    delegate = delegate.strip()
    result = await conn.remove_delegate(email, delegate)
    if not result.ok:
        return await _delegates_partial(request, conn, email, notice={
            "ok": False, "message": f"Couldn't remove {delegate}. " + result.remediation, "details": result.detail})
    return await _delegates_partial(request, conn, email, notice={"ok": True, "message": f"Removed {delegate}."})


@router.post("/organization", response_class=HTMLResponse)
async def set_organization(
    request: Request, email: Annotated[str, Form()], title: Annotated[str, Form()] = "", department: Annotated[str, Form()] = ""
) -> HTMLResponse:
    """Set a user's title (role) + department. Guarded write; patches the cached record."""
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    title, department = title.strip(), department.strip()
    result = await conn.set_organization(email, title=title, department=department)
    if not result.ok:
        return write_failed(request, "Couldn't update the title and department.", result)
    st.patch_user(email, title=title, department=department)  # `organization ... primary` sets both
    return TEMPLATES.TemplateResponse(
        request, "_org_form.html", {"email": email, "title": title, "department": department, "saved": True}
    )


# --- bulk: set the department on many users, preserving each person's title ----
# Apply sets the department its preview showed on the people it listed, held under a single-use token
# (web/previews.py). Apply once re-resolved the live form, so a list or department edited after
# Preview was written under a dialog that still named the previewed value and count.
_BULK_FLOW = "bulk_department"


def _pasted(emails_raw: str) -> set:
    return {e.strip().lower() for e in emails_raw.replace(",", "\n").splitlines() if e.strip()}


def _bulk_form_key(store: str, group: str, emails_raw: str) -> tuple:
    return (store.strip(), group.strip().lower(), tuple(sorted(_pasted(emails_raw))))


async def _bulk_targets(st, group: str, emails_raw: str):
    """Resolve target ACTIVE users from a group OR a pasted email list (matched against the cache)."""
    users = await st.users()
    if group:
        members = await st.connector.list_group_members(group)
        wanted = {m.email.lower() for m in members}
    else:
        wanted = _pasted(emails_raw)
    return [u for u in users if u.primary_email.lower() in wanted and not u.suspended]


async def _run_bulk_store(job, st, conn, targets, store: str) -> None:
    """The job's task: ``bulk.set_departments``, each person's new department patched into the cached
    directory as it lands. A failed write's outcome isn't known (a timeout may still have applied it),
    so any failure — or the loop dying — drops the whole list instead."""
    clean = False
    patches = st.batched_patch(department=store)
    try:
        await bulk.set_departments(job, conn, targets, store, on_set=patches.add)
        clean = not job.failed_total
    finally:
        patches.flush()
        if not clean:
            st.invalidate_users()


@router.get("/bulk", response_class=HTMLResponse)
async def bulk_page(request: Request) -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _BULK_STORE_PAGE, {"connected": False})
    try:
        groups = await st.groups(stale_ok=True)
    except Exception as exc:
        return TEMPLATES.TemplateResponse(request, _BULK_STORE_PAGE, {"connected": True, "error": friendly(exc, _TRY_AGAIN), "groups": []})
    return TEMPLATES.TemplateResponse(request, _BULK_STORE_PAGE, {"connected": True, "groups": [g.email for g in groups]})


@router.post("/bulk/preview", response_class=HTMLResponse)
async def bulk_preview(request: Request, store: Annotated[str, Form()] = "", group: Annotated[str, Form()] = "", emails: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the directory read: what the preview is bound to (web/previews.py)
    if st.connector is None:
        return error_partial(request, NOT_CONNECTED)
    try:
        targets = await _bulk_targets(st, group.strip(), emails)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    token = ""
    if targets and store.strip():
        token = st.previews.hold(_BULK_FLOW, _bulk_form_key(store, group, emails),
                                 (store.strip(), [u.primary_email for u in targets]), tenant=tenant)
    return TEMPLATES.TemplateResponse(
        request, "_bulk_preview.html",
        {"targets": targets[:200], "count": len(targets), "store": store.strip(), "token": token}
    )


@router.post("/bulk/apply", response_class=HTMLResponse)
async def bulk_apply(request: Request, store: Annotated[str, Form()] = "", group: Annotated[str, Form()] = "", emails: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    form = await request.form()
    retried = str(form.get("retry") or "")   # a retry's preview held its people under the failed job
    if not retried and not store.strip():
        return error_partial(request, "Enter a department first.")
    key = retry_key(retried) if retried else _bulk_form_key(store, group, emails)
    held, refusal = st.previews.take(_BULK_FLOW, str(form.get(TOKEN_FIELD) or ""), key,
                                     again="click Retry again" if retried else "click Preview again")
    if refusal:
        return error_partial(request, refusal)
    store, emails_held = held
    # The previewed people, with their titles as the directory has them now (the job keeps each title).
    try:
        current = {u.primary_email.lower(): u for u in await st.users()}
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    targets = [u for e in emails_held if (u := current.get(e.lower())) is not None and not u.suspended]
    if not targets or len(targets) != len(emails_held):
        return error_partial(request, "Someone in the preview is no longer an active user — click Preview again.")
    previews = guard.changes([u.primary_email for u in targets], RiskLevel.LOW, "Set department")
    refusal = guard.enforce(previews, form, confirm_step=True)
    if refusal:
        return error_partial(request, refusal)
    # A switch during the directory read above (plan F6) would start a run nothing stops: no await from here to the start.
    if st.connector is not conn:
        return error_partial(request, "The connection changed, so nothing ran.")
    n = len(targets)
    users_n = f"{n} user{'s' if n != 1 else ''}"
    job = start_job(st.jobs, n, kind="department",
                    title=f"Department “{store}” retry — {users_n}" if retried else f"Department “{store}” for {users_n}")
    job.retry = store
    job.task = asyncio.create_task(_run_bulk_store(job, st, conn, targets, store))
    return TEMPLATES.TemplateResponse(request, "_bulk_apply.html", {"job": job})


@router.post("/bulk/retry", response_class=HTMLResponse)
async def bulk_retry(request: Request, job: Annotated[str, Form()] = "") -> HTMLResponse:
    """Retry the N that failed (plan U5): the normal preview and confirm step for exactly a finished
    run's failed people, with its department. It writes nothing; its Apply is ``/bulk/apply``'s."""
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the directory read: what the preview is bound to (web/previews.py)
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, "_bulk_preview.html", {"error": NOT_CONNECTED, "retry": job})
    done, refusal = retry_of(st.jobs, job, "department")
    if done is None:
        return TEMPLATES.TemplateResponse(request, "_bulk_preview.html", {"error": refusal, "retry": job})
    try:
        users = await st.users()
    except Exception as exc:
        return TEMPLATES.TemplateResponse(request, "_bulk_preview.html", {"error": friendly(exc, _TRY_AGAIN), "retry": job})
    failed = {e.lower() for e in done.failed_items}
    targets = [u for u in users if u.primary_email.lower() in failed and not u.suspended]
    store = str(done.retry)
    token = (st.previews.hold(_BULK_FLOW, retry_key(done.id), (store, [u.primary_email for u in targets]),
                              tenant=tenant) if targets else "")
    return TEMPLATES.TemplateResponse(
        request, "_bulk_preview.html",
        {"targets": targets[:200], "count": len(targets), "store": store, "token": token,
         "retry": done.id, "gone": len(failed) - len(targets)})


@router.get("/bulk/status", response_class=HTMLResponse)
async def bulk_status(request: Request, job: str = "") -> HTMLResponse:
    st = request.app.state.gamgui
    j = st.jobs.get(job)
    if j is None:
        return error_partial(request, "That bulk job is no longer available — re-run it.")
    return TEMPLATES.TemplateResponse(request, "_bulk_apply.html", {"job": j})


_PHONE_FLOW = "signature_phone"


def _phone_risk(removes: bool) -> RiskLevel:
    return RiskLevel.DESTRUCTIVE if removes else RiskLevel.LOW


def _above_phone_form(request: Request, answer: HTMLResponse, email: str, phone: str) -> HTMLResponse:
    """A refusal above the form, not in its place: nothing ran, and the field is still needed to try again."""
    form = TEMPLATES.TemplateResponse(request, "_phone_form.html", {"email": email, "phone": phone})
    return HTMLResponse(bytes(answer.body) + bytes(form.body))


@router.post("/phone/preview", response_class=HTMLResponse)
async def phone_preview(request: Request, email: Annotated[str, Form()], phone: Annotated[str, Form()] = "") -> HTMLResponse:
    """The confirm step: the whole list as Google has it now, the one change in it."""
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the read: what the preview is bound to (web/previews.py)
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    email = email.strip()
    try:
        read = await conn.user_phones(email)
        change = plan_phone_change(read, phone, email)
        argv = GAMCommands.update_phones(email, change.phones)
    except ValueError as exc:   # nothing to change, an answer that names nobody, or a phone GAM can't send back as it is
        return _above_phone_form(request, error_partial(request, f"Couldn't change the phone: {exc}" if "Nothing" not in str(exc) else str(exc)),
                                 email, phone.strip())
    except Exception as exc:  # noqa: BLE001 — a failed read changes nothing
        return _above_phone_form(request, error_partial(request, friendly(exc, _TRY_AGAIN)), email, phone.strip())
    token = st.previews.hold(_PHONE_FLOW, (email.lower(), phone.strip()), (email, change, read), tenant=tenant)
    return TEMPLATES.TemplateResponse(request, "_phone_confirm.html", {
        "email": email, "phone": phone.strip(), "summary": change.summary, "removes": change.removes,
        "command": shlex.join(["gam", *argv]), "token": token})


@router.post("/phone/apply", response_class=HTMLResponse)
async def phone_apply(request: Request, email: Annotated[str, Form()] = "", phone: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    form = await request.form()
    email, phone = email.strip(), phone.strip()

    def refused(answer: HTMLResponse) -> HTMLResponse:
        return _above_phone_form(request, answer, email, phone)

    held, refusal = st.previews.take(_PHONE_FLOW, str(form.get(TOKEN_FIELD) or ""), (email.lower(), phone))
    if refusal:
        return refused(error_partial(request, refusal))
    target, change, read = held
    risk = _phone_risk(change.removes)
    refusal = guard.enforce(guard.changes([target], risk, change.summary), form, confirm_step=True)
    if refusal:
        return refused(error_partial(request, refusal))
    # The list goes back whole: a phone added since the preview would be deleted by the one it read.
    try:
        if await conn.user_phones(target) != read:
            return refused(error_partial(request, f"{target}'s phones changed after the preview — preview again, so none is lost."))
    except ValueError as exc:  # an answer that names nobody
        return refused(error_partial(request, f"Couldn't change the phone: {exc}"))
    except Exception as exc:  # noqa: BLE001 — unread is unsafe to overwrite
        return refused(error_partial(request, friendly(exc, _TRY_AGAIN)))
    result = await conn.update_phones(target, change.phones, risk)
    if not result.ok:
        return refused(write_failed(request, f"Couldn't change {target}'s phone.", result))
    shown = shown_phone(change.phones)
    st.patch_user(target, phone=shown)
    return TEMPLATES.TemplateResponse(request, "_phone_form.html", {"email": target, "phone": shown, "saved": True})


_PASSWORD_FLOW = "temporary_password"   # noqa: S105 — a flow's name
_PASSWORD_SUMMARY = "Set a temporary password"   # noqa: S105 — words for a confirm step
_MASKED = "********"


@router.post("/password/preview", response_class=HTMLResponse)
async def password_preview(request: Request, email: Annotated[str, Form()]) -> HTMLResponse:
    """The confirm step. The password is made here and held server-side, never in the page: it shows once, after it's set."""
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the admin read: what the preview is bound to (web/previews.py)
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    email = email.strip()
    masked = GAMCommands.set_password(email, _MASKED)
    refusal = await conn.cut_off_refusal([masked], previewing=True)
    if refusal:
        return error_partial(request, refusal)
    # One live preview a person: running an older one after a newer would silently replace the password just handed over.
    st.previews.drop(_PASSWORD_FLOW, email.lower())
    token = st.previews.hold(_PASSWORD_FLOW, email.lower(), (email, generate_temp_password()), tenant=tenant)
    return TEMPLATES.TemplateResponse(request, "_password_confirm.html",
                                      {"email": email, "command": shlex.join(["gam", *masked]), "token": token})


@router.post("/password/apply", response_class=HTMLResponse)
async def password_apply(request: Request, email: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    form = await request.form()
    held, refusal = st.previews.take(_PASSWORD_FLOW, str(form.get(TOKEN_FIELD) or ""), email.strip().lower(),
                                     again="click Set temporary password again")
    if refusal:
        return error_partial(request, refusal)
    target, password = held
    refusal = guard.enforce(guard.changes([target], RiskLevel.DESTRUCTIVE, _PASSWORD_SUMMARY), form, confirm_step=True)
    if refusal:
        return error_partial(request, refusal)
    st.previews.drop(_PASSWORD_FLOW, email.strip().lower())
    result = await conn.set_temporary_password(target, password)
    if not result.ok:
        # GAM answering, or a refusal before it ran, means nothing changed. A timeout or a failure around the call doesn't:
        # Google may have taken it, and the password just made is gone.
        refused = result.detail == result.remediation
        unknown = not refused and result.kind in (None, GAMErrorKind.TIMEOUT)
        what = (f"Couldn't confirm the temporary password for {target}: it may have been set, and it can't be shown. Set a new "
                "one when you can." if unknown else f"Couldn't set a temporary password for {target}. Their password is unchanged.")
        return write_failed(request, what, result)
    return TEMPLATES.TemplateResponse(request, "_password_card.html",
                                      {"email": target, "password": password, "warning": result.detail})


async def _security_read(request: Request, kind: str, read, email: str, note=lambda error: "") -> HTMLResponse:
    """One read of a person's Security tab, its failure with what to do about it, a scope's by its cause."""
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    try:
        rows = await read(conn, email)
    except ValueError as exc:   # filter_address: it would not stay one search value
        return error_partial(request, str(exc))
    except GAMError as exc:
        return error_partial(request, " ".join(part for part in (exc.remediation, note(exc)) if part))
    except Exception as exc:  # noqa: BLE001 — a read's failure is this region's, not the page's
        return error_partial(request, friendly(exc))
    return TEMPLATES.TemplateResponse(request, "_user_security.html", {"kind": kind, "rows": rows})


@router.get("/security/chrome", response_class=HTMLResponse)
async def security_chrome(request: Request, email: str) -> HTMLResponse:
    return await _security_read(request, "chrome", lambda conn, who: conn.chrome_profiles(who), email, person_reads.chrome_note)


@router.get("/security/mobile", response_class=HTMLResponse)
async def security_mobile(request: Request, email: str) -> HTMLResponse:
    return await _security_read(request, "mobile", lambda conn, who: conn.mobile_devices(who), email)


@router.get("/security/computers", response_class=HTMLResponse)
async def security_computers(request: Request, email: str) -> HTMLResponse:
    return await _security_read(request, "computers", lambda conn, who: conn.computers(who), email, person_reads.computer_note)


@router.get("/delegates", response_class=HTMLResponse)
async def delegates_get(request: Request, email: str) -> HTMLResponse:
    """Lazy-loaded into the detail page so the page renders before this gam call returns."""
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    return await _delegates_partial(request, conn, email)


async def _delegates_partial(request: Request, conn, email: str, **extra) -> HTMLResponse:
    """The delegate list + add form. ``extra``: a ``notice`` (ok/message/details) shown above it, a
    ``warning`` + ``pending`` address awaiting "Add anyway", or the ``typed`` address to keep in the box."""
    try:
        delegates = await conn.list_delegates(email)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    return TEMPLATES.TemplateResponse(request, "_delegates.html", {"delegates": delegates, "email": email, **extra})


# --- calendar access (who can see/edit this user's primary calendar) --------------------
async def _calendar_partial(request: Request, conn, email: str) -> HTMLResponse:
    try:
        acls = await conn.list_calendar_acls(email)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    return TEMPLATES.TemplateResponse(request, "_calendar.html", {"acls": acls, "email": email})


@router.get("/calendar", response_class=HTMLResponse)
async def calendar_get(request: Request, email: str) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    return await _calendar_partial(request, conn, email)


@router.post("/calendar/add", response_class=HTMLResponse)
async def calendar_add(
    request: Request, email: Annotated[str, Form()], target: Annotated[str, Form()], role: Annotated[str, Form()] = "reader"
) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    target = target.strip()
    if not target:
        return error_partial(request, "Enter an email to share with.")
    try:
        result = await conn.add_calendar_acl(email, target, role=role)
    except ValueError as exc:  # the builder refuses a role outside the grammar's <CalendarACLRole>
        return error_partial(request, f"Couldn't share calendar: {exc}.")
    if not result.ok:
        return write_failed(request, f"Couldn't share the calendar with {target}.", result)
    return await _calendar_partial(request, conn, email)


@router.post("/calendar/remove", response_class=HTMLResponse)
async def calendar_remove(request: Request, email: Annotated[str, Form()], scope: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    result = await conn.remove_calendar_acl(email, scope.strip())
    if not result.ok:
        return write_failed(request, f"Couldn't remove {scope.strip()}'s access.", result)
    return await _calendar_partial(request, conn, email)


# --- delete account (irreversible — guarded, type-the-email confirm) ---------------------
@router.get("/delete/zone", response_class=HTMLResponse)
async def delete_zone(request: Request, email: str) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(request, _DELETE_ZONE, {"email": email})


@router.post("/delete/confirm", response_class=HTMLResponse)
async def delete_confirm(request: Request, email: Annotated[str, Form()]) -> HTMLResponse:
    # Warn (loudly) if a Drive/calendar transfer is still running — deleting now loses that data.
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    refusal = await conn.cut_off_refusal([GAMCommands.delete_user(email)], previewing=True)
    if refusal:
        return error_partial(request, refusal)
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the reads: what the confirm step is bound to (web/previews.py)
    refusal, unread, answered = await _delete_reads(conn, email.strip())
    if refusal:   # refused, nothing held (roadmap 2.9)
        return error_partial(request, f"Not deleted. {refusal}")
    pending = await conn.incomplete_transfers_for(email.strip())
    # The confirm click reads the holds and calendars again: one that answered here must answer then.
    token = st.previews.hold(_DELETE_FLOW, email.strip().lower(), answered, tenant=tenant)
    return TEMPLATES.TemplateResponse(
        request, _DELETE_ZONE,
        {"email": email, "confirming": True, "pending_transfers": pending or [], "transfers_unknown": pending is None,
         "unread": unread, "token": token},
    )


async def _delete_reads(conn, email: str):
    """The account delete's two refusals, read: ``(refusal, unread, answered)``. ``refusal`` says what was found
    (a Vault hold, an owned secondary calendar), ``unread`` each read that failed, in words, and ``answered`` the names of
    the reads that did answer. A failed read is unknown, never none (invariant 10)."""
    holds: list = []
    calendars: list = []
    unread: list = []
    answered = set()
    try:
        holds = lifecycle.vault_holds_from(await conn.vault_holds(email))
        answered.add("holds")
    except Exception as exc:  # noqa: BLE001 - any failure is said, whatever it was
        unread.append(lifecycle.vault_holds_unread(email, unread_why(exc, _TRY_AGAIN), False))
    try:
        calendars = lifecycle.owned_calendars_from(await conn.owned_calendars(email))
        answered.add("calendars")
    except Exception as exc:  # noqa: BLE001 - any failure is said, whatever it was
        unread.append(lifecycle.secondary_calendars_unread(email, unread_why(exc, _TRY_AGAIN)))
    return lifecycle.delete_refusal(email, holds, calendars), unread, frozenset(answered)


@router.post("/delete/apply", response_class=HTMLResponse)
async def delete_apply(request: Request, email: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # a typo's fresh token is bound to the tenant this request started on (web/previews.py)
    form = await request.form()
    # Only the address its confirm step read (roadmap 2.9): a hand-made POST, an edited address or a replay is refused.
    answered, refusal = st.previews.take(_DELETE_FLOW, str(form.get(TOKEN_FIELD) or ""), email.strip().lower(),
                                         again="click Delete account… again", what="address")
    if refusal:
        return error_partial(request, refusal)
    # The exact address typed (and the confirm click): guard.enforce owns that rule for every route
    # that deletes an account, recognising the delete by the argv conn.delete_user runs.
    delete = ChangePreview(connector_id=ConnectorID.GOOGLE_WORKSPACE, target=email, summary="Delete account",
                           risk=RiskLevel.DESTRUCTIVE, argv=GAMCommands.delete_user(email))
    refusal = guard.enforce([delete], form)
    if not refusal:
        try:
            refusal = " ".join(guard.alias_deletes({email: await conn.primary_address(email.strip())}))
        except Exception as exc:  # noqa: BLE001 - fail closed: an address GAM can't resolve can't be ruled out
            refusal = f"Couldn't confirm which account that address belongs to — {friendly(exc, _TRY_AGAIN)}"
    if refusal:   # a mistyped address: the same confirm step again, under a fresh token holding what it read
        token = st.previews.hold(_DELETE_FLOW, email.strip().lower(), answered, tenant=tenant)
        return TEMPLATES.TemplateResponse(request, _DELETE_ZONE, {"email": email, "confirming": True, "error": refusal,
                                                                 "token": token})
    # Read again: a hold or a calendar since the confirm step refuses, and a read that answered then must answer now.
    found, _unread, now = await _delete_reads(conn, email.strip())
    if found:
        return error_partial(request, f"Not deleted. {found}")
    if lost := sorted(set(answered) - now):
        what = " and ".join({"holds": "Vault holds", "calendars": "secondary calendars"}[k] for k in lost)
        return error_partial(request, f"Not deleted: couldn't check {email} for {what} again. Try again.")
    result = await conn.delete_user(email)
    if not result.ok:
        return write_failed(request, f"Couldn't delete {email}.", result)
    request.app.state.gamgui.patch_user(email)  # no changes: the record goes
    return TEMPLATES.TemplateResponse(request, _DELETE_ZONE, {"email": email, "deleted": True})


# --- vacation / auto-responder (lazy-loaded into the detail page) ----------------------
@router.get("/vacation", response_class=HTMLResponse)
async def vacation_get(request: Request, email: str) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    return await _vacation_partial(request, conn, email)


async def _vacation_partial(request: Request, conn, email: str) -> HTMLResponse:
    try:
        vac = await conn.get_vacation(email)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    # The textarea edits the reply's text: an HTML body (what this form sends) is decoded, a plain-text
    # one set elsewhere is kept as it is (autoreply_text decides which).
    message = autoreply_text(vac.message) if vac.enabled else ""
    return TEMPLATES.TemplateResponse(request, "_vacation.html", {"vac": vac, "email": email, "message": message})


@router.post("/vacation/set", response_class=HTMLResponse)
async def vacation_set(
    request: Request,
    email: Annotated[str, Form()],
    subject: Annotated[str, Form()] = "",
    message: Annotated[str, Form()] = "",
    contactsonly: Annotated[str, Form()] = "off",
    domainonly: Annotated[str, Form()] = "off",
    start: Annotated[str, Form()] = "",
    end: Annotated[str, Form()] = "",
) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    result = await conn.set_vacation(   # HTML, so what was typed goes out with its line breaks
        email, subject, autoreply_html(message), html=True,
        start=start.strip() or None, end=end.strip() or None,
        contacts_only=(contactsonly == "on"), domain_only=(domainonly == "on"),
    )
    if not result.ok:
        return write_failed(request, "Couldn't turn on the auto-reply.", result)
    return await _vacation_partial(request, conn, email)


@router.post("/vacation/off", response_class=HTMLResponse)
async def vacation_off(request: Request, email: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    result = await conn.clear_vacation(email)
    if not result.ok:
        return write_failed(request, "Couldn't turn off the auto-reply.", result)
    return await _vacation_partial(request, conn, email)


@router.get("/suspend/zone", response_class=HTMLResponse)
async def suspend_zone(request: Request, email: str, suspended: str = "false") -> HTMLResponse:
    return TEMPLATES.TemplateResponse(
        request, "_suspend_zone.html", {"email": email, "suspended": suspended == "true"}
    )


@router.post("/suspend/preview", response_class=HTMLResponse)
async def suspend_preview(request: Request, email: Annotated[str, Form()]) -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    refusal = await conn.cut_off_refusal([GAMCommands.set_suspended(email, True)], previewing=True)
    if refusal:
        return error_partial(request, refusal)
    # plan_suspend + guard.evaluate are pure (no GAM call) — they just resolve the target set.
    decision = guard.evaluate(conn.plan_suspend([email], suspend=True))
    return TEMPLATES.TemplateResponse(
        request, "_suspend_confirm.html", {"email": email, "decision": decision}
    )


@router.post("/suspend/apply", response_class=HTMLResponse)
async def suspend_apply(request: Request, email: Annotated[str, Form()], suspend: Annotated[str, Form()] = "on") -> HTMLResponse:
    conn = connector(request)
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    want_suspend = suspend == "on"
    previews = conn.plan_suspend([email], suspend=want_suspend)
    refusal = guard.enforce(previews, await request.form())   # suspend is destructive: confirmed=1
    if refusal:
        return error_partial(request, refusal)
    try:
        results = await conn.apply(previews)
    except Exception as exc:
        return error_partial(request, friendly(exc, _TRY_AGAIN))
    failed = next((r for r in results if not r.ok), None)
    if not results or failed is not None:
        what = f"Couldn't {'suspend' if want_suspend else 'unsuspend'} {email}."
        return write_failed(request, what, failed) if failed is not None else error_partial(request, what)
    request.app.state.gamgui.patch_user(email, suspended=want_suspend)
    return TEMPLATES.TemplateResponse(
        request, "_suspend_zone.html", {"email": email, "suspended": want_suspend}
    )


# --- org unit: move one person (roadmap 4.2) ----------------------------------------------------------------------------
# The card reads the tree live and offers its paths; the preview reads the person's unit and the tree again, refuses a path
# GAM doesn't know (as GAM would) or the one they're in, and holds from → to under a single-use token. Settings and policies
# follow the org unit, so the move changes what applies to them, and the preview says so.
_OU_FLOW = "move_org_unit"
_OU_CARD = "_ou_card.html"
_OU_CONFIRM = "_ou_confirm.html"


@router.get("/ou", response_class=HTMLResponse)
async def ou_card(request: Request, email: str = "") -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return error_partial(request, NOT_CONNECTED)
    try:
        paths = await st.connector.org_units()
    except Exception as exc:  # noqa: BLE001 — unread: no choice offered, never "only /"
        return TEMPLATES.TemplateResponse(request, _OU_CARD, {"email": email, "error": "Couldn't read the org units. "
                                                              + unread_why(exc, _TRY_AGAIN)})
    current = next((u.org_unit_path for u in (st.user_cache.cached or []) if u.primary_email.lower() == email.lower()), "")
    return TEMPLATES.TemplateResponse(request, _OU_CARD, {"email": email, "paths": paths, "current": current})


@router.post("/ou/preview", response_class=HTMLResponse)
async def ou_preview(request: Request, email: Annotated[str, Form()] = "", org_unit: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    tenant = st.tenant_key()
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    email, org_unit = email.strip(), org_unit.strip()
    try:
        paths = await conn.org_units()
        person = await conn.get_user(email, fields=["primaryEmail", "orgUnitPath"])
    except Exception as exc:  # noqa: BLE001 — either read failing offers nothing
        return error_partial(request, "Couldn't read the org units or their account again, so nothing is offered. "
                             + unread_why(exc, _TRY_AGAIN), gam_detail(exc))
    # Their unit and address as GAM gave them, never a default: a record without them is unread, not "in /". The account's
    # primary address is the one held, so an alias posted here audits and updates the list under the account it moves.
    addr = str(person.raw.get("primaryEmail") or "").strip()
    was = str(person.raw.get("orgUnitPath") or "").strip()
    if not addr or not was.startswith("/"):
        return error_partial(request, f"Couldn't read which org unit {email} is in, so nothing is offered. {_TRY_AGAIN}")
    if org_unit not in paths:
        return error_partial(request, f"“{org_unit}” isn't an org unit here: pick one from the list.")
    if was == org_unit:
        return error_partial(request, f"{addr} is already in {org_unit}.")
    token = st.previews.hold(_OU_FLOW, (addr.lower(), org_unit), (addr, was, org_unit), tenant=tenant)
    return TEMPLATES.TemplateResponse(request, _OU_CONFIRM, {"email": addr, "from": was, "to": org_unit, "token": token})


@router.post("/ou/apply", response_class=HTMLResponse)
async def ou_apply(request: Request, email: Annotated[str, Form()] = "", org_unit: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    form = await request.form()
    held, refusal = st.previews.take(_OU_FLOW, str(form.get(TOKEN_FIELD) or ""), (email.strip().lower(), org_unit.strip()),
                                     again="click Preview again")
    if refusal:
        return error_partial(request, refusal)
    email, was, to = held
    refusal = guard.enforce(guard.changes([email], RiskLevel.LOW, f"Move to {to}"), form, confirm_step=True)
    if refusal:
        return error_partial(request, refusal)
    result = await conn.move_user_to_org_unit(email, to)
    if not result.ok:
        return write_failed(request, f"Couldn't move {email} to {to}.", result)
    st.patch_user(email, org_unit_path=to)
    return TEMPLATES.TemplateResponse(request, "_action_result.html", {"ok": True, "message": f"Moved {email} from {was} to {to}."})


# --- org unit: move many (roadmap 4.2, the bulk department's mechanism, 2.1) ----------------------------------------------
# Pick a unit from the tree, then a group or pasted addresses. The preview reads the tree again (a unit it doesn't hold is
# refused, as GAM would) and the group's members if one was picked, matches them to the directory, suspended accounts
# included (a leaver moved to a holding unit is the common case), and holds the unit and the people under a single-use
# token. Apply takes exactly those, with the typed count above the guard's limit, as a stoppable job with a retry.
_OU_MANY_FLOW = "move_org_unit_many"
_OU_MANY_KIND = "org_unit_move"
_OU_MANY_PAGE = "bulk_ou.html"
_OU_MANY_PREVIEW = "_bulk_ou_preview.html"
_OU_MANY_RUN = "_bulk_ou_run.html"


def _ou_many_key(org_unit: str, group: str, emails_raw: str) -> tuple:
    return (org_unit.strip(), group.strip().lower(), tuple(sorted(_pasted(emails_raw))))


def _ou_many_page(request: Request, org_unit: str, people, missing, token: str, retry: str = "", st=None,
                  nested=(), everyone: bool = False) -> HTMLResponse:
    decision = guard.evaluate(guard.changes([u.primary_email for u in people], RiskLevel.LOW, f"Move to {org_unit}"),
                              typed_count_above=guard.COUNT_CONFIRM_ABOVE)
    ctx = {"org_unit": org_unit, "people": people[:200], "count": len(people), "missing": missing[:50],
           "missing_n": len(missing), "token": token, "retry": retry, "decision": decision, "nested": nested,
           "everyone": everyone}
    if st is not None:
        ctx.update(as_of(st.user_cache))
    return TEMPLATES.TemplateResponse(request, _OU_MANY_PREVIEW, ctx)


async def _ou_many_people(st, wanted: set):
    """The directory's accounts among ``wanted`` (suspended ones too), and the addresses it has no account for."""
    by_email = {u.primary_email.lower(): u for u in await st.users()}
    return [by_email[e] for e in sorted(wanted) if e in by_email], sorted(wanted - set(by_email))


async def _run_ou_many(job, st, conn, emails, org_unit: str) -> None:
    """The job's task: ``bulk.move_users``, each move patched into the cached directory as it lands. A failed write's
    outcome isn't known (a timeout may still have applied it), so any failure, or the loop dying, drops the whole list."""
    clean = False
    patches = st.batched_patch(org_unit_path=org_unit)
    try:
        await bulk.move_users(job, conn, emails, org_unit, on_set=patches.add)
        clean = not job.failed_total
    finally:
        patches.flush()
        if not clean:
            st.invalidate_users()


@router.get("/bulk-ou", response_class=HTMLResponse)
async def ou_many_page(request: Request) -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _OU_MANY_PAGE, {"connected": False})
    try:
        paths = await st.connector.org_units()
        groups = [g.email for g in await st.groups(stale_ok=True)]
    except Exception as exc:  # noqa: BLE001 — unread: no unit offered, never "only /"
        return TEMPLATES.TemplateResponse(request, _OU_MANY_PAGE, {"connected": True, "paths": [], "groups": [],
                                                                   "error": "Couldn't read the org units or the groups. "
                                                                   + unread_why(exc, _TRY_AGAIN)})
    return TEMPLATES.TemplateResponse(request, _OU_MANY_PAGE, {"connected": True, "paths": paths, "groups": groups})


@router.post("/bulk-ou/preview", response_class=HTMLResponse)
async def ou_many_preview(request: Request, org_unit: Annotated[str, Form()] = "", group: Annotated[str, Form()] = "",
                          emails: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the reads: what the preview is bound to (web/previews.py)
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    org_unit, group = org_unit.strip(), group.strip()
    if not org_unit:
        return error_partial(request, "Pick the org unit to move them to first.")
    if bool(group) == bool(_pasted(emails)):
        return error_partial(request, "Pick a group or paste the addresses to move, not both." if group
                             else "Pick a group or paste the addresses to move first.")
    nested, everyone = [], False
    try:
        paths = await conn.org_units()
        if org_unit not in paths:
            return error_partial(request, f"“{org_unit}” isn't an org unit here: pick one from the list.")
        if group:
            members = await conn.list_group_members(group)
            if not members:
                return error_partial(request, f"{group} has no members, read just now: nobody to move.")
            # A person is a USER row. A nested group and the whole-organization member (CUSTOMER, no address) are not
            # expanded, and the preview says so: never read as "no account", never dropped without a word.
            wanted = {m.email.lower() for m in members if m.member_type == "USER" and m.email}
            nested = sorted({m.email.lower() for m in members if m.member_type == "GROUP" and m.email})
            everyone = any(m.member_type not in ("USER", "GROUP") or not m.email for m in members)
        else:
            wanted = _pasted(emails)
        people, missing = await _ou_many_people(st, wanted)
    except Exception as exc:  # noqa: BLE001 — a failed read offers nothing, never "nobody to move"
        return error_partial(request, "Couldn't read the org units, the group or the directory, so nothing is offered. "
                             + unread_why(exc, _TRY_AGAIN), gam_detail(exc))
    token = (st.previews.hold(_OU_MANY_FLOW, _ou_many_key(org_unit, group, emails),
                              (org_unit, [u.primary_email for u in people]), tenant=tenant) if people else "")
    return _ou_many_page(request, org_unit, people, missing, token, st=st, nested=nested, everyone=everyone)


@router.post("/bulk-ou/apply", response_class=HTMLResponse)
async def ou_many_apply(request: Request, org_unit: Annotated[str, Form()] = "", group: Annotated[str, Form()] = "",
                        emails: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    conn = st.connector
    if conn is None:
        return error_partial(request, NOT_CONNECTED)
    form = await request.form()
    retried = str(form.get("retry") or "")   # a retry's preview held its people under the failed job
    key = retry_key(retried) if retried else _ou_many_key(org_unit, group, emails)
    held, refusal = st.previews.take(_OU_MANY_FLOW, str(form.get(TOKEN_FIELD) or ""), key,
                                     again="click Retry again" if retried else "click Preview again")
    if refusal:
        return error_partial(request, refusal)
    to, held_emails = held
    refusal = guard.enforce(guard.changes(held_emails, RiskLevel.LOW, f"Move to {to}"), form, confirm_step=True,
                            typed_count_above=guard.COUNT_CONFIRM_ABOVE)
    if refusal:
        return error_partial(request, refusal)
    n = len(held_emails)
    people_n = f"{n} {'person' if n == 1 else 'people'}"
    job = start_job(st.jobs, n, kind=_OU_MANY_KIND,
                    title=f"Move {people_n} to {to}, retried" if retried else f"Move {people_n} to {to}")
    job.retry = to   # "Retry the N that failed" moves the failed ones to the same unit
    job.task = asyncio.create_task(_run_ou_many(job, st, conn, held_emails, to))
    return TEMPLATES.TemplateResponse(request, _OU_MANY_RUN, {"job": job})


@router.post("/bulk-ou/retry", response_class=HTMLResponse)
async def ou_many_retry(request: Request, job: Annotated[str, Form()] = "") -> HTMLResponse:
    """The confirm step again for exactly a finished run's failed people (plan U5), the unit read again. Writes nothing."""
    st = request.app.state.gamgui
    tenant = st.tenant_key()
    if st.connector is None:
        return error_partial(request, NOT_CONNECTED)
    done, refusal = retry_of(st.jobs, job, _OU_MANY_KIND)
    if done is None:
        return error_partial(request, refusal or "That run is no longer available.")
    to = str(done.retry)
    try:
        if to not in await st.connector.org_units():
            return error_partial(request, f"“{to}” isn't an org unit here any more, so nothing is offered.")
        people, missing = await _ou_many_people(st, {e.lower() for e in done.failed_items})
    except Exception as exc:  # noqa: BLE001 — a failed read offers nothing
        return error_partial(request, "Couldn't read the org units or the directory again, so nothing is offered. "
                             + unread_why(exc, _TRY_AGAIN), gam_detail(exc))
    token = (st.previews.hold(_OU_MANY_FLOW, retry_key(done.id), (to, [u.primary_email for u in people]), tenant=tenant)
             if people else "")
    return _ou_many_page(request, to, people, missing, token, retry=done.id, st=st)


@router.get("/bulk-ou/status", response_class=HTMLResponse)
async def ou_many_status(request: Request, job: str = "") -> HTMLResponse:
    found = request.app.state.gamgui.jobs.get(job)
    if found is None or found.kind != _OU_MANY_KIND:
        return error_partial(request, "That run is no longer here.")
    return TEMPLATES.TemplateResponse(request, _OU_MANY_RUN, {"job": found})
