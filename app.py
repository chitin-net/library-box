#!/usr/bin/env python3
"""FastAPI process entrypoint. Boots only if the I1 tag contract holds.

Intake ENQUEUES and returns 202. A QueueWorker drains QUEUED jobs; generation
is serialized (I6). Inbox reads are session-gated (I8).
Set LIBRARYBOX_WORKER=1 to start the loop in-process.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from dispatcher import JobState, JobStore
from librarybox.config import Config, REPO_ROOT
from librarybox.forms import CONSENT_COPY, all_forms, consent_allowed, disclaimer_for, get_form
from librarybox.uplink import indicator_for
from librarybox.i18n import SUPPORTED, normalize_language
from librarybox.identity import AuthError, COOKIE, IdentityStore, SESSION_TTL_S, User
from librarybox.media_api import init_media as _init_media, register as _register_media
from librarybox.queue_worker import QueueWorker
from librarybox.validation import TagContractError, validate_from_paths
from worker import Intake, Worker

PUBLIC_DIR = REPO_ROOT / "public"

log = logging.getLogger("librarybox")

PORTAL_ONLY_REFUSAL = (
    "This box is running in portal-only mode: it can browse the archives and "
    "play media, but it is not set up to answer medical, water-safety, dosing "
    "or other questions that depend on searching the archives. Ask a health "
    "worker or a qualified person instead."
)


def _active_model(application, cfg) -> Optional[str]:
    """The tag the worker is actually using. `cfg.ollama_model` is None until a
    tier posture resolves it (I14), so reporting it directly would show null on
    a perfectly healthy box."""
    w = getattr(application.state, "worker", None)
    if w is not None:
        inner = getattr(w.local, "inner", w.local)
        tag = getattr(inner, "model", None)
        if tag:
            return tag
    return cfg.ollama_model


def _needs_real_retrieval(policies, domain: str, subintent: str) -> bool:
    """Domains where an answer is only safe if retrieval actually worked —
    the ground-or-refuse set. On a portal-only node these are refused rather
    than answered out of a stand-in embedding space."""
    try:
        return policies.resolve(domain, subintent).grounding == "ground_or_refuse"
    except KeyError:
        return True                    # unknown profile: fail closed


class IntakeBody(BaseModel):
    domain: str
    subintent: str
    fields: dict = Field(default_factory=dict)
    free_text: str = ""
    consent_egress: bool = False


class EnrollBody(BaseModel):
    username: str
    password: str


class LoginBody(BaseModel):
    username: str
    password: str


class RecoverBody(BaseModel):
    username: str
    recovery_code: str
    new_password: str


class OperatorResetBody(BaseModel):
    username: str
    new_password: str


class LanguageBody(BaseModel):
    language: str


def _require_user(request: Request) -> User:
    ident: IdentityStore = request.app.state.identity
    user = ident.user_from_session(request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="login required")
    return user


def _set_session(response: Response, raw: str) -> None:
    response.set_cookie(
        COOKIE, raw, httponly=True, samesite="lax",
        max_age=int(SESSION_TTL_S), path="/",
    )


def create_app(
    config: Config | None = None,
    worker: Worker | None = None,
    start_loop: bool | None = None,
    identity: IdentityStore | None = None,
) -> FastAPI:
    cfg = config or Config.load()
    if start_loop is None:
        start_loop = os.environ.get("LIBRARYBOX_WORKER", "0") == "1"

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        try:
            policies = validate_from_paths(
                cfg.policies_path, cfg.tag_fixture_path,
                qdrant_path=cfg.qdrant_path, qdrant_url=cfg.qdrant_url,
                collection=cfg.qdrant_collection,
            )
        except TagContractError:
            log.exception("I1 tag-contract validation failed")
            raise
        store = worker.store if worker is not None else JobStore(str(cfg.jobs_db_path))
        ident = identity or IdentityStore(str(cfg.jobs_db_path), operator_mode=cfg.operator_mode)
        application.state.config = cfg
        application.state.policies = policies
        application.state.store = store
        application.state.identity = ident
        application.state.worker = worker
        application.state.queue_worker = None
        # M1(c): media is a separate capability class. A broken library, a
        # missing manifest, or a bad media block must never stop the box from
        # ANSWERING — so every failure here degrades media, not the knowledge
        # path. (An invalid media *block* still fails validate_from_paths above,
        # which is the operator-error case worth failing loudly on.)
        _init_media(application, cfg, policies)
        if worker is not None:
            qw = QueueWorker(worker)
            application.state.queue_worker = qw
            if start_loop:
                from librarybox.queue_worker import shed_depth_from_env

                threading.Thread(
                    target=qw.run_forever, name="lb-queue", daemon=True,
                    kwargs={"shed_non_medical_over": shed_depth_from_env()},
                ).start()
        log.info(
            "librarybox up  model=%s  embed=%s  db=%s  worker=%s",
            cfg.ollama_model, cfg.embed_model, cfg.jobs_db_path,
            "loop" if start_loop and worker else ("injected" if worker else "none"),
        )
        if worker is None:
            log.warning(
                "NO WORKER WIRED: /api/intake will answer 503 and this box "
                "cannot answer questions. That is correct for tests and for a "
                "portal-only node; a serving node must run `uvicorn serve:app` "
                "instead of `uvicorn app:app`."
            )
        yield
        if application.state.queue_worker is not None:
            application.state.queue_worker.stop()
        store.db.close()

    application = FastAPI(title="Library Box", lifespan=lifespan)

    @application.get("/")
    def portal():
        page = PUBLIC_DIR / "index.html"
        if not page.is_file():
            raise HTTPException(status_code=404, detail="portal missing")
        return FileResponse(page)

    @application.get("/api/forms")
    def forms():
        pol = application.state.policies
        out = []
        for f in all_forms(pol):
            d = f.as_dict()
            # Mark rather than hide: a form that silently vanishes looks like a
            # missing feature; one labeled unavailable tells the user why and
            # tells the operator what to fix.
            d["unavailable"] = bool(
                cfg.portal_only and _needs_real_retrieval(pol, f.domain, f.subintent)
            )
            d["unavailable_reason"] = PORTAL_ONLY_REFUSAL if d["unavailable"] else None
            out.append(d)
        return {
            "consent_copy": CONSENT_COPY,
            "portal_only": cfg.portal_only,
            "forms": out,
        }

    @application.get("/api/forms/{domain}/{subintent}")
    def form_one(domain: str, subintent: str):
        try:
            spec = get_form(application.state.policies, domain, subintent)
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown form")
        return spec.as_dict()

    @application.get("/api/health")
    @application.get("/health")
    def health():
        store: JobStore = application.state.store
        qw: Optional[QueueWorker] = application.state.queue_worker
        return {
            "ok": True,
            "model": _active_model(application, cfg),
            "embed_model": cfg.embed_model,
            "queue_depth": store.count(JobState.QUEUED),
            "generation_in_flight": qw.generation_in_flight if qw else 0,
            "medical_queued": store.count_medical_queued(),
        }

    @application.post("/api/auth/enroll")
    def enroll(body: EnrollBody, response: Response):
        ident: IdentityStore = application.state.identity
        try:
            user, recovery = ident.enroll(body.username, body.password)
        except AuthError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        raw = ident.create_session(user)
        _set_session(response, raw)
        return {
            "username": user.username,
            "user_id": user.id,
            "is_operator": user.is_operator,
            "recovery_code": recovery,
        }

    @application.post("/api/auth/login")
    def login(body: LoginBody, response: Response):
        ident: IdentityStore = application.state.identity
        try:
            user = ident.login(body.username, body.password)
        except AuthError as e:
            raise HTTPException(status_code=401, detail=str(e)) from e
        raw = ident.create_session(user)
        _set_session(response, raw)
        return {"username": user.username, "user_id": user.id, "is_operator": user.is_operator}

    @application.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        ident: IdentityStore = application.state.identity
        ident.drop_session(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @application.post("/api/auth/recover")
    def recover(body: RecoverBody, response: Response):
        ident: IdentityStore = application.state.identity
        try:
            user = ident.recover(body.username, body.recovery_code, body.new_password)
        except AuthError as e:
            raise HTTPException(status_code=401, detail=str(e)) from e
        raw = ident.create_session(user)
        _set_session(response, raw)
        return {"username": user.username, "user_id": user.id}

    @application.post("/api/auth/operator-reset")
    def operator_reset(body: OperatorResetBody, request: Request):
        op = _require_user(request)
        ident: IdentityStore = application.state.identity
        try:
            user = ident.operator_reset(op, body.username, body.new_password)
        except AuthError as e:
            code = 403 if "operator" in str(e) else 400
            raise HTTPException(status_code=code, detail=str(e)) from e
        return {"username": user.username, "reset": True}

    @application.get("/api/me")
    def me(request: Request):
        user = _require_user(request)
        return {
            "username": user.username,
            "user_id": user.id,
            "is_operator": user.is_operator,
            "language": user.language,
        }

    @application.get("/api/languages")
    def languages():
        return {"languages": [{"code": c, "name": n} for c, n in SUPPORTED.items()]}

    @application.put("/api/me/language")
    def set_language(body: LanguageBody, request: Request):
        user = _require_user(request)
        ident: IdentityStore = application.state.identity
        updated = ident.set_language(user.id, body.language)
        return {"language": updated.language}

    @application.post("/api/intake")
    @application.post("/intake")
    def intake(body: IntakeBody, request: Request):
        user = _require_user(request)
        w: Optional[Worker] = application.state.worker
        if w is None:
            # Name the fix: this is otherwise a box that serves the portal,
            # takes sign-ups, and refuses every question.
            raise HTTPException(
                status_code=503,
                detail="worker not configured — this process was started from "
                       "app:app, which has no worker. Serve `serve:app` instead "
                       "(see serve.py).",
            )
        try:
            get_form(application.state.policies, body.domain, body.subintent)
        except KeyError:
            raise HTTPException(status_code=400, detail="unknown form")
        if cfg.portal_only and _needs_real_retrieval(
            application.state.policies, body.domain, body.subintent
        ):
            # A stand-in embedder cannot honestly serve a ground-or-refuse
            # domain: the score floors were calibrated in a different embedding
            # space, so "no relevant match" stops meaning anything.
            raise HTTPException(status_code=503, detail=PORTAL_ONLY_REFUSAL)
        # I3: local_only profiles cannot be consented, even if the client sends the flag.
        allowed = consent_allowed(application.state.policies, body.domain, body.subintent)
        consent = bool(body.consent_egress) and allowed
        job_id = w.enqueue(Intake(
            user_id=user.id, domain=body.domain, subintent=body.subintent,
            fields=body.fields, free_text=body.free_text,
            consent_egress=consent,
            language=normalize_language(user.language),
        ))
        return JSONResponse(
            {"job_id": job_id, "state": JobState.QUEUED.value},
            status_code=202,
        )

    def _expire(store: JobStore) -> None:
        store.expire_answers(
            ttl_days=cfg.inbox_ttl_days,
            protection_ttl_days=cfg.inbox_protection_ttl_days,
        )

    def _job_payload(j) -> dict:
        # I12/I13: both answers stay visible with their sources (no silent
        # overwrite); grounding_mode tells the UI how much authority to render.
        from librarybox.provenance import sources_list

        return {
            "job_id": j.id,
            "state": j.state.value,
            "policy_key": j.policy_key,
            "answer_local": j.answer_local,
            "answer_remote": j.answer_remote,
            "grounding_mode": j.grounding_mode,
            "sources": sources_list(j.chunks),
            "evidence": json.loads(j.evidence_json or "[]"),
            "verification": json.loads(j.verification_json or "{}"),
            # Display contract the portal renders structurally (never re-parsed
            # in the browser): {"local": {...}, "remote": {...}}.
            "render": json.loads(j.render_json or "{}"),
            "created_at": j.created_at,
            "disclaimer": disclaimer_for(j.policy_key),
            "indicator": indicator_for(j),
        }

    @application.get("/api/inbox")
    def inbox(request: Request):
        user = _require_user(request)
        store: JobStore = application.state.store
        _expire(store)
        return {"items": [_job_payload(j) for j in store.for_user(user.id)]}

    @application.get("/api/inbox/{job_id}")
    @application.get("/api/jobs/{job_id}")
    def inbox_item(job_id: str, request: Request):
        user = _require_user(request)
        store: JobStore = application.state.store
        _expire(store)
        job = store.get(job_id)
        if job is None or job.user_id != user.id:
            raise HTTPException(status_code=404, detail="unknown job")
        return _job_payload(job)

    @application.get("/api/ops")
    def ops(request: Request):
        user = _require_user(request)
        if not user.is_operator:
            raise HTTPException(status_code=403, detail="operator only")
        store: JobStore = application.state.store
        w: Optional[Worker] = application.state.worker
        qw = application.state.queue_worker
        ready = None
        model = _active_model(application, cfg)
        if w is not None:
            inner = getattr(w.local, "inner", w.local)
            if hasattr(inner, "ready"):
                ready = bool(inner.ready())
            model = getattr(inner, "model", model)
        by_state = {s.value: store.count(s) for s in JobState}
        return {
            "queue_depth": store.count(JobState.QUEUED),
            "medical_queued": store.count_medical_queued(),
            "by_state": by_state,
            "generation_in_flight": qw.generation_in_flight if qw else 0,
            "model": model,
            "model_ready": ready,
            "uplink": None,
        }

    class ProfilerBody(BaseModel):
        panel_w: float
        sun_hours: float
        battery_wh: float
        cloudy_days: float
        escalations_per_day: float
        windows_per_day: int = 3
        window_hours: float = 0.25
        platform: str = "pi5"
        accept: bool = False

    @application.post("/api/ops/profiler")
    def profiler(body: ProfilerBody, request: Request):
        user = _require_user(request)
        if not user.is_operator:
            raise HTTPException(status_code=403, detail="operator only")
        from librarybox.profiler import (
            Inputs, apply_recommendation, evaluate, load_constants,
        )
        c = load_constants()
        report = evaluate(Inputs(
            panel_w=body.panel_w, sun_hours=body.sun_hours,
            battery_wh=body.battery_wh, cloudy_days=body.cloudy_days,
            escalations_per_day=body.escalations_per_day,
            windows_per_day=body.windows_per_day,
            window_hours=body.window_hours, platform=body.platform,
        ), c)
        if body.accept:
            rec = report.get("recommendation")
            if not rec:
                raise HTTPException(status_code=400, detail="no sustainable policy to accept")
            apply_recommendation(
                cfg.policies_path, rec,
                list((application.state.policies.uplink or {}).get("windows") or []),
            )
            report["applied"] = rec
        return report

    @application.delete("/api/inbox")
    def delete_inbox(request: Request):
        user = _require_user(request)
        store: JobStore = application.state.store
        n = store.wipe_user(user.id)
        return {"deleted": n}

    # Media library (M1–M5). Registered last and entirely self-contained: no
    # media route touches the worker, the store, or the retriever.
    _register_media(application, require_user=_require_user)

    return application


app = create_app()
