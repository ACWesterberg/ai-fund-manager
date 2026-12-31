"""The redesigned interface (design system v2.1), served under /ui beside the old pages.

Built in slices. Today is real: what waits on the owner, read in `web/today.py`,
opened in `web/today_sheet.py` and acted on in `web/today_actions.py`. So is
Portfolio (`web/portfolio.py`), with a page per holding (`web/holding.py`) and its
plan editor (`web/plan_editor.py`), Evidence (`web/evidence.py`) with its
experiments, the rules-only baseline and the learnings, and the Lab (`web/lab.py`),
which starts its generations through the old page's job slot (`web/whatif.py`). More
is a placeholder that says what will fill it; `/ui/kit` shows every component on the
real tokens. See `redesign/` for the design it is built from.
"""
from __future__ import annotations

import hashlib
import secrets
import zlib
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader

from fundmgr.web import auth, evidence, holding, lab, plan_editor, portfolio, today_actions, today_sheet
from fundmgr.web import today as today_view
from fundmgr.web import whatif as lab_jobs

WEB_DIR = Path(__file__).parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"
PREFIX = "/ui"

# (key, label, path below the prefix, icon). The order is the nav's order.
NAV: tuple[tuple[str, str, str, str], ...] = (
    ("today", "Today", "/", "inbox"),
    ("portfolio", "Portfolio", "/portfolio", "pie"),
    ("evidence", "Evidence", "/evidence", "trend"),
    ("lab", "Lab", "/lab", "flask"),
    ("more", "More", "/more", "dots"),
)

# What each main page will hold, said on its placeholder until its slice is built.
PLACEHOLDERS: dict[str, dict[str, str]] = {
    "more": {
        "what": "Trades, universe, prompt, archive and account settings.",
        "old_path": "/", "old_label": "the current dashboard",
    },
}


def fmt_money(value: float | int | None, decimals: int = 0) -> str:
    """373744 → '373,744'; 412.4 with decimals=2 → '412.40'. The unit is set beside it."""
    if value is None:
        return "–"
    return f"{value:,.{decimals}f}"


def fmt_change(value: float | int | None, unit: bool = True, decimals: int = 1) -> str:
    """Direction as an arrow, never a colour: 1.1 → '↑ 1.1 %', -0.4 → '↓ 0.4 %'.
    With unit=False the percent sign is left to a heading above the row ('↑ 2.0')."""
    if value is None:
        return "–"
    shown = f"{abs(value):,.{decimals}f}"
    if float(shown.replace(",", "")) == 0:
        arrow = "→"
    else:
        arrow = "↑" if value > 0 else "↓"
    return f"{arrow} {shown}" + (" %" if unit else "")


def monogram(ticker: str, name: str | None = None) -> dict[str, str]:
    """Two letters and one of the four monogram fills, stable for a ticker across
    processes (so not Python's salted hash)."""
    source = "".join(ch for ch in (name or ticker) if ch.isalnum())
    letters = (source[:2] or "?").upper()
    index = zlib.crc32(ticker.upper().encode()) % 4 + 1
    return {"letters": letters, "tone": f"m{index}"}


