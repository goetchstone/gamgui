"""Signature designer routes: scoped template -> preview -> apply (with live progress)."""

from __future__ import annotations

import logging
import time

import asyncio
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from ...core import guard
from ...core import signature_backups as backups
from ...core import signatures as sig
from ...core import signatures_fast as fast
from ...core.bulk import stop_reason, stop_requested
from ...core.connectors.base import RiskLevel
from ...core.gam.commands import signature_read_as_file
from ...core.gam.errors import GAMError
from ...core.signatures import SignatureStore
from ..jobs import SIGNATURES_FAST, Job, register_job, retry_key, retry_of
from ..previews import TOKEN_FIELD
from ..server import TEMPLATES
from ._common import NOT_CONNECTED, friendly, gam_detail, signature_backups, signature_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/signatures")

_SIGNATURES_PAGE = "signatures.html"
_PREVIEW_PARTIAL = "_sig_preview.html"
_APPLY_PARTIAL = "_sig_apply.html"
_TEMPLATES_PARTIAL = "_sig_templates.html"


def _tctx(store: SignatureStore, **extra) -> dict:
    """Context for ``_sig_templates.html``: each template as {name, body}, plus any saved/error flag."""
    ctx: dict = {"templates": [{"name": n, "body": store.get(n)} for n in store.names()], "set_aside": store.set_aside}
    ctx.update(extra)
    return ctx


async def _matched(st, users, scope_type: str, scope_value: str):
    """Resolve the in-scope active users — group scope needs a GAM lookup, the rest is in-memory. A lookup that
    fails raises: its members are unknown, never "0 users" (invariant 10)."""
    if scope_type == "group" and scope_value:
        members = await st.connector.list_group_members(scope_value)
        emails = {m.email for m in members}
        return [u for u in users if u.primary_email in emails and not u.suspended]
    return sig.match_scope(users, scope_type, scope_value)


def _previews(matched):
    """What an apply changes, for the guard: it overwrites each matched signature (each kept first, roadmap 4.1)."""
    return guard.changes([u.primary_email for u in matched], RiskLevel.LOW, "Set signature")


# Apply writes what the preview showed: its template to the people it resolved, held under a single-use
# token (web/previews.py). Apply once re-resolved the live form, so a scope widened after Preview
# overwrote everyone it now matched while the button still said "Apply to 1 user".
_FLOW = "signatures"


def _form_key(template: str, scope_type: str, scope_value: str) -> tuple:
    return (template, scope_type, scope_value.strip())


# Gmail keeps no copy of a replaced signature (roadmap 4.1): each person's stored one is read and kept on disk first.
_NOT_READ = "Couldn't read their current signature, so it wasn't replaced: there'd be nothing to put back."
_NOT_KEPT = "Couldn't keep a copy of the old signatures on this computer, so the run stopped. {left} not attempted."


async def _run_apply(job: Job, conn, matched, template: str, kept) -> None:
    """Background task: each matched user's template, rendered, through ``_run_writes``."""
    await _run_writes(job, conn, [(u.primary_email, sig.render_signature(template, u), None) for u in matched], kept)


_CHANGED_SINCE = "Changed since that run, so it's left as it is: put it back by hand if you mean to."


