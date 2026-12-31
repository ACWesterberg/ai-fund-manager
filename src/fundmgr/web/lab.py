"""What the Lab shows: past what-if runs, one run, a generation under way, and the
form that starts one.

Reading only, and cheap: results are files on disk (`engine/whatif.py`) and the one
job slot lives in `web/whatif.py`, shared with the old page. Nothing here calls a
model or a price feed; the routes in `web/ui.py` do, when a form is sent.

The four-step form keeps everything in its address, so back, reload and "run it
again" are all the same thing: a link with the configuration in it.
"""
from __future__ import annotations

import json
import re
import statistics
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlencode

from pydantic import ValidationError

from fundmgr import paper, regions, styles
from fundmgr.engine import whatif as engine
from fundmgr.web import today as t
from fundmgr.web import whatif as jobs

PREFIX = "/ui/lab"
READY_DAYS = 7  # how long a finished run is news on Today

STEPS = ("Profile and amount", "Model and runs", "Mixes", "Deployment")
NEXT_LABELS = ("model", "mixes", "deployment")
REGION_LABELS = {b.code: b.label for b in regions.REGIONS}
STYLE_LABELS = {"quality": "Quality", "growth": "Growth", "speculative": "Higher risk",
                styles.UNCLASSIFIED: "Unclassified"}


# ── Names ─────────────────────────────────────────────────────────────────────

def fund_name(name: str) -> str:
    """'🧱 Buffett Screen — Claude' → 'Buffett Screen, Claude'. The real fund's profile
    loses its 'REAL money': a what-if built from it is not."""
    plain = re.sub(r"^[^\w]+", "", name or "").replace(" — REAL money", "")
    return plain.replace(" — ", ", ") or "What-if"


def short_amount(sek: float | None) -> str:
    if not sek:
        return ""
    if sek >= 1_000_000 and sek % 100_000 == 0:
        return f"{sek / 1_000_000:g}M"
    return f"{sek / 1000:g}k" if sek % 1000 == 0 else f"{sek:,.0f}"


def model_name(model_id: str) -> str:
    offered = next((m["label"] for m in engine.MODEL_OPTIONS if m["model_id"] == model_id), None)
    retired = re.fullmatch(r"claude-([a-z]+)-(\d+)-(\d{1,2})", model_id)
    if offered or not retired:
        return offered or model_id
    return f"Claude {retired[1].title()} {retired[2]}.{retired[3]}"


def _runs(n: int) -> str:
    return f"{n} run{'' if n == 1 else 's'}"


# ── Past runs ─────────────────────────────────────────────────────────────────

@dataclass
class Run:
    """One stored result, with what a page says about it."""
    raw: dict
    sleeve: dict | None = None  # {slug, name, kind} while the sleeve it became exists

    @property
    def id(self) -> str:
        return self.raw["id"]

    @property
    def amount(self) -> float:
        return float((self.raw.get("deployment") or {}).get("placed_sek")
                     or self.raw["profile"].get("capital_sek") or 0)

    @property
    def fund(self) -> str:
        return fund_name(self.raw["profile"].get("name", ""))

    @property
    def title(self) -> str:
        return f"{self.fund} {short_amount(self.amount)}".strip()

    @property
    def created(self) -> datetime | None:
        try:
            made = datetime.strptime(self.raw.get("created_at", ""), "%Y-%m-%d %H:%M UTC")
        except ValueError:
            return None
        return made.replace(tzinfo=timezone.utc)

    @property
    def n_runs(self) -> int:
        return int(self.raw["model"].get("n_runs") or 1)

    @property
    def buys(self) -> list[dict]:
        chosen = [a for a in self.raw["actions"] if a.get("side") == "buy" and a.get("approved")]
        return sorted(chosen, key=lambda a: -(a.get("target_weight_pct") or 0))

    @property
    def refused(self) -> list[dict]:
        return [a for a in self.raw["actions"] if not a.get("approved")]

    @property
    def unwatched(self) -> list[dict]:
        return [a for a in self.buys if not a.get("kill_criterion")]

    @property
    def tag(self) -> str:
        """What the row says when the run is not a sleeve."""
        return "not promoted" if self.buys else "no buys"