def _asset_version() -> str:
    digest = hashlib.sha256()
    for path in sorted((STATIC_DIR / "ui").glob("*.*")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


_ASSET_VERSION = _asset_version()


def asset(path: str) -> str:
    """URL of a file under static/, with a version so a deploy is not served stale."""
    return f"/static/{path}?v={_ASSET_VERSION}"


env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
env.filters["money"] = fmt_money
env.filters["change"] = fmt_change
env.filters["day"] = lambda d: f"{d:%a} {today_view.ui_charts.day_label(d)}"
env.filters["date"] = today_view.ui_charts.day_label
env.filters["first_upper"] = lambda text: text[:1].upper() + text[1:]


def today_url(view: today_view.Today, item: str = "", done: str = "") -> str:
    """Today with the same account and period, and an item open when one is named."""
    query = {"account": view.account, "period": view.period if view.period != "1M" else "",
             "item": item, "done": done}
    shown = urlencode({k: v for k, v in query.items() if v})
    return f"{PREFIX}/" + (f"?{shown}" if shown else "")


def action_url(item_id: str, action: str) -> str:
    return f"{PREFIX}/items/{quote(item_id, safe='')}/{action}"


def holdings_url(book: str = "", show: str = "", sector: str = "") -> str:
    shown = urlencode({k: v for k, v in (("book", book), ("show", show), ("sector", sector)) if v})
    return f"{PREFIX}/holdings" + (f"?{shown}" if shown else "")


env.globals.update(asset=asset, holding_url=today_sheet.holding_url, holdings_url=holdings_url, monogram=monogram, ui_prefix=PREFIX, ui_nav=NAV,
                   today_url=today_url, action_url=action_url)


def render(template: str, **context: object) -> HTMLResponse:
    return HTMLResponse(env.get_template(template).render(**context))


# What the last action said, kept until the page after it has shown it once. In
# memory because it is one process and a lost sentence costs nothing.
_DONE: OrderedDict[str, dict] = OrderedDict()
_DONE_MAX = 50


def _remember(result: today_actions.Result, item_id: str) -> str:
    return _say(result.text, item_id if result.undo else "")


def _say(text: str, undo: str = "") -> str:
    token = secrets.token_urlsafe(8)
    _DONE[token] = {"text": text, "undo": undo}
    while len(_DONE) > _DONE_MAX:
        _DONE.popitem(last=False)
    return token


router = APIRouter(prefix=PREFIX)


@router.get("/kit", response_class=HTMLResponse)
def kit() -> HTMLResponse:
    return render("ui/kit.html", active="more", title="Components")


@router.get("/kit/level-2", response_class=HTMLResponse)
def kit_level_two() -> HTMLResponse:
    return render("ui/kit_level2.html", title="Mycronic", back=f"{PREFIX}/kit")


@router.get("/", response_class=HTMLResponse)
def today(period: str = "1M", account: str = "", item: str = "", done: str = "") -> HTMLResponse:
    view = today_view.build(account=account, period=period)
    opened = today_sheet.sheet_for(view, item) if item else None
    first = next((i.id for i in view.waiting + view.items), "")
    now = view.now.astimezone(today_view.LOCAL)
    return render(
        "ui/today.html", active="today", title="Today", view=view, nav_count=view.nav_count,
        clock=f"{now:%a} {now.day} {now:%b} · {now:%H:%M}", periods=list(today_view.PERIODS),
        tiles=today_view.tiles(view), groups=today_view.groups(view), money=today_view.money(view),
        opened=opened, panel=opened or (today_sheet.sheet_for(view, first) if first else None),
        all_clear=not (view.waiting or view.failures),
        next_run=today_view.when_text(view.next_run, view.now) if view.next_run else "",
        done=_DONE.pop(done, None))


@router.get("/earlier", response_class=HTMLResponse)
def earlier(done: str = "") -> HTMLResponse:
    view = today_view.build()
    return render("ui/earlier.html", title="Earlier", back=f"{PREFIX}/", view=view,
                  when=lambda at: today_view.when_text(at, view.now), done=_DONE.pop(done, None))


@router.post("/items/{item_id}/{action}")
def item_action(item_id: str, action: str, reason: str = Form(""), period: str = Form("1M"),
                account: str = Form(""), back: str = Form("")) -> RedirectResponse:
    if action != "undo" and action not in today_actions.ACTIONS:
        raise HTTPException(status_code=404)
    result = today_actions.act(item_id, action, reason)
    done = _remember(result, item_id)
    if back == "earlier":
        return RedirectResponse(f"{PREFIX}/earlier?done={done}", status_code=303)
    if back.startswith("holding:") and back.count(":") == 2:
        _, book, ticker = back.split(":")
        return RedirectResponse(today_sheet.holding_url(book, ticker, f"?done={done}"), status_code=303)
    query = {"account": account, "period": period, "done": done}
    if action == "ticket":
        query["item"] = item_id  # the ticket, or why there is none, is in the sheet
    return RedirectResponse(f"{PREFIX}/?{urlencode(query)}", status_code=303)


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


@router.get("/portfolio", response_class=HTMLResponse)
def portfolio_page(account: str = "", done: str = "") -> HTMLResponse:
    view = today_view.build(account=account)
    cards = portfolio.cards(view)
    days = [h.price_day for c in cards for h in c.holdings if h.price_day]
    paper_count = portfolio.paper_books()
    return render(
        "ui/portfolio.html", active="portfolio", title="Portfolio", view=view,
        nav_count=view.nav_count, cards=cards, mix=portfolio.mix(cards),
        total=portfolio.total(view), problems=portfolio.shared_problems(view),
        old_day=portfolio.old_prices([h for c in cards for h in c.holdings]), empty=not any(b.shares or b.nav for b in view.books),
        meta=f"prices {max(days):%a} {today_view.ui_charts.day_label(max(days))}" if days else "",
        paper=f"{_plural(paper_count, 'paper book')} · not in the total" if paper_count else "",
        done=_DONE.pop(done, None))


@router.get("/holdings", response_class=HTMLResponse)
def holdings_page(book: str = "", show: str = "", sector: str = "", done: str = "") -> HTMLResponse:
    view = today_view.build()
    book = book if book in {b.key for b in view.books} else ""
    rows = portfolio.holdings(view, [b for b in view.books if book in ("", b.key)])
    return render(
        "ui/holdings.html", active="portfolio", title="Holdings", back=f"{PREFIX}/portfolio",
        view=view, nav_count=view.nav_count, book=book, show=show, sector=sector, every=len(rows),
        rows=portfolio.filtered(rows, show, sector), old_day=portfolio.old_prices(rows), sectors=portfolio.sectors(rows),
        filters=portfolio.FILTERS, done=_DONE.pop(done, None))


def _held(view: today_view.Today, book: str, ticker: str) -> portfolio.Holding | None:
    found = holding.find(view, book, ticker)
    return portfolio.holding(view, *found) if found else None


def _not_held(done: str = "") -> RedirectResponse:
    """A name that was sold, often by the button just pressed: the list, and what it said."""
    said = done if done in _DONE else _say("That holding is no longer in the portfolio.")
    return RedirectResponse(f"{PREFIX}/portfolio?done={said}", status_code=303)


@router.get("/holding/{book}/{ticker}", response_class=HTMLResponse)
def holding_page(book: str, ticker: str, since: str = "All", done: str = "") -> Response:
    view = today_view.build()
    h = _held(view, book, ticker)
    if h is None:
        return _not_held(done)
    since = since if since in holding.SINCE else "All"
    is_fund = h.book.key == today_view.FUND
    open_items = holding.open_items(view, h)
    said = {(i["sheet"].get("run") or {}).get("quote") for i in open_items[:1]}
    return render(
        "ui/holding.html", active="portfolio", title=h.name, back=f"{PREFIX}/portfolio",
        nav_count=view.nav_count, h=h, view=view, is_fund=is_fund,
        here={"period": "1M", "account": "", "back": f"holding:{h.book.key}:{h.ticker}"},
        elsewhere=holding.elsewhere(view, h.book, h.ticker), since=since, ranges=holding.SINCE,
        chart=holding.chart(h, since), open_items=open_items,
        plan=holding.plan(h, said - {None}), timeline=holding.timeline(h),
        writing=not is_fund and holding.plan_running(h.book), done=_DONE.pop(done, None))


def _account_holding(book: str, ticker: str) -> tuple[today_view.Today, portfolio.Holding | None]:
    if book == today_view.FUND:
        raise HTTPException(status_code=404)
    view = today_view.build()
    return view, _held(view, book, ticker)


def _editor(view: today_view.Today, h: portfolio.Holding, edit: plan_editor.Edit,
            level: str = "", confirm: bool = False, refused: str = "") -> HTMLResponse:
    cards = plan_editor.level_cards(h, edit) if edit.part == "levels" else []
    return render(
        "ui/plan_editor.html", active="portfolio", title=f"Edit plan · {h.name}",
        nav_count=view.nav_count, back=today_sheet.holding_url(h.book.key, h.ticker), h=h, edit=edit,
        parts=plan_editor.PARTS, labels=plan_editor.LABELS, gates=plan_editor.GATES,
        cards=cards, chart=plan_editor.chart(h, cards) if cards else None,
        base=plan_editor.drop_base(h), level=plan_editor.active_level(edit, level),
        confirm=confirm, refused=refused, writing=holding.plan_running(h.book))


@router.get("/holding/{book}/{ticker}/plan", response_class=HTMLResponse)
def plan_page(book: str, ticker: str, part: str = "levels", level: str = "") -> Response:
    view, h = _account_holding(book, ticker)
    if h is None:
        return _not_held()
    return _editor(view, h, plan_editor.read(h, part if part in plan_editor.PARTS else "levels"), level)


@router.post("/holding/{book}/{ticker}/plan")
async def save_plan(request: Request, book: str, ticker: str) -> Response:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    return await run_in_threadpool(_save_plan, request, book, ticker, form)


def _save_plan(request: Request, book: str, ticker: str, form: dict[str, str]) -> Response:
    view, h = _account_holding(book, ticker)
    if h is None:
        return _not_held()
    part, level = form.get("part", ""), form.get("level", "")
    if part not in plan_editor.PARTS:
        raise HTTPException(status_code=404)
    edit = plan_editor.read(h, part, form)
    if edit.errors or edit.conflict or "cancel" in form:
        return _editor(view, h, edit, level)
    page = today_sheet.holding_url(h.book.key, h.ticker)
    if not edit.changes:
        return RedirectResponse(f"{page}?done={_say('Nothing was changed.')}", status_code=303)
    asked = not auth.recently_confirmed(request)
    if asked:
        refused = auth.check_password(request, form["password"]) if "password" in form else ""
        if refused or "password" not in form:
            return _editor(view, h, edit, level, confirm=True, refused=refused)
    try:
        plan_editor.save(h, edit)
    except plan_editor.SaveFailed as exc:
        edit.problem = str(exc)[:200] or "The database could not be written."
        return _editor(view, h, edit, level)
    response = RedirectResponse(f"{page}?done={_say('Saved · ' + ', '.join(edit.summary))}",
                                status_code=303)
    if asked:
        auth.remember_confirmation(request, response)
    return response


@router.post("/holding/{book}/{ticker}/write-plan")
def write_plan(book: str, ticker: str, overwrite: str = Form("")) -> RedirectResponse:
    """Let the AI write the plan, or with `overwrite` replace what is there."""
    from fundmgr.web import paper as paper_web
    _view, h = _account_holding(book, ticker)
    if h is None:
        return _not_held()
    started = paper_web._start_plan_job(h.book.slug, [h.ticker], overwrite=overwrite == "yes")
    said = _say("The AI is writing the plan. It takes a minute or two." if started
                else f"The AI is already writing plans for {h.book.label}. Try again when it is done.")
    return RedirectResponse(today_sheet.holding_url(h.book.key, h.ticker, f"?done={said}"),
                            status_code=303)


@router.get("/evidence", response_class=HTMLResponse)
def evidence_page() -> HTMLResponse:
    view = today_view.build()
    cfg, store = today_view.deps()
    book = evidence.baseline_book()
    compared = evidence.comparison(view, book)
    runs = store.list_runs(1)
    return render(
        "ui/evidence.html", active="evidence", title="Evidence", nav_count=view.nav_count,
        meta=f"since {today_view.ui_charts.day_label(compared.start)}" if compared else "",
        compared=compared, has_book=book is not None, pairs=evidence.pairs(cfg, store),
        next_rebalance=evidence.next_rebalance(book[1], evidence.today()) if book else "",
        latest=evidence.local_day(runs[0][1]) if runs else None,
        lessons=len(store.get_active_learnings()))


@router.get("/evidence/pair/{name}", response_class=HTMLResponse)
def experiment_page(name: str) -> HTMLResponse:
    view = today_view.build()
    pair = next((p for p in evidence.pairs(*today_view.deps()) if p.name == name), None)
    if pair is None:
        raise HTTPException(status_code=404)
    return render("ui/experiment.html", active="evidence", title="Experiment", back=f"{PREFIX}/evidence",
                  nav_count=view.nav_count, pair=pair, needed=evidence.MIN_PERIODS,
                  chart=evidence.pair_chart(pair), pp=evidence.pp)


@router.get("/evidence/baseline", response_class=HTMLResponse)
def baseline_page() -> HTMLResponse:
    view, book = today_view.build(), evidence.baseline_book()
    return render("ui/baseline.html", active="evidence", title="Rules-only baseline",
                  back=f"{PREFIX}/evidence", nav_count=view.nav_count,
                  compared=evidence.comparison(view, book),
                  base=evidence.baseline(book, evidence.today()) if book else None)


@router.get("/evidence/learnings", response_class=HTMLResponse)
def learnings_page(show: str = "", category: str = "") -> HTMLResponse:
    view = today_view.build()
    learned = evidence.learnings(today_view.deps()[1])
    retired = show == "retired"
    rows = learned.retired if retired else learned.lessons
    kinds = learned.categories(rows)
    category = category if category in dict(kinds) else ""
    return render("ui/learnings.html", active="evidence", title="Retired lessons" if retired else "Learnings",
                  back=f"{PREFIX}/evidence" + ("/learnings" if retired else ""), nav_count=view.nav_count,
                  learned=learned, retired=retired, kinds=kinds, category=category,
                  this_year=evidence.today().year,
                  rows=[r for r in rows if category in ("", r["category"])])


def _lab_when(run: lab.Run) -> str:
    if not run.created:
        return ""
    at = run.created.astimezone(today_view.LOCAL)
    year = "" if at.year == evidence.today().year else f" {at.year}"
    return f"{today_view.ui_charts.day_label(at.date())}{year} {at:%H:%M}"


def _lab_page(template: str, title: str, back: str = lab.PREFIX, **context: object) -> HTMLResponse:
    return render(f"ui/{template}.html", active="lab", title=title, back=back,
                  nav_count=today_view.build().nav_count, when=_lab_when, sleeve_url=lab.sleeve_url, **context)


@router.get("/lab", response_class=HTMLResponse)
def lab_page(done: str = "") -> HTMLResponse:
    runs = lab.past_runs()
    job, now = lab.job(runs), datetime.now(timezone.utc)
    running = job if job and job.state == "running" else None
    failed = job if job and job.state == "error" and now - job.started < timedelta(days=lab.READY_DAYS) else None
    promoted = sum(r.sleeve is not None for r in runs)
    tiles = [
        {"icon": "spark", "label": "Running", "value": running.title if running else "None",
         "sub": f"{running.words} · {int((now - running.started).total_seconds() // 60)} min" if running
         else "one at a time", "href": f"{lab.PREFIX}/{'job' if running else 'new'}"},
        {"icon": "flask", "label": "Past runs", "value": len(runs),
         "sub": f"{promoted} promoted" if promoted else "none promoted", "href": f"{lab.PREFIX}/runs"}]
    return _lab_page("lab", "Lab", tiles=tiles, running=running, failed=failed, runs=runs[:5],
                     every=len(runs), done=_DONE.pop(done, None))


@router.get("/lab/runs", response_class=HTMLResponse)
def lab_runs_page() -> HTMLResponse:
    return _lab_page("lab_runs", "Past runs", runs=lab.past_runs())


def _lab_form(setup: lab.Setup | None, status: int = 200) -> HTMLResponse:
    context: dict[str, object] = {}
    if setup and setup.step == 1:
        context["profiles"] = lab.profiles()
    if setup and setup.step == len(lab.STEPS) and setup.request:
        usual = lab.usual_seconds(lab.past_runs(), setup.model_id, setup.request.n_runs)
        context["usual"] = lab.took(usual) if usual else ""
    page = _lab_page("lab_new", "New generation", setup=setup, steps=lab.STEPS, next_labels=lab.NEXT_LABELS,
                     models=lab.models(), max_runs=lab.engine.MAX_RUNS, max_brief=lab.engine.MAX_STYLE_BRIEF,
                     **context)
    page.status_code = status
    return page


@router.get("/lab/new", response_class=HTMLResponse)
def lab_new_page(request: Request) -> HTMLResponse:
    sent = dict(request.query_params)
    step = sent.get("step", "")
    return _lab_form(lab.read_form(sent, int(step) if step in ("1", "2", "3", "4") else 1))


@router.post("/lab/new")
async def lab_start(request: Request) -> Response:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    return await run_in_threadpool(_lab_start, form)


def _lab_start(form: dict[str, str]) -> Response:
    setup = lab.read_form(form, len(lab.STEPS))
    if setup is None or setup.request is None:
        return _lab_form(setup, 400)
    try:
        lab_jobs.start_job(setup.request)
    except HTTPException as exc:
        setup.problem = ("Another generation is running. Wait for it, or stop it first."
                         if exc.status_code == 409 else str(exc.detail))
        return _lab_form(setup, exc.status_code)
    return RedirectResponse(f"{lab.PREFIX}/job", status_code=303)


@router.get("/lab/job", response_class=HTMLResponse)
def lab_job_page() -> Response:
    job = lab.job()
    if job and job.state == "done" and job.run_id and lab.find_run(job.run_id):
        return RedirectResponse(f"{lab.PREFIX}/run/{job.run_id}", status_code=303)
    if job is None or job.state not in ("running", "error"):
        return RedirectResponse(lab.PREFIX, status_code=303)
    return _lab_page("lab_job", job.title, job=job,
                     started=f"{job.started.astimezone(today_view.LOCAL):%H:%M}")


@router.post("/lab/job")
def lab_stop(job_id: str = Form("")) -> RedirectResponse:
    said = _say("Stopped. Nothing was stored." if lab_jobs.stop_job(job_id)
                else "It was already done, so there was nothing to stop.")
    return RedirectResponse(f"{lab.PREFIX}?done={said}", status_code=303)


def _lab_run(run_id: str) -> lab.Run:
    run = lab.find_run(run_id)
    if run is None:
        raise HTTPException(status_code=404)
    return run


def _lab_run_page(request: Request, run: lab.Run, promotion: lab.Promotion | None = None,
                  refused: str = "", every: bool = False, done: str = "") -> HTMLResponse:
    headline, line = lab.verdict(run)
    return _lab_page(
        "lab_run", run.title, run=run, headline=headline, line=line, every=every, promotion=promotion,
        mixes=[m for m in (("Regions", lab.mix_rows(run, "regions")), ("Style", lab.mix_rows(run, "styles"))) if m[1]],
        facts=lab.facts(run), cautions=lab.cautions(run), words=lab.holding_words, quote=lab.quote,
        again=lab.again_url(run), refused=refused, max_name=lab.MAX_NAME,
        ask_password=promotion is not None and not auth.recently_confirmed(request),
        done=_DONE.pop(done, None))


@router.get("/lab/run/{run_id}", response_class=HTMLResponse)
def lab_run_page(request: Request, run_id: str, promote: str = "", done: str = "",
                 show: str = "") -> HTMLResponse:
    run = _lab_run(run_id)
    opened = lab.Promotion(name=run.title) if promote and run.buys and not run.sleeve else None
    return _lab_run_page(request, run, opened, every=show == "all", done=done)


@router.post("/lab/run/{run_id}/promote")
async def lab_promote(request: Request, run_id: str) -> Response:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    return await run_in_threadpool(_lab_promote, request, run_id, form)


def _lab_promote(request: Request, run_id: str, form: dict[str, str]) -> Response:
    run = _lab_run(run_id)
    page = f"{lab.PREFIX}/run/{run.id}"
    if run.sleeve:
        return RedirectResponse(f"{page}?done={_say('This run is already a sleeve.')}", status_code=303)
    promotion = lab.read_promotion(run, form)
    asked = not auth.recently_confirmed(request)
    refused = ""
    if not promotion.errors and asked:
        refused = auth.check_password(request, form.get("password", ""))
    if promotion.errors or refused:
        return _lab_run_page(request, run, promotion, refused)
    try:
        said = lab.promote(run.id, promotion)
    except Exception as exc:  # a price feed or the disk: the sheet says what, the run is untouched
        promotion.problem = str(exc)[:300] or "The book could not be written."
        return _lab_run_page(request, run, promotion)
    response = RedirectResponse(f"{page}?done={_say(said)}", status_code=303)
    if asked:
        auth.remember_confirmation(request, response)
    return response


@router.get("/{page}", response_class=HTMLResponse)
def main_page(page: str) -> HTMLResponse:
    if page not in PLACEHOLDERS:
        raise HTTPException(status_code=404)
    return _placeholder(page)


def _placeholder(key: str) -> HTMLResponse:
    label = next(label for nav_key, label, _path, _icon in NAV if nav_key == key)
    return render("ui/placeholder.html", active=key, title=label, page=PLACEHOLDERS[key])