async def _run_writes(job: Job, conn, items, kept) -> None:
    """Background task: for each ``(email, body, expect)``, read and keep their signature as it is (``kept``, a backup run),
    then set ``body``, updating ``job`` as it goes. With ``expect`` (Put Back: what the earlier run left there, as GAM
    stored it), a signature that isn't that any more is left as it is. A person whose signature can't be read isn't
    overwritten and is listed as failed; one that can't be kept stops the run. Stops too at a failure every later user would
    share (``stop_reason``: sign-in expired, a scope missing), or at Stop."""
    try:
        for email, body, expect in items:
            if stop_requested(job):
                break
            job.current = email
            try:
                previous = await conn.signature_exact(email)
            except Exception as exc:  # noqa: BLE001 — unread is unknown: this person isn't overwritten
                if not isinstance(exc, GAMError):
                    logger.warning("reading a signature to keep failed", exc_info=exc)
                job.record(email, False, _NOT_READ, gam_detail(exc))
                stop = stop_reason(getattr(exc, "kind", None), friendly(exc), job.total - job.done)
                if stop:
                    job.error = stop
                    break
                continue
            if expect is not None and previous != expect:
                job.record(email, False, _CHANGED_SINCE)
                continue
            try:
                kept.keep(email, previous, body)
            except OSError as exc:
                logger.warning("keeping a signature copy failed", exc_info=exc)
                job.error = _NOT_KEPT.format(left=job.total - job.done)
                break
            try:
                result = await conn.set_signature(email, body, html=True)
                job.record(email, result.ok, result.remediation, result.detail)
                kind, why = (None if result.ok else result.kind), result.remediation
            except Exception as exc:  # noqa: BLE001 — _run_write reports GAM's failures; this is anything else
                if not isinstance(exc, GAMError):
                    logger.warning("applying a signature failed", exc_info=exc)
                job.record(email, False, friendly(exc), gam_detail(exc))
                kind, why = getattr(exc, "kind", None), friendly(exc)
            stop = stop_reason(kind, why, job.total - job.done)
            if stop:
                job.error = stop
                break
    except Exception as exc:  # whole-batch failure (e.g. auth expired mid-run)
        job.error = friendly(exc)
    finally:
        kept.close()
        job.finish()


async def _run_fast(job: Job, conn, matched, template: str, kept) -> None:
    """Background task, roadmap 5.4's opt-in fast path: one GAM call reads everyone's current signature, each is kept, one
    call sets them all. No Stop between people (the job's kind is UNSTOPPABLE) and no live feed until the end. A person
    whose row can't go through GAM's csv, whose signature wasn't read, or whom GAM doesn't say it set, is failed and
    Retry runs them through the per-user loop. A copy that can't be kept stops it before anything is written."""
    try:
        ready = []
        for u in matched:
            body = sig.render_signature(template, u)
            why = fast.refusal(u.primary_email, body)
            if why:
                job.record(u.primary_email, False, why)
            else:
                ready.append((u.primary_email, body))
        if not ready:
            return
        job.current = f"Reading {len(ready)} current signatures in one GAM call"
        try:
            read = await conn.signatures_exact([e for e, _ in ready])
        except Exception as exc:  # noqa: BLE001 — unread is unknown: nobody is overwritten
            if not isinstance(exc, GAMError):
                logger.warning("reading the signatures to keep failed", exc_info=exc)
            for email, _ in ready:
                job.record(email, False, _NOT_READ, gam_detail(exc))
            return
        if stop_requested(job):   # a domain switch during the read: nothing is written on the old domain
            return
        writes = []
        for email, body in ready:
            if email in read:
                writes.append((email, body))
            else:
                job.record(email, False, _NOT_READ)
        try:
            for email, body in writes:
                kept.keep(email, read[email], fast.as_sent(body))
        except OSError as exc:
            logger.warning("keeping a signature copy failed", exc_info=exc)
            job.error = _NOT_KEPT.format(left=len(writes))
            return
        if not writes:
            return
        job.current = f"Setting {len(writes)} signatures in one GAM call"
        result, said = await conn.set_signatures_fast(writes)
        for email, _ in writes:
            if email in said:
                job.record(email, True)
            elif result.ok:
                job.record(email, False, fast.NOT_SAID)
            else:
                job.record(email, False, result.remediation or fast.NOT_SAID, result.detail)
    except Exception as exc:  # noqa: BLE001 — the whole run failed (a sign-in expired)
        if not isinstance(exc, GAMError):
            logger.warning("a fast signature run failed", exc_info=exc)
        job.error = friendly(exc)
    finally:
        kept.close()
        job.finish()