def _sleeves() -> dict[str, dict]:
    """{run id: the sleeve made from it}. A sleeve keeps the run it was made from as
    its pasted record, so a deleted sleeve leaves its run free to promote again."""
    found = {}
    for meta in paper.list_portfolios():
        try:
            _meta, store = paper.open_portfolio(meta["slug"])
            source = re.match(r'\{\s*"id":\s*"(whatif-[\w-]+)"', store.get_meta("paper_pasted_text") or "")
        except Exception:
            continue
        if source:
            found[source.group(1)] = {k: meta[k] for k in ("slug", "name", "kind")}
    return found


def _whole(raw: Any) -> bool:
    return (isinstance(raw, dict) and isinstance(raw.get("profile"), dict)
            and isinstance(raw.get("model"), dict) and isinstance(raw.get("actions"), list)
            and isinstance(raw.get("id"), str))


def past_runs() -> list[Run]:
    sleeves = _sleeves()
    runs = [Run(raw, sleeves.get(raw["id"])) for raw in engine.list_results(limit=None) if _whole(raw)]
    return sorted(runs, key=lambda r: (r.raw.get("created_at", ""), r.id), reverse=True)


def find_run(run_id: str) -> Run | None:
    try:
        raw = engine.load_result(run_id)
    except (FileNotFoundError, ValueError):
        return None
    return Run(raw, _sleeves().get(run_id)) if _whole(raw) else None


def sleeve_url(sleeve: Mapping[str, str]) -> str:
    """The sleeve's page is still the old one."""
    return f"/{'live' if sleeve['kind'] == 'live' else 'paper'}/{sleeve['slug']}"


# ── One run ───────────────────────────────────────────────────────────────────

_STATUS_WORDS = {"on_target": "inside", "short": "short", "over": "over", "excluded": "left out"}


def mix_rows(run: Run, kind: str) -> list[dict]:
    """Bars for the buckets that had a target, or got something without one."""
    mix = run.raw.get(kind) or {}
    if not mix.get("targets"):
        return []
    labels, rows = REGION_LABELS if kind == "regions" else STYLE_LABELS, []
    for row in mix.get("rows") or []:
        got, target = float(row.get("achieved_pct") or 0), row.get("target_pct")
        if target is None and got <= 0:
            continue
        floor, ceiling = row.get("floor_pct") or 0, row.get("ceiling_pct") or 0
        status = row.get("status", "")
        if target is None:
            words = "no target"
        elif target == 0:
            words = "left out" if got <= 0 else "should be left out"
        else:
            words = f"target {target:g} ± {mix.get('tolerance_pct', 0):g} · {_STATUS_WORDS.get(status, status)}"
        rows.append({"label": labels.get(row["code"], row["label"]), "got": got, "target": target,
                     "floor": min(floor, 100), "band": max(0, min(ceiling, 100) - min(floor, 100)),
                     "words": words, "status": status,
                     "missed": status in ("short", "over") or (target == 0 and got > 0)})
    return rows


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def verdict(run: Run) -> tuple[str, str]:
    """The headline of a run, and the line under it."""
    buys, invested = run.buys, run.raw.get("invested_pct")
    if not buys:
        reasons = [a.get("reason") for a in run.refused if a.get("reason")]
        if reasons:
            return "Nothing to buy", f"The model proposed {len(run.refused)}, and the rules refused them all."
        return "Nothing to buy", "The model proposed no buys that most of its runs agreed on."
    held = f"{len(buys)} holding{'' if len(buys) == 1 else 's'}"
    placed = f"{held}, {invested:g} % invested" if invested is not None else held
    rows = mix_rows(run, "regions") + mix_rows(run, "styles")
    if not rows:
        return placed, "No target mix was set."
    missed = [r for r in rows if r["missed"]]
    if not missed:
        aimed = [f"{n} {noun}{'' if n == 1 else 's'}" for noun, n in (
            ("region", sum(r["target"] is not None for r in mix_rows(run, "regions"))),
            ("style", sum(r["target"] is not None for r in mix_rows(run, "styles")))) if n]
        return "Inside the target mix", f"{_and(aimed)} with a target, all inside the tolerance. {placed}."
    said = _and([f"{r['label']} is {'short' if r['status'] == 'short' else 'over'} at {r['got']:g} %"
                 for r in missed])
    return "Outside the target mix", f"{said}. {placed}."


