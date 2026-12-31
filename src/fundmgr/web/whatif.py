"""
What-If Lab routes — mounted at /whatif.

Generation runs in a daemon thread (an N-sample consensus call at high
reasoning effort takes minutes) and the page polls the job endpoint. One job
at a time: these runs are LLM-cost-bearing and the Pi doesn't need a queue.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, Field

from fundmgr import regions, styles
from fundmgr.engine import whatif as engine
from fundmgr.web import nav
from fundmgr.engine.whatif import (
    MAX_RUNS, MAX_STYLE_BRIEF, MODEL_OPTIONS, generate_whatif, list_profiles,
    list_results, promote_to_sleeve,
)

logger = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).parent / "templates"
_jinja_env = Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), autoescape=True)
nav.install(_jinja_env)

router = APIRouter(prefix="/whatif")

# Single-slot job registry. The last job is also written to disk without its
# result, so a restart leaves a job that says it was cut short, with its settings.
_job_lock = threading.Lock()
# {id, status: running|done|error|stopped, params, result, run_id, error, started,
#  finished, stage, done, total}
_job: dict | None = None
LAST_JOB = "last-job.json"
CUT_SHORT = "The server restarted while it was running."


class GenerationStopped(Exception):
    """Raised inside a generation whose job was stopped, to abandon it."""


MAX_CAPITAL_SEK = 1_000_000_000  # sanity ceiling on the amount being placed


class GenerateRequest(BaseModel):
    profile: str
    provider: str | None = None
    model_id: str | None = None
    n_runs: int = Field(default=1, ge=1, le=MAX_RUNS)
    include_macro: bool = True
    # None = use the profile's own capital
    capital_sek: float | None = Field(default=None, gt=0, le=MAX_CAPITAL_SEK)
    deploy_full: bool = False
    # Refetch the screened candidates before deciding. Off = cache-only, fast.
    refresh_prices: bool = True
    # Ask each opened name for its kill/add criteria, target price and sizing
    # plan. Off by default — it costs output tokens and only pays off for a run
    # that might be promoted to a live sleeve.
    monitoring_plan: bool = False
    # Geographic mix, {region code: % of NAV}. Empty = no regional constraint;
    # an explicit 0 excludes a region. Validated against fundmgr.regions below.
    region_targets: dict[str, float] = Field(default_factory=dict)
    region_tolerance_pct: float | None = Field(default=None, ge=0, le=100)
    # Risk/quality mix, same shape. Blank = unconstrained, 0 = excluded.
    style_targets: dict[str, float] = Field(default_factory=dict)
    style_tolerance_pct: float | None = Field(default=None, ge=0, le=100)
    # Free text for the tilt no bucket captures. Steers selection inside the
    # mandate; relaxes nothing.
    style_brief: str = Field(default="", max_length=MAX_STYLE_BRIEF)


def _keep(job: dict) -> None:
    """Best effort: a job that cannot be written down still runs."""
    try:
        engine.write_json(engine.WHATIF_DIR / LAST_JOB,
                          {**{k: v for k, v in job.items() if k != "result"}, "pid": os.getpid()})
    except Exception as exc:
        logger.warning("What-if: could not write the job down: %s", exc)


def _alive(pid: object) -> bool:
    try:
        os.kill(int(pid), 0)  # type: ignore[call-overload]
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


def last_job() -> dict | None:
    """The job in the slot, or the last one there was, without its result."""
    with _job_lock:
        if _job:
            return {k: v for k, v in _job.items() if k != "result"}
    try:
        job = json.loads((engine.WHATIF_DIR / LAST_JOB).read_text())
        # Written by this process means by an earlier life of it: _job is empty.
        if job["status"] == "running" and (job.get("pid") == os.getpid() or not _alive(job.get("pid"))):
            job.update(status="error", error=CUT_SHORT)
        return job
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _update(job_id: str, **changes) -> bool:
    """Change a job that is still running. False when it was stopped or replaced."""
    with _job_lock:
        if not _job or _job["id"] != job_id or _job["status"] != "running":
            return False
        _job.update(changes)
        _keep(_job)
    return True


def stop_job(job_id: str) -> bool:
    """Stop a running generation: the slot is free at once and its result is not kept."""
    return _update(job_id, status="stopped", finished=time.time())


def _run_job(job_id: str, req: GenerateRequest) -> None:
    def progress(stage: str, done: int, total: int) -> None:
        if not _update(job_id, stage=stage, done=done, total=total):
            raise GenerationStopped

    try:
        result = generate_whatif(
            config_name=req.profile,
            provider=req.provider,
            model_id=req.model_id,
            n_runs=req.n_runs,
            include_macro=req.include_macro,
            capital_sek=req.capital_sek,
            deploy_full=req.deploy_full,
            refresh_prices=req.refresh_prices,
            monitoring_plan=req.monitoring_plan,
            region_targets=req.region_targets,
            region_tolerance_pct=req.region_tolerance_pct,
            style_targets=req.style_targets,
            style_tolerance_pct=req.style_tolerance_pct,
            style_brief=req.style_brief,
            progress=progress,
        )
        _update(job_id, status="done", result=result, run_id=result.get("id"), finished=time.time())
    except GenerationStopped:
        logger.info("What-if: job %s was stopped", job_id)
    except Exception as e:
        _update(job_id, status="error", error=str(e), finished=time.time())


@router.get("/", response_class=HTMLResponse)
def whatif_page(request: Request):
    with _job_lock:
        active_job_id = _job["id"] if _job and _job["status"] == "running" else None
    tmpl = _jinja_env.get_template("whatif.html")
    return HTMLResponse(tmpl.render(
        request=request,
        profiles=list_profiles(),
        model_options=MODEL_OPTIONS,
        region_options=regions.options(),
        region_tolerance_pct=regions.DEFAULT_TOLERANCE_PCT,
        style_options=styles.options(),
        style_tolerance_pct=styles.DEFAULT_TOLERANCE_PCT,
        max_style_brief=MAX_STYLE_BRIEF,
        max_runs=MAX_RUNS,
        results=list_results(limit=20),
        active_job_id=active_job_id,
        active_page="whatif",
    ))


def start_job(req: GenerateRequest) -> str:
    """Check the request and start it. Raises HTTPException, 409 while one is running."""
    global _job
    valid_profiles = {p["config"] for p in list_profiles()}
    if req.profile not in valid_profiles:
        raise HTTPException(status_code=400, detail=f"Unknown profile: {req.profile}")
    # Model override must be one of the offered pairs (or absent = profile default)
    if req.provider or req.model_id:
        valid_models = {(m["provider"], m["model_id"]) for m in MODEL_OPTIONS}
        if (req.provider, req.model_id) not in valid_models:
            raise HTTPException(status_code=400, detail="Unknown provider/model combination")
    # Named here rather than left to clean_targets' silent drop: a mistyped
    # bucket would otherwise come back as a run that quietly ignored the mix.
    for label, submitted, dial in (("region", req.region_targets, regions),
                                   ("style", req.style_targets, styles)):
        unknown = sorted(set(submitted) - set(dial.SCHEME.codes))
        if unknown:
            raise HTTPException(status_code=400,
                                detail=f"Unknown {label}(s): {', '.join(unknown)}")
        try:
            dial.clean_targets(submitted)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None

    with _job_lock:
        if _job and _job["status"] == "running":
            raise HTTPException(status_code=409, detail="A generation is already running")
        job_id = uuid.uuid4().hex[:12]
        _job = {
            "id": job_id,
            "status": "running",
            "params": req.model_dump(),
            "result": None,
            "error": None,
            "run_id": None,
            "started": time.time(),
            "finished": None,
            "stage": None,
            "done": 0,
            "total": 0,
        }
        _keep(_job)

    threading.Thread(target=_run_job, args=(job_id, req), daemon=True).start()
    return job_id


@router.post("/api/generate")
def api_generate(req: GenerateRequest):
    return {"job_id": start_job(req)}


@router.get("/api/jobs/{job_id}")
def api_job_status(job_id: str):
    with _job_lock:
        if not _job or _job["id"] != job_id:
            raise HTTPException(status_code=404, detail="Unknown job")
        return {
            "id": _job["id"],
            # This page knows running, done and error only.
            "status": "error" if _job["status"] == "stopped" else _job["status"],
            "params": _job["params"],
            "elapsed_s": round(time.time() - _job["started"], 1),
            "result": _job["result"],
            "error": "Stopped" if _job["status"] == "stopped" else _job["error"],
        }


class PromoteRequest(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    capital_sek: float | None = Field(default=None, gt=0, le=MAX_CAPITAL_SEK)
    # False imports the plan only and lets positions appear as fills are
    # recorded — the same default as `fund paper-import`, and the safe one:
    # True spends the capital at live prices immediately.
    execute: bool = False


@router.post("/api/results/{run_id}/promote")
def api_promote(run_id: str, req: PromoteRequest):
    """Turn a stored what-if into a live sleeve watched by `fund paper-track`."""
    try:
        return promote_to_sleeve(
            run_id,
            name=req.name,
            capital_sek=req.capital_sek,
            execute=req.execute,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