def _test_user(st, options: dict) -> str:
    """Who "Specific user (test)" opens on: the connected admin's own address when it is an active
    user, else "" (a blank choice). It once opened on whoever sorted first — a colleague, whose live
    signature the page's default path (Preview, Apply) then overwrote."""
    try:
        admin = st.vault.oauth_admin_email(st.connector.domain) if st.vault is not None else ""
    except Exception:  # noqa: BLE001 — an unreadable credential just means "no default"
        admin = ""
    return next((e for e in options["users"] if admin and e.lower() == admin), "")


@router.get("", response_class=HTMLResponse)
async def page(request: Request) -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _SIGNATURES_PAGE, {"connected": False})
    try:
        users = await st.users()
        groups = await st.groups(stale_ok=True)
    except Exception as exc:
        return TEMPLATES.TemplateResponse(
            request, _SIGNATURES_PAGE,
            {"connected": True, "error": friendly(exc), "options": {"ous": [], "departments": [], "locations": [], "users": []}, "groups": [], "variables": sig.VARIABLES, "test_user": ""},
        )
    options = sig.scope_options(users)
    return TEMPLATES.TemplateResponse(
        request, _SIGNATURES_PAGE,
        {"connected": True, "options": options, "groups": [g.email for g in groups], "variables": sig.VARIABLES,
         "test_user": _test_user(st, options)},
    )


@router.post("/preview", response_class=HTMLResponse)
async def preview(
    request: Request,
    template: Annotated[str, Form()] = "",
    scope_type: Annotated[str, Form()] = "user",
    scope_value: Annotated[str, Form()] = "",
) -> HTMLResponse:
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the directory read: what the preview is bound to (web/previews.py)
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {"error": NOT_CONNECTED})
    try:
        users = await st.users()
    except Exception as exc:
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {"error": friendly(exc)})
    try:
        matched = await _matched(st, users, scope_type, scope_value)
    except Exception as exc:  # noqa: BLE001 - who is in scope is unknown: said, never "0 users"
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {
            "error": f"Couldn't read the members of {scope_value}, so who it applies to isn't known. {friendly(exc)}"})
    # A render that is one of GAM's file keywords would be read as "load a file", not set (failure log 2026-11-20).
    as_file = [(u.primary_email, word) for u in matched if (word := signature_read_as_file(sig.render_signature(template, u)))]
    if as_file:
        who = ", ".join(email for email, _ in as_file[:5]) + (f" and {len(as_file) - 5} more" if len(as_file) > 5 else "")
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {"error": (
            f"For {who} this template's signature is “{as_file[0][1]}”, and GAM reads it as a file to load, not a "
            "signature. Change the text.")})
    return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL,
                                      _preview_ctx(st, template, matched, _form_key(template, scope_type, scope_value),
                                                   tenant))


def _preview_ctx(st, template: str, matched, key, tenant: tuple) -> dict:
    """The confirm step for ``template`` on ``matched``, both held under a single-use token for ``key``,
    bound to ``tenant`` — the one the request read ``matched`` on (web/previews.py)."""
    sample = matched[0] if matched else None
    decision = guard.evaluate(_previews(matched), typed_count_above=guard.COUNT_CONFIRM_ABOVE)
    return {"rendered": sig.render_signature(template, sample) if sample else "", "count": len(matched),
            "sample": sample, "warning": sig.smart_quote_warning(template),
            "typed_count": decision.requires_typed_count,
            "token": st.previews.hold(_FLOW, key, (template, matched), tenant=tenant) if matched else ""}


@router.post("/retry", response_class=HTMLResponse)
async def retry(request: Request, job: Annotated[str, Form()] = "") -> HTMLResponse:
    """Retry the N that failed (plan U5): the normal preview and confirm step for exactly a finished
    apply's failed people, with the template it ran. It writes nothing; its Apply is ``/apply``'s."""
    st = request.app.state.gamgui
    tenant = st.tenant_key()   # before the directory read: what the preview is bound to (web/previews.py)
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {"error": NOT_CONNECTED, "retry": job})
    done, refusal = retry_of(st.jobs, job, ("signatures", SIGNATURES_FAST))
    if done is None:
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {"error": refusal, "retry": job})
    try:
        users = await st.users()
    except Exception as exc:
        return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL, {"error": friendly(exc), "retry": job})
    failed = {e.lower() for e in done.failed_items}
    matched = [u for u in users if u.primary_email.lower() in failed and not u.suspended]
    ctx = _preview_ctx(st, str(done.retry), matched, retry_key(done.id), tenant)
    return TEMPLATES.TemplateResponse(request, _PREVIEW_PARTIAL,
                                      {**ctx, "retry": done.id, "gone": len(failed) - len(matched)})