def holding_words(action: Mapping[str, Any]) -> str:
    """'Nordics · quality', or the ticker for runs stored before they were noted."""
    parts = [REGION_LABELS.get(action.get("region") or "", ""),
             STYLE_LABELS.get(action.get("style") or "", "").lower()]
    return " · ".join(p for p in parts if p) or action["ticker"]


def facts(run: Run) -> list[tuple[str, str]]:
    raw, out = run.raw, [("Amount", f"{run.amount:,.0f} SEK")]
    deployment, data = raw.get("deployment") or {}, raw.get("data") or {}
    if raw.get("invested_pct") is not None:
        out.append(("Invested", f"{raw['invested_pct']:g} %"))
    if deployment:
        out.append(("Deployment", "all now" if deployment.get("full_deploy")
                    else f"staged, at most {deployment.get('turnover_cap_pct', 0):g} % now"))
    out.append(("Model", model_name(raw["model"].get("model_id", ""))))
    sampling = raw.get("sampling") or {}
    if sampling.get("failed"):
        out.append(("Runs that came back", f"{sampling.get('succeeded')} of {sampling.get('requested')}"))
    if data.get("median_age_days") is not None:
        age = data["median_age_days"]
        out.append(("Prices", f"typically {age} day{'' if age == 1 else 's'} old" if age else "mostly from the same day"))
    out.append(("Macro picture", "included" if data.get("macro_included") else "left out"))
    if raw.get("elapsed_s"):
        out.append(("Took", took(raw["elapsed_s"])))
    return out


def took(seconds: float) -> str:
    minutes = round(seconds / 60)
    return "less than a minute" if minutes < 1 else f"{minutes} minute{'' if minutes == 1 else 's'}"


def quote(text: str, limit: int = 400) -> str:
    """The start of what the model wrote, cut between words."""
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def cautions(run: Run) -> list[str]:
    """What to hold against a run before trusting it."""
    out, raw = [], run.raw
    sampling, data, mix = raw.get("sampling") or {}, raw.get("data") or {}, raw.get("styles") or {}
    if sampling.get("failed"):
        out.append(f"{sampling['failed']} of {sampling.get('requested')} runs failed, so fewer had a say.")
    if data.get("stale_count"):
        n = data["stale_count"]
        out.append(f"{n} name{'' if n == 1 else 's'} had prices too old to buy on.")
    if mix.get("targets"):
        n = mix.get("unclassified_candidates") or 0
        out.append("A style is read from company figures. " + (
            f"{n} candidate{' was' if n == 1 else 's were'} missing them and count{'s' if n == 1 else ''} toward no style, "
            if n else "A name missing them counts toward no style, ") + "so a share can be higher than shown.")
    return out


# ── Promotion ─────────────────────────────────────────────────────────────────

KINDS = ("live", "paper")
MAX_NAME = 80
_promoting = threading.Lock()  # two presses must not make two sleeves


@dataclass
class Promotion:
    """What the sheet holds: the choice, the name, and what is wrong with either."""
    kind: str = ""
    name: str = ""
    errors: dict[str, str] = field(default_factory=dict)
    problem: str = ""


def read_promotion(run: Run, sent: Mapping[str, str]) -> Promotion:
    p = Promotion(kind=sent.get("kind", ""), name=" ".join((sent.get("name") or "").split()))
    if p.kind not in KINDS:
        p.kind, p.errors["kind"] = "", "Choose real or paper."
    if not re.search(r"\w", p.name):
        p.errors["name"] = "Give it a name."
    elif len(p.name) > MAX_NAME:
        p.errors["name"] = f"At most {MAX_NAME} characters."
    elif (paper.PAPER_DIR / f"{paper.slugify(p.name)}.db").exists():
        p.errors["name"] = "There is already a book with that name. Choose another."
    return p


def promote(run_id: str, p: Promotion) -> str:
    """Make the sleeve, and say what came of it. ValueError when it was not made."""
    with _promoting:
        run = find_run(run_id)
        if run is None:
            raise ValueError("The run is no longer there.")
        if run.sleeve:
            raise ValueError(f"This run is already the sleeve {run.sleeve['name']}.")
        made = engine.promote_to_sleeve(run_id, name=p.name, kind=p.kind)
    said = [f"{p.name} is now a {'paper' if p.kind == 'paper' else 'real'} sleeve."]
    skipped = [line.lstrip("⚠ ").partition(":")[0] for line in made["log"] if line.startswith("⚠")]
    if skipped:
        said.append(f"Not opened, for want of a price: {', '.join(skipped)}.")
    wanted = [k for k in ("regions", "styles") if (run.raw.get(k) or {}).get("targets")]
    if wanted and not (made["region_targets"] or made["style_targets"]):
        said.append("Its target mix could not be carried over.")
    return " ".join(said)


# ── The form ──────────────────────────────────────────────────────────────────

_MIXES = (("regions", "region", regions), ("styles", "style", styles))
_STEP_FIELDS: tuple[tuple[str, ...], ...] = (
    ("profile", "amount"),
    ("model", "runs"),
    tuple(f"region_{b.code}" for b in regions.REGIONS) + ("region_tolerance",)
    + tuple(f"style_{o['code']}" for o in styles.options()) + ("style_tolerance", "brief"),
    ("deploy", "refresh", "macro", "plan"),
)
FIELDS = tuple(name for step in _STEP_FIELDS for name in step)


@dataclass
class Setup:
    """What has been filled in so far, which step to show, and the request it makes."""
    values: dict[str, str]
    step: int = 1
    errors: dict[str, str] = field(default_factory=dict)
    profile: dict = field(default_factory=dict)
    request: jobs.GenerateRequest | None = None
    problem: str = ""
    sek: float | None = None  # the amount typed, when it could be read

    @property
    def amount(self) -> float:
        return self.sek or self.profile.get("capital_sek") or 0

    @property
    def title(self) -> str:
        return f"{fund_name(self.profile.get('name', ''))} {short_amount(self.amount)}".strip()

    @property
    def carried(self) -> list[tuple[str, str]]:
        """The other steps' values, to travel along as hidden fields."""
        here = _STEP_FIELDS[self.step - 1]
        return [(k, v) for k, v in self.values.items() if v and k not in here]

    @property
    def small(self) -> str:
        floor = self.profile.get("min_amount_sek") or 0
        if self.amount >= floor:
            return ""
        return (f"Below about {floor:,.0f} SEK even the largest position is smaller than "
                "the fund’s smallest trade, so most buys would be refused.")

    def summary(self) -> list[tuple[str, str]]:
        rows = []
        if self.step > 1:
            rows.append(("Profile · amount", f"{fund_name(self.profile['name'])} · {self.amount:,.0f} SEK"))
        if self.step > 2:
            rows.append(("Model · runs", f"{self.model_label} · {self.values['runs']}"))
        if self.step > 3 and self.request:
            rows += [(label, _mix_words(targets, labels)) for label, targets, labels in (
                ("Regions", self.request.region_targets, REGION_LABELS),
                ("Style", self.request.style_targets, STYLE_LABELS))]
        return rows

    @property
    def model_id(self) -> str:
        return self.values["model"].partition("/")[2] or self.profile.get("default_model", "")

    @property
    def model_label(self) -> str:
        return model_name(self.model_id)

    def mix(self, kind: str) -> list[dict]:
        """The rows of one mix, with where its slider and its band stand."""
        labels = REGION_LABELS if kind == "region" else STYLE_LABELS
        band = _number(self.values[f"{kind}_tolerance"]) or 0
        rows = []
        for code, label in labels.items():
            name = f"{kind}_{code}"
            value = _number(self.values[name])
            low = max(0, value - band) if value else 0
            high = min(100, value + band) if value else 0
            rows.append({"name": name, "label": label, "text": self.values[name], "value": value,
                         "low": low, "width": high - low, "words": band_words(value, band)})
        return rows

    def total(self, kind: str) -> str:
        labels = REGION_LABELS if kind == "region" else STYLE_LABELS
        return total_words([_number(self.values[f"{kind}_{code}"]) for code in labels])