@router.post("/apply", response_class=HTMLResponse)
async def apply(
    request: Request,
    template: Annotated[str, Form()] = "",
    scope_type: Annotated[str, Form()] = "user",
    scope_value: Annotated[str, Form()] = "",
) -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": NOT_CONNECTED})
    form = await request.form()
    # The previewed template and people, or nothing: a used, expired or missing preview, or a scope or
    # template edited since, is refused rather than run on values the preview never showed. A retry's
    # preview held its people under the failed job, not the live form.
    retried = str(form.get("retry") or "")
    key = retry_key(retried) if retried else _form_key(template, scope_type, scope_value)
    held, refusal = st.previews.take(_FLOW, str(form.get(TOKEN_FIELD) or ""), key,
                                     again="click Retry again" if retried else "click Preview again")
    if refusal:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": refusal})
    template, matched = held
    fast_path = str(form.get("fast") or "") == "1" and not retried and len(matched) > 1   # roadmap 5.4, opt-in
    # Only via the preview's Apply button, and over COUNT_CONFIRM_ABOVE people with the previewed count typed.
    refusal = guard.enforce(_previews(matched), form, confirm_step=True, typed_count_above=guard.COUNT_CONFIRM_ABOVE)
    if refusal:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": refusal})

    # Run the (potentially minutes-long) per-user loop in the background and report progress by polling,
    # so the UI never looks frozen on a large apply.
    n, who = len(matched), "the whole company" if scope_type == "company" else scope_value.strip()
    users_n = f"{n} user{'s' if n != 1 else ''}"
    try:
        kept = signature_backups(st).start(f"retry of {who}" if retried else who)
    except OSError as exc:
        logger.warning("making a signature backup failed", exc_info=exc)
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {
            "error": "Couldn't make a place on this computer to keep the old signatures, so nothing was replaced."})
    job = register_job(st.jobs, Job(total=n, kind=SIGNATURES_FAST if fast_path else "signatures", retry=template,
                                     title=f"Signature retry — {users_n}" if retried else
                                     f"Signature for {who} — {users_n}{', one GAM call' if fast_path else ''}"))
    job.task = asyncio.create_task((_run_fast if fast_path else _run_apply)(job, st.connector, matched, template, kept))
    return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"job": job})


@router.get("/apply/status", response_class=HTMLResponse)
async def apply_status(request: Request, job: str = "") -> HTMLResponse:
    st = request.app.state.gamgui
    j = st.jobs.get(job)
    if j is None:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": "That apply job is no longer available — re-run apply."})
    return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"job": j})


# --- saved templates: load / save-as / delete ----------------------------------------------------

@router.get("/templates", response_class=HTMLResponse)
async def list_templates(request: Request) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(request, _TEMPLATES_PARTIAL, _tctx(signature_store(request)))


@router.post("/templates/save", response_class=HTMLResponse)
async def save_template(
    request: Request,
    name: Annotated[str, Form()] = "",
    template: Annotated[str, Form()] = "",
) -> HTMLResponse:
    # `template` rides in via hx-include="#sig-form" — the CURRENT editor content — while `name`
    # comes from the save form's own input.
    store = signature_store(request)
    try:
        store.save(name, template)
    except ValueError as exc:
        return TEMPLATES.TemplateResponse(request, _TEMPLATES_PARTIAL, _tctx(store, error=str(exc)))
    return TEMPLATES.TemplateResponse(request, _TEMPLATES_PARTIAL, _tctx(store, saved=name.strip()))