def band_words(value: float | None, band: float) -> str:
    """Beside a bucket. ui.js says the same while the slider moves."""
    return "" if value is None else "left out" if value == 0 else f"± {band:g}"


def total_words(values: list[float | None]) -> str:
    given = [v for v in values if v is not None]
    if not given:
        return "No targets: the model chooses freely"
    total = sum(given)
    if total > 100:
        return f"Adds up to {total:g} %, which is more than all of it"
    return f"Adds up to {total:g} %" + ("" if total == 100 else f", the other {100 - total:g} % is free")


def _mix_words(targets: Mapping[str, float], labels: Mapping[str, str]) -> str:
    return ", ".join(f"{labels[code]} {pct:g}" for code, pct in targets.items()) or "no targets"


def _number(text: str) -> float | None:
    """'60', '12.5' or '12,5'. None for anything else, which the reader then names."""
    clean = re.sub(r"[\s%]", "", text).replace(",", ".")
    return float(clean) if re.fullmatch(r"\d{1,3}(\.\d+)?", clean) else None


def _sek(text: str) -> float | None:
    """'100000', '100 000' or '100,000'; never '100,5' read as a thousand and five."""
    clean = re.sub(r"\s|kr|SEK", "", text)
    if re.fullmatch(r"\d{1,3}(,\d{3})+", clean):
        clean = clean.replace(",", "")
    return float(clean) if re.fullmatch(r"\d{1,12}", clean) else None


def read_form(sent: Mapping[str, str], step: int = 1) -> Setup | None:
    """Read what the address or the form carried. None when there is no fund profile.

    The step shown is the one asked for, or the first earlier one with a mistake."""
    profiles = engine.list_profiles()
    if not profiles:
        return None
    values = {name: (sent.get(name) or "").strip() for name in FIELDS}
    setup = Setup(values, profile=next((p for p in profiles if p["config"] == values["profile"]), {}))
    errors = setup.errors
    if not setup.profile:
        if values["profile"]:
            errors["profile"] = "That profile is no longer there. Choose another."
        setup.profile = profiles[0]
        values["profile"] = profiles[0]["config"]
    if sent.get("chosen_for", values["profile"]) != values["profile"]:
        values["model"] = values["runs"] = ""  # another fund was picked: its own model and runs
    offered = {f"{m['provider']}/{m['model_id']}" for m in engine.MODEL_OPTIONS}
    own = f"{setup.profile['default_provider']}/{setup.profile['default_model']}"
    if values["model"] and values["model"] not in offered:
        errors["model"] = "That model is not offered here. Choose another."
        values["model"] = ""
    values["model"] = values["model"] or (own if own in offered else "")
    values["runs"] = values["runs"] or str(min(setup.profile["default_n_samples"], engine.MAX_RUNS))
    if values["runs"] not in map(str, range(1, engine.MAX_RUNS + 1)):
        errors["runs"], values["runs"] = f"Choose 1 to {engine.MAX_RUNS} runs.", "1"
    for name, default in (("deploy", "full"), ("refresh", "yes"), ("macro", "yes"), ("plan", "no"),
                          ("region_tolerance", f"{regions.DEFAULT_TOLERANCE_PCT:g}"),
                          ("style_tolerance", f"{styles.DEFAULT_TOLERANCE_PCT:g}")):
        values[name] = values[name] or default

    amount = _sek(values["amount"]) if values["amount"] else None
    if values["amount"] and (not amount or amount > jobs.MAX_CAPITAL_SEK):
        errors["amount"], amount = "Write a whole amount in SEK, like 100000.", None
    setup.sek = amount
    if len(values["brief"]) > engine.MAX_STYLE_BRIEF:
        errors["brief"] = f"At most {engine.MAX_STYLE_BRIEF:,} characters."
    mixes: dict[str, dict[str, float]] = {}
    for key, kind, dial in _MIXES:
        mixes[key] = {}
        for option in dial.options():
            name = f"{kind}_{option['code']}"
            if not values[name]:
                continue
            pct = _number(values[name])
            if pct is None or pct > 100:
                errors[name] = "A number from 0 to 100, or nothing."
            else:
                mixes[key][option["code"]] = pct
        band = _number(values[f"{kind}_tolerance"])
        if band is None or band > 100:
            errors[f"{kind}_tolerance"] = "A number from 0 to 100."
        if sum(mixes[key].values()) > 100:
            errors[key] = f"{total_words(list(mixes[key].values()))}. Lower one of them."

    first_wrong = next((i for i, names in enumerate(_STEP_FIELDS, 1)
                        if set(names) & set(errors) or (i == 3 and {"regions", "styles"} & set(errors))), 5)
    setup.step = max(1, min(step, first_wrong, len(STEPS)))
    if errors:
        return setup
    provider, _, model_id = values["model"].partition("/")
    try:
        setup.request = jobs.GenerateRequest(
            profile=values["profile"], provider=provider or None, model_id=model_id or None,
            n_runs=int(values["runs"]), include_macro=values["macro"] == "yes", capital_sek=amount,
            deploy_full=values["deploy"] == "full", refresh_prices=values["refresh"] == "yes",
            monitoring_plan=values["plan"] == "yes", region_targets=mixes["regions"],
            region_tolerance_pct=_number(values["region_tolerance"]), style_targets=mixes["styles"],
            style_tolerance_pct=_number(values["style_tolerance"]), style_brief=values["brief"])
    except ValidationError:
        setup.problem = "Something in the form could not be read. Go back through the steps."
    return setup


def new_url(params: Mapping[str, Any], step: int = 4) -> str:
    """The form filled in with a job's settings, opened on the last step."""
    values = {
        "profile": params.get("profile"), "model": "/".join(
            p for p in (params.get("provider"), params.get("model_id")) if p),
        "amount": f"{params['capital_sek']:.0f}" if params.get("capital_sek") else "",
        "runs": params.get("n_runs"), "brief": params.get("style_brief"),
        "deploy": "full" if params.get("deploy_full") else "staged",
        "refresh": "yes" if params.get("refresh_prices") else "no",
        "macro": "yes" if params.get("include_macro") else "no",
        "plan": "yes" if params.get("monitoring_plan") else "no",
    }
    for _key, kind, _dial in _MIXES:
        values |= {f"{kind}_{code}": f"{pct:g}" for code, pct in (params.get(f"{kind}_targets") or {}).items()}
        band = params.get(f"{kind}_tolerance_pct")
        values[f"{kind}_tolerance"] = f"{band:g}" if band is not None else ""
    return f"{PREFIX}/new?" + urlencode({"step": step} | {k: v for k, v in values.items() if v not in (None, "")})


def again_url(run: Run) -> str:
    """The form filled in the way a stored run was made."""
    raw = run.raw
    region_mix, style_mix, data = raw.get("regions") or {}, raw.get("styles") or {}, raw.get("data") or {}
    return new_url({
        "profile": raw["profile"].get("config"), "provider": raw["model"].get("provider"),
        "model_id": raw["model"].get("model_id"), "n_runs": min(run.n_runs, engine.MAX_RUNS),
        "capital_sek": run.amount, "deploy_full": (raw.get("deployment") or {}).get("full_deploy"),
        "refresh_prices": True, "include_macro": data.get("macro_included"),
        "monitoring_plan": raw.get("monitoring_plan"),
        "region_targets": region_mix.get("targets"), "region_tolerance_pct": region_mix.get("tolerance_pct"),
        "style_targets": style_mix.get("targets"), "style_tolerance_pct": style_mix.get("tolerance_pct"),
        "style_brief": style_mix.get("brief"),
    })


def profiles() -> list[dict]:
    """The cards of step 1."""
    return [{"config": p["config"], "name": fund_name(p["name"]), "capital": p["capital_sek"],
             "model": model_name(p["default_model"])} for p in engine.list_profiles()]


def models() -> list[tuple[str, str]]:
    return [(f"{m['provider']}/{m['model_id']}", m["label"]) for m in engine.MODEL_OPTIONS]


def usual_seconds(runs: list[Run], model_id: str, n_runs: int) -> float | None:
    """The middle time of past generations like this one, or of all of them."""
    timed = [r for r in runs if r.raw.get("elapsed_s")]
    alike = [r for r in timed if r.raw["model"].get("model_id") == model_id and r.n_runs == n_runs]
    times = [float(r.raw["elapsed_s"]) for r in alike or timed]
    return statistics.median(times) if times else None