@router.post("/templates/delete", response_class=HTMLResponse)
async def delete_template(request: Request, name: Annotated[str, Form()] = "") -> HTMLResponse:
    store = signature_store(request)
    store.delete(name)
    return TEMPLATES.TemplateResponse(request, _TEMPLATES_PARTIAL, _tctx(store))


# --- Put Back (roadmap 4.1) ------------------------------------------------------------------------------------------------
# A kept run's old signatures, set again. The preview names who goes back and who can't (GAM would read the old one as a
# file, or change it on the way in); the run reads each person's signature first, leaves alone anyone whose signature
# isn't what that run left there any more, keeps what it replaces (so a Put Back can be put back too), and sets the old one.
_PUTBACK_FLOW = "signature_putback"
_PUTBACK_SHOWN = 200
_KEPT_PARTIAL = "_sig_kept.html"
_PUTBACK_PARTIAL = "_sig_putback.html"


@router.get("/kept", response_class=HTMLResponse)
async def kept_runs(request: Request) -> HTMLResponse:
    """The kept runs, newest first: at most KEEP_RUNS, each with how many people it holds."""
    st = request.app.state.gamgui
    return TEMPLATES.TemplateResponse(request, _KEPT_PARTIAL, {"runs": signature_backups(st).runs(), "now": time.time()})


@router.post("/putback/preview", response_class=HTMLResponse)
async def putback_preview(request: Request, run: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    tenant = st.tenant_key()
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _PUTBACK_PARTIAL, {"error": NOT_CONNECTED})
    try:
        kept = signature_backups(st).load(run)
    except backups.BackupProblem as exc:
        return TEMPLATES.TemplateResponse(request, _PUTBACK_PARTIAL, {"error": f"That run can't be put back: {exc}."})
    puts, left_out = backups.put_back_plan(kept)
    items = [(e.email, e.previous, backups.gam_stored(e.set)) for e in puts]
    token = st.previews.hold(_PUTBACK_FLOW, ("putback", kept.id), (kept.what, items), tenant=tenant) if items else ""
    decision = guard.evaluate(_previews_of([e.email for e in puts]), typed_count_above=guard.COUNT_CONFIRM_ABOVE)
    return TEMPLATES.TemplateResponse(request, _PUTBACK_PARTIAL, {
        "run": kept, "puts": puts[:_PUTBACK_SHOWN], "count": len(puts), "left_out": left_out, "token": token,
        "typed_count": decision.requires_typed_count})


def _previews_of(emails):
    return guard.changes(emails, RiskLevel.LOW, "Put back a signature")


@router.post("/putback", response_class=HTMLResponse)
async def putback(request: Request, run: Annotated[str, Form()] = "") -> HTMLResponse:
    st = request.app.state.gamgui
    if st.connector is None:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": NOT_CONNECTED})
    form = await request.form()
    held, refusal = st.previews.take(_PUTBACK_FLOW, str(form.get(TOKEN_FIELD) or ""), ("putback", run),
                                     again="click Put back… again")
    if refusal:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": refusal})
    what, items = held
    refusal = guard.enforce(_previews_of([email for email, _, _ in items]), form, confirm_step=True,
                            typed_count_above=guard.COUNT_CONFIRM_ABOVE)
    if refusal:
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"error": refusal})
    try:
        kept = signature_backups(st).start(f"put back of {what}")
    except OSError as exc:
        logger.warning("making a signature backup failed", exc_info=exc)
        return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {
            "error": "Couldn't make a place on this computer to keep the current signatures, so nothing was put back."})
    n = len(items)
    job = register_job(st.jobs, Job(total=n, kind="signatures", title=f"Put back signatures — {n} user{'s' if n != 1 else ''}"))
    job.task = asyncio.create_task(_run_writes(job, st.connector, items, kept))
    return TEMPLATES.TemplateResponse(request, _APPLY_PARTIAL, {"job": job})