# ── The job ───────────────────────────────────────────────────────────────────

@dataclass
class Job:
    id: str
    state: str  # running | done | error | stopped
    title: str
    steps: list[dict]
    at: int
    percent: int
    started: datetime
    left: str
    again: str
    run_id: str | None = None
    error: str = ""

    @property
    def words(self) -> str:
        return f"step {self.at} of {len(self.steps)}"


def job(runs: list[Run] | None = None, now: float | None = None) -> Job | None:
    """The generation in the slot, or the last one there was."""
    raw = jobs.last_job()
    try:
        return _job(raw, past_runs() if runs is None else runs, now or time.time()) if raw else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None  # a job file from another version: nothing to show


def _job(raw: dict, runs: list[Run], now: float) -> Job:
    params = raw["params"]
    skipped = {"refresh": not params["refresh_prices"], "macro": not params["include_macro"]}
    stages = [k for k in engine.STAGES if not skipped.get(k)]
    at = stages.index(raw["stage"]) if raw.get("stage") in stages else 0
    done, total, asked = raw.get("done") or 0, raw.get("total") or 0, params["n_runs"]
    steps = []
    for i, key in enumerate(stages):
        words = engine.STAGES[key]
        if key == "model" and asked > 1:
            words += f", {asked} times"
            if i == at and done:
                words += f" · {done} back"
        steps.append({"words": words, "state": "done" if i < at else "now" if i == at else "next"})
    part = done / total if total and stages[at] == "model" else 0
    profile = next((p for p in engine.list_profiles() if p["config"] == params["profile"]), {})
    usual = usual_seconds(runs, params.get("model_id") or profile.get("default_model", ""), asked)
    return Job(
        id=raw["id"], state=raw["status"], steps=steps, at=at + 1,
        title=f"{fund_name(profile.get('name', ''))} "
              f"{short_amount(params.get('capital_sek') or profile.get('capital_sek'))}".strip(),
        percent=round(100 * (at + part) / len(stages)),
        started=datetime.fromtimestamp(raw["started"], timezone.utc),
        left=_left(usual, now - raw["started"]), again=new_url(params),
        run_id=raw.get("run_id"), error=str(raw.get("error") or "")[:400])


def _left(usual: float | None, elapsed: float) -> str:
    if usual is None:
        return "usually a few minutes"
    if elapsed > usual:
        return "taking longer than usual"
    minutes = round((usual - elapsed) / 60)
    return f"about {minutes} minute{'' if minutes == 1 else 's'} left" if minutes else "less than a minute left"


# ── On Today ──────────────────────────────────────────────────────────────────

def today_items(states: Mapping[str, dict], now: datetime) -> list[t.Item]:
    """A run that is ready to look at, and a generation that failed. Until it is
    marked seen, promoted, or a week old."""
    cutoff, items = now - timedelta(days=READY_DAYS), []
    recent = [p for p in Path(engine.WHATIF_DIR).glob("whatif-*.json")
              if p.name[len("whatif-"):][:10] >= f"{cutoff:%Y-%m-%d}"]
    sleeves = _sleeves() if recent else {}
    for path in recent:
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        run = Run(raw) if _whole(raw) else None
        if not run or not run.created or run.created < cutoff or run.id in sleeves or f"lab-{run.id}" in states:
            continue
        headline, line = verdict(run)
        items.append(t.Item(id=f"lab-{run.id}", group="ready", source="lab", title=f"{run.title} ready",
                            sub=headline, name=run.title, since=run.created,
                            data={"url": f"{PREFIX}/run/{run.id}", "line": line, "label": "Open the run"}))
    last = job([])
    if last and last.state == "error" and last.started >= cutoff and f"lab-{last.id}" not in states:
        items.append(t.Item(id=f"lab-{last.id}", group="ready", source="lab", title=f"{last.title} failed",
                            sub="The Lab run stopped before it was done", name=last.title, since=last.started,
                            data={"url": f"{PREFIX}/job", "line": last.error, "label": "See it and try again",
                                  "failed": True}))
    return items
