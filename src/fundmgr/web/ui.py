"""The redesigned interface (design system v2.1), served under /ui beside the old pages.

Built in slices. Today is real: what waits on the owner, read in `web/today.py`,
opened in `web/today_sheet.py` and acted on in `web/today_actions.py`. So is
Portfolio (`web/portfolio.py`), with a page per holding (`web/holding.py`) and its
plan editor (`web/plan_editor.py`), Evidence (`web/evidence.py`) with its
experiments, the rules-only baseline and the learnings, and the Lab (`web/lab.py`),
which starts its generations through the old page's job slot (`web/whatif.py`). More
(`web/more.py`) leads to the trades, the universe, the prompt, the archive, adding an
account (`web/add_account.py`) and settings. Each book has a page with its runs
(`web/book.py`), where a fill is recorded (`web/record_fill.py`) and a review started
(`web/review.py`). Ask (`web/ask.py`) answers questions about whatever is on the screen.
Members and editing the mandate are drawn but not connected, and say so. `/ui/kit` shows every component on the real tokens. See
`redesign/` for the design it is built from.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import zlib
from collections import OrderedDict
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader

from fundmgr.web import add_account, ask, auth, evidence, holding, lab, more, plan_editor, portfolio
from fundmgr.web import record_fill, review, today_actions, today_sheet
from fundmgr.web import book as book_view
from fundmgr.web import paper as paper_web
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


# The account chosen in the switcher, for the request being answered. It lives in the
# address and nowhere else, so two tabs can show two accounts.
_ACCOUNT: ContextVar[str] = ContextVar("ui_account", default="")
_KEY = re.compile(r"[\w.-]{1,80}")
_LINK = re.compile(r'(?<= )(href|action|data-home)="(/ui[^"]*)"')


async def _read_account(request: Request) -> None:
    # async, so the value is set where a page run in the thread pool copies it from.
    key = request.query_params.get("account", "")
    _ACCOUNT.set(key if _KEY.fullmatch(key) else "")


def keep(url: str, account: str | None = None) -> str:
    """The address with the chosen account on it. An address that names an account
    itself is left alone, also when it names none ('account=' is all of them)."""
    account = _ACCOUNT.get() if account is None else account
    if not account or not url.startswith(PREFIX) or re.search(r"[?&;]account=", url):
        return url
    path, mark, rest = url.partition("#")
    return f"{path}{'&' if '?' in path else '?'}account={quote(account)}{mark}{rest}"


def _go(url: str, account: str | None = None) -> RedirectResponse:
    return RedirectResponse(keep(url, account), status_code=303)


def today_url(view: today_view.Today, item: str = "", done: str = "") -> str:
    """Today with the same account and period, and an item open when one is named."""
    query = {"account": view.account, "period": view.period if view.period != "1M" else "",
             "item": item, "done": done}
    shown = urlencode({k: v for k, v in query.items() if v})
    if _ACCOUNT.get() and not view.account:
        # Built from every account, so the item may belong to another than the chosen one.
        shown = "account=" + (f"&{shown}" if shown else "")
    return f"{PREFIX}/" + (f"?{shown}" if shown else "")


def action_url(item_id: str, action: str) -> str:
    return f"{PREFIX}/items/{quote(item_id, safe='')}/{action}"


def holdings_url(book: str = "", show: str = "", sector: str = "") -> str:
    shown = urlencode({k: v for k, v in (("book", book), ("show", show), ("sector", sector)) if v})
    return f"{PREFIX}/holdings" + (f"?{shown}" if shown else "")


def ask_url(key: str = "") -> str:
    return ask.PREFIX + (f"?{urlencode({'about': key})}" if key else "")


env.globals.update(asset=asset, holding_url=today_sheet.holding_url, holdings_url=holdings_url, monogram=monogram, ui_prefix=PREFIX, ui_nav=NAV,
                   today_url=today_url, action_url=action_url, ask_url=ask_url)


def render(template: str, **context: object) -> HTMLResponse:
    """`about` is what the band's Ask button asks about: a main page is its own subject."""
    context.setdefault("about", f"page:{context['active']}" if "back" not in context and "active" in context else "")
    page = env.get_template(template).render(account=_ACCOUNT.get(), **context)
    if _ACCOUNT.get():
        # In one place, so no link can forget the account. Text is escaped before it gets
        # here, so what a model wrote cannot look like an attribute.
        page = _LINK.sub(lambda m: f'{m[1]}="{keep(m[2])}"', page)
    return HTMLResponse(page)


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


router = APIRouter(prefix=PREFIX, dependencies=[Depends(_read_account)])


@router.get("/kit", response_class=HTMLResponse)
def kit() -> HTMLResponse:
    return render("ui/kit.html", active="more", title="Components", about="")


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
    if item_id.startswith(record_fill.UNDO):
        if action != "undo":
            raise HTTPException(status_code=404)
        key = item_id.removeprefix(record_fill.UNDO).rpartition(":")[0]
        return _go(f"{book_view.url(key)}?done={_say(record_fill.undo(today_view.build(), item_id))}")
    result = today_actions.act(item_id, action, reason)
    done = _remember(result, item_id)
    if back == "earlier":
        return _go(f"{PREFIX}/earlier?done={done}")
    if back.startswith("holding:") and back.count(":") == 2:
        _, book, ticker = back.split(":")
        return _go(today_sheet.holding_url(book, ticker, f"?done={done}"), account)
    query = {"account": account, "period": period, "done": done}
    if action == "ticket":
        query["item"] = item_id  # the ticket, or why there is none, is in the sheet
    return _go(f"{PREFIX}/?{urlencode(query)}")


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
        about=f"book:{book}" if book else "page:portfolio",
        view=view, nav_count=view.nav_count, book=book, show=show, sector=sector, every=len(rows),
        rows=portfolio.filtered(rows, show, sector), old_day=portfolio.old_prices(rows), sectors=portfolio.sectors(rows),
        filters=portfolio.FILTERS, done=_DONE.pop(done, None))


def _held(view: today_view.Today, book: str, ticker: str) -> portfolio.Holding | None:
    found = holding.find(view, book, ticker)
    return portfolio.holding(view, *found) if found else None


def _not_held(done: str = "") -> RedirectResponse:
    """A name that was sold, often by the button just pressed: the list, and what it said."""
    said = done if done in _DONE else _say("That holding is no longer in the portfolio.")
    return _go(f"{PREFIX}/portfolio?done={said}")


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
        about=f"holding:{h.book.key}:{h.ticker}",
        nav_count=view.nav_count, h=h, view=view, is_fund=is_fund,
        here={"period": "1M", "account": _ACCOUNT.get(), "back": f"holding:{h.book.key}:{h.ticker}"},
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
        return _go(f"{page}?done={_say('Nothing was changed.')}")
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
    response = _go(f"{page}?done={_say('Saved · ' + ', '.join(edit.summary))}")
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
    return _go(today_sheet.holding_url(h.book.key, h.ticker, f"?done={said}"))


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
    return render("ui/experiment.html", about=f"pair:{pair.name}", active="evidence", title="Experiment", back=f"{PREFIX}/evidence",
                  nav_count=view.nav_count, pair=pair, needed=evidence.MIN_PERIODS,
                  chart=evidence.pair_chart(pair), pp=evidence.pp)


@router.get("/evidence/baseline", response_class=HTMLResponse)
def baseline_page() -> HTMLResponse:
    view, book = today_view.build(), evidence.baseline_book()
    return render("ui/baseline.html", about="baseline", active="evidence", title="Rules-only baseline",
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
    return render("ui/learnings.html", about="learnings", lesson_key=ask.lesson_key, active="evidence", title="Retired lessons" if retired else "Learnings",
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
    return _go(f"{lab.PREFIX}/job")


@router.get("/lab/job", response_class=HTMLResponse)
def lab_job_page() -> Response:
    job = lab.job()
    if job and job.state == "done" and job.run_id and lab.find_run(job.run_id):
        return _go(f"{lab.PREFIX}/run/{job.run_id}")
    if job is None or job.state not in ("running", "error"):
        return _go(lab.PREFIX)
    return _lab_page("lab_job", job.title, job=job,
                     started=f"{job.started.astimezone(today_view.LOCAL):%H:%M}")


@router.post("/lab/job")
def lab_stop(job_id: str = Form("")) -> RedirectResponse:
    said = _say("Stopped. Nothing was stored." if lab_jobs.stop_job(job_id)
                else "It was already done, so there was nothing to stop.")
    return _go(f"{lab.PREFIX}?done={said}")


def _lab_run(run_id: str) -> lab.Run:
    run = lab.find_run(run_id)
    if run is None:
        raise HTTPException(status_code=404)
    return run


def _lab_run_page(request: Request, run: lab.Run, promotion: lab.Promotion | None = None,
                  refused: str = "", every: bool = False, done: str = "") -> HTMLResponse:
    headline, line = lab.verdict(run)
    return _lab_page(
        "lab_run", run.title, about=f"run:{run.id}", run=run, headline=headline, line=line, every=every, promotion=promotion,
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
        return _go(f"{page}?done={_say('This run is already a sleeve.')}")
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
    response = _go(f"{page}?done={_say(said)}")
    if asked:
        auth.remember_confirmation(request, response)
    return response


def _strings(form: object) -> dict[str, str]:
    return {k: v for k, v in form.items() if isinstance(v, str)}


# ── A book, its runs and what is done to it ───────────────────────────────────

def _find_book(view: today_view.Today, key: str) -> book_view.Page:
    page = book_view.find(view, key)
    if page is None:
        raise HTTPException(status_code=404)
    return page


def _open_book(view: today_view.Today, key: str) -> today_view.Book:
    """A book with real money that is still in use: the only kind anything is done to."""
    found = next((b for b in view.books if b.key == key), None)
    if found is None:
        raise HTTPException(status_code=404)
    return found


def _book_page(template: str, title: str, view: today_view.Today, **context: object) -> HTMLResponse:
    context.setdefault("about", "")
    return render(f"ui/{template}.html", active="portfolio", title=title, nav_count=view.nav_count, book_url=book_view.url,
                  run_url=book_view.run_url, when=lambda at: today_view.when_text(at, view.now), **context)


@router.get("/book/{key}", response_class=HTMLResponse)
def book_page(key: str, tab: str = "", since: str = "All", done: str = "") -> Response:
    view = today_view.build()
    page = _find_book(view, key)
    if page.kind == "paper" and key == evidence.rules_slug():
        return _go(f"{PREFIX}/evidence/baseline")
    tabs = [(k, label) for k, label in book_view.TABS if k != "ideas" or page.kind == "account"]
    tab = tab if tab in dict(tabs) else ""
    since = since if since in today_view.PERIODS else "All"
    rows = book_view.holdings(view, page)
    runs = book_view.run_rows(page, book_view.RUNS_SHOWN if tab == "runs" else 1)
    return _book_page(
        "book", page.book.label, view, about=f"book:{key}" if page.book in view.books else "",
        back=f"{PREFIX}/archive" if page.archived else f"{PREFIX}/portfolio", page=page, book=page.book, tab=tab,
        tabs=tabs, since=since, periods=list(today_view.PERIODS), record=book_view.record(page, since), rows=rows,
        old_day=portfolio.old_prices(rows), cash=portfolio._cash(page.book), runs=runs,
        every=page.book.store.count_recommendations(), missing=book_view.missing_run(view) if page.kind == "fund" else None,
        days=more.trade_days(book_view.trades(page)[:more.TRADES_STEP], _today_date()) if tab == "trades" else [],
        trade_count=page.book.store.count_transactions(), ideas=book_view.ideas(page) if tab == "ideas" else [],
        job=review.job(key) if page.kind == "account" else None, done=_DONE.pop(done, None))


@router.get("/book/{key}/run/{run_id}", response_class=HTMLResponse)
def run_page(key: str, run_id: str) -> HTMLResponse:
    view = today_view.build()
    page = _find_book(view, key)
    run = book_view.read_run(view, page, run_id)
    if run is None:
        raise HTTPException(status_code=404)
    return _book_page("run", run.kind, view, about=f"book:{key}" if page.book in view.books else "",
                      back=book_view.url(key, "?tab=runs"), page=page, run=run)


@router.get("/run/missing", response_class=HTMLResponse)
def missing_run_page() -> Response:
    view = today_view.build()
    missing = book_view.missing_run(view)
    if missing is None:
        return _go(f"{book_view.url(today_view.FUND)}?done={_say('No run is missing. The latest one is here.')}")
    return _book_page("run_missing", "Weekly run", view, back=book_view.url(today_view.FUND), missing=missing,
                      next_run=today_view.when_text(view.next_run, view.now) if view.next_run else "")


def _fill_page(view: today_view.Today, found: today_view.Book, draft: record_fill.Draft) -> HTMLResponse:
    held = [(k, found.name(k)) for k, n in found.shares.items() if n]
    return _book_page("record_fill", "Record a fill", view, back=book_view.url(found.key), book=found, draft=draft,
                      held=sorted(held, key=lambda h: h[1].casefold()), today=_today_date().isoformat(),
                      synced=found.key == today_view.FUND or bool(more.montrose_name(found)))


@router.get("/book/{key}/fill", response_class=HTMLResponse)
def fill_page(key: str, ticker: str = "", side: str = "buy") -> HTMLResponse:
    view = today_view.build()
    draft = record_fill.Draft(ticker=ticker.strip().upper()[:20], side="sell" if side == "sell" else "buy",
                              day=_today_date().isoformat())
    return _fill_page(view, _open_book(view, key), draft)


@router.post("/book/{key}/fill")
async def fill_save(request: Request, key: str) -> Response:
    form = _strings(await request.form())
    return await run_in_threadpool(_fill_save, key, form)


def _fill_save(key: str, form: dict[str, str]) -> Response:
    view = today_view.build()
    found = _open_book(view, key)
    draft = record_fill.read(form, _today_date())
    booked = None if draft.errors else record_fill.save(found, draft, sure=form.get("sure") == "yes")
    if booked is None:
        return _fill_page(view, found, draft)
    return _go(f"{book_view.url(key)}?done={_say(*booked)}")


def _review_page(view: today_view.Today, found: today_view.Book, setup: review.Setup) -> HTMLResponse:
    return _book_page("review", f"Run a review · {found.label}", view, back=book_view.url(found.key), book=found, setup=setup,
                      models=lab.models(), limits=review.LIMITS, max_runs=review.sleeve_review.MAX_RUNS,
                      max_brief=review.MAX_BRIEF, holdings=sum(1 for n in found.shares.values() if n))


@router.get("/book/{key}/review", response_class=HTMLResponse)
def review_page(key: str, ideas: str = "") -> Response:
    if key == today_view.FUND:
        raise HTTPException(status_code=404)
    view = today_view.build()
    found = _open_book(view, key)
    setup = review.setup(found)
    setup.values["ideas"] = ideas.strip()[:20]
    return _review_page(view, found, setup)


@router.post("/book/{key}/review")
async def review_start(request: Request, key: str) -> Response:
    form = _strings(await request.form())
    return await run_in_threadpool(_review_start, key, form)


def _review_start(key: str, form: dict[str, str]) -> Response:
    if key == today_view.FUND:
        raise HTTPException(status_code=404)
    view = today_view.build()
    found = _open_book(view, key)
    setup = review.setup(found, form)
    if setup.request is None:
        return _review_page(view, found, setup)
    try:
        paper_web.begin_review(found.slug, setup.request)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        setup.problem = "Another review is running. Start this one when it is done."
        return _review_page(view, found, setup)
    return _go(book_view.url(key, "/review/job"))


@router.get("/book/{key}/review/job", response_class=HTMLResponse)
def review_job_page(key: str) -> Response:
    view = today_view.build()
    found = _open_book(view, key)
    job = review.job(key)
    if job is None:
        return _go(book_view.url(key))
    if job.status == "done":
        if job.ideas:
            return _go(f"{book_view.url(key)}?tab=ideas&done={_say('The ideas are ready.')}")
        return _go(book_view.run_url(key, job.run_id) if job.run_id else book_view.url(key, "?tab=runs"))
    return _book_page("review_job", f"Review · {found.label}", view, back=book_view.url(key), book=found, job=job,
                      started=f"{job.started.astimezone(today_view.LOCAL):%H:%M}")


# ── More ──────────────────────────────────────────────────────────────────────

MORE = f"{PREFIX}/more"


def _today_date() -> date:
    return datetime.now(today_view.LOCAL).date()


def _more_page(template: str, title: str, **context: object) -> HTMLResponse:
    context.setdefault("back", MORE)
    context.setdefault("nav_count", today_view.build().nav_count)
    return render(f"ui/{template}.html", active="more", title=title, **context)


@router.get("/more", response_class=HTMLResponse)
def more_page() -> HTMLResponse:
    view = today_view.build()
    cfg, _store = today_view.deps()
    names = more.universe(cfg.universe_path)
    missing = sum(not n.sector for n in names)
    rows = [
        ("trades", "All trades", more.count(more.trade_count(view), "fill"), f"{PREFIX}/trades"),
        ("globe", "Universe", more.count(len(names), "name")
         + (f" · {missing:,} not classified" if missing else ""), f"{PREFIX}/universe"),
        ("document", "Prompt and guidance", more.guidance_line(cfg, _today_date()), f"{PREFIX}/prompt"),
        ("archive", "Archive", more.count(len(more.archive()), "old book"), f"{PREFIX}/archive"),
        ("chat", "Ask history", more.count(ask.question_count(), "question"), f"{ask.PREFIX}/history"),
        ("plus", "Add account", "from Montrose, a screenshot, a file or by hand", f"{PREFIX}/accounts/add"),
        ("people", "Members and invites", "not connected yet", f"{PREFIX}/people"),
        ("settings", "Settings", "theme follows the system", f"{PREFIX}/settings"),
    ]
    return render("ui/more.html", active="more", title="More", about="", nav_count=view.nav_count, rows=rows)


@router.get("/trades", response_class=HTMLResponse)
def trades_page(book: str = "", n: int = more.TRADES_STEP) -> HTMLResponse:
    view = today_view.build()
    keys = [b.key for b in view.books]
    # Opened from an account it starts on that account; its own pills decide after that.
    book = book if book in (more.ALL, more.PAPER, *keys) else _ACCOUNT.get()
    book = book if book in (more.PAPER, *keys) else more.ALL
    rows = more.trades(view, book)
    n = max(more.TRADES_STEP, n)
    pills = [(more.ALL, "All"), *((b.key, b.label) for b in view.books), (more.PAPER, "Paper")]
    return _more_page("trades", "All trades", about="page:trades", nav_count=view.nav_count, book=book, pills=pills,
                      days=more.trade_days(rows[:n], _today_date()), left=max(0, len(rows) - n),
                      next_n=n + more.TRADES_STEP)


@router.get("/universe", response_class=HTMLResponse)
def universe_page(q: str = "", show: str = "", n: int = more.UNIVERSE_STEP) -> HTMLResponse:
    view = today_view.build()
    cfg, _store = today_view.deps()
    names = more.universe(cfg.universe_path)
    q = q.strip()[:80]
    found = more.search(names, q, show == "unclassified")
    n = max(more.UNIVERSE_STEP, n)
    held = {ticker: today_sheet.holding_url(b.key, ticker) for b in reversed(view.books)
            for ticker, shares in b.shares.items() if shares}
    return _more_page("universe", "Universe", about="page:universe", nav_count=view.nav_count, q=q, show=show,
                      every=len(names), missing=sum(not x.sector for x in names), found=len(found), rows=found[:n],
                      held=held, top_n=cfg.screener.top_n,
                      more_url=f"{PREFIX}/universe?{urlencode({'q': q, 'show': show, 'n': n + more.UNIVERSE_STEP})}"
                      if len(found) > n else "")


@router.get("/prompt", response_class=HTMLResponse)
def prompt_page() -> HTMLResponse:
    cfg, _store = today_view.deps()
    return _more_page("prompt", "Prompt and guidance", about="page:prompt", mandate=more.mandate(cfg),
                      guidance=more.guidance(cfg, _today_date()))


@router.get("/prompt/edit", response_class=HTMLResponse)
def mandate_page() -> HTMLResponse:
    """The editor as designed. It cannot save: the mandate is a file in the repository."""
    cfg, _store = today_view.deps()
    try:
        text = Path(cfg.mandate_path).read_text(encoding="utf-8")
    except OSError:
        text = ""
    return _more_page("mandate_edit", "Edit the mandate", about="page:prompt", back=f"{PREFIX}/prompt", text=text,
                      filename=Path(cfg.mandate_path).name)


@router.get("/people", response_class=HTMLResponse)
def people_page() -> HTMLResponse:
    return _more_page("people", "Members and invites", about="")


@router.get("/people/first-day", response_class=HTMLResponse)
def first_day_page() -> HTMLResponse:
    return _more_page("first_day", "A member’s first day", about="", back=f"{PREFIX}/people")


@router.get("/archive", response_class=HTMLResponse)
def archive_page() -> HTMLResponse:
    return _more_page("archive", "Archive", rows=more.archive())


@router.get("/settings", response_class=HTMLResponse)
def settings_page() -> HTMLResponse:
    return _more_page("settings", "Settings", days=auth.SESSION_DAYS, minutes=auth.CONFIRM_MINUTES,
                      used=ask.used_today(), cap=ask.cap(), model=ask.model_id())


# ── Add account ───────────────────────────────────────────────────────────────

def _add_page(request: Request, draft: add_account.Draft, refused: str = "") -> HTMLResponse:
    return _more_page("add_account", "Add account", draft=draft, sources=add_account.SOURCES,
                      benchmarks=add_account.BENCHMARKS, fields=add_account.FIELDS, max_name=add_account.MAX_NAME,
                      ask_password=not auth.recently_confirmed(request), refused=refused)


@router.get("/accounts/add", response_class=HTMLResponse)
def add_account_page(request: Request, source: str = "") -> HTMLResponse:
    known = {key for key, _label, _text in add_account.SOURCES}
    draft = add_account.Draft(source=source if source in known else "montrose")
    return _add_page(request, add_account.by_hand(draft) if draft.source == "hand" else draft)


@router.post("/accounts/add/montrose", response_class=HTMLResponse)
def add_account_list(request: Request) -> HTMLResponse:
    return _add_page(request, add_account.montrose_list(add_account.Draft(source="montrose"), fresh=True))


@router.post("/accounts/add/read", response_class=HTMLResponse)
async def add_account_read(request: Request) -> HTMLResponse:
    """Read a screenshot or a file into rows to check. Nothing is stored."""
    form = await request.form()
    draft = add_account.Draft(source="photo" if form.get("source") == "photo" else "file")
    limit = paper_web._MAX_UPLOAD_BYTES if draft.source == "photo" else add_account.MAX_FILE_BYTES
    files = []
    for upload in form.getlist("files"):
        if isinstance(upload, str):
            continue
        raw = await upload.read(limit + 1)
        if len(raw) > limit:
            draft.fail("That file is too large.", f"At most {limit // (1024 * 1024)} MB each.")
            return await run_in_threadpool(_add_page, request, draft)
        if raw:
            files.append((upload.filename or "", raw))
    if not files:
        draft.fail("Nothing was chosen.", "Choose a screenshot first." if draft.source == "photo"
                   else "Choose a file first.")
    elif draft.source == "photo":
        draft = await run_in_threadpool(add_account.from_photos, draft, [raw for _name, raw in files])
    else:
        draft = await run_in_threadpool(add_account.from_file, draft, *files[0])
    return await run_in_threadpool(_add_page, request, draft)


@router.post("/accounts/add/create")
async def add_account_create(request: Request) -> Response:
    form = _strings(await request.form())
    return await run_in_threadpool(_add_account, request, form)


def _add_account(request: Request, form: dict[str, str]) -> Response:
    draft = add_account.read_form(form)
    asked = not auth.recently_confirmed(request)
    refused = ""
    if not draft.errors and asked:
        refused = auth.check_password(request, form.get("password", ""))
    if not draft.errors and not refused:
        try:
            slug, name, left_out = add_account.create(draft)
        except Exception as exc:  # Montrose, a price or the disk: the page says what, the rows stay
            draft.fail("The account was not added.", str(exc)[:300] or "Try again in a moment.")
        else:
            planning = paper_web._start_plan_job(slug)
            said = f"{name} added" + (f" · left out: {'; '.join(left_out)[:300]}" if left_out else "") \
                + (" · its plans are being written" if planning else "")
            response = _go(f"{PREFIX}/portfolio?account={quote(slug)}&done={_say(said)}")
            if asked:
                auth.remember_confirmation(request, response)
            return response
    if draft.source == "montrose":
        found = add_account.montrose_list(add_account.Draft())
        draft.listed = found.listed
    return _add_page(request, draft, refused)


# ── Ask ───────────────────────────────────────────────────────────────────────

def _ask_page(part: bool, thread: ask.Thread | None = None, about: str = "", selected: str = "",
              question: str = "", problem: str = "", back: str = "") -> HTMLResponse:
    """A page of its own, or with `part` only what the sheet on another page shows."""
    if thread:
        subject, about, changed = thread, thread.key, ask.changed(thread)
    else:
        subject = ask.resolve(about) if about else None
        if about and subject is None:
            problem, about = problem or "That is no longer in the app. You can still ask about anything else.", ""
        subject, changed = subject or ask.Context("", suggestions=ask.GENERAL), None
    asked = {m.question for m in thread.messages} if thread else set()
    last = thread.messages[-1] if thread and thread.messages else None
    context = dict(
        thread=thread, subject=subject, key=about, selected=selected[:ask.MAX_SELECTED], question=question,
        problem=problem, changed=changed, last=last, max_question=ask.MAX_QUESTION,
        suggestions=[] if thread and thread.pending else [s for s in subject.suggestions if s not in asked][:3],
        when=lambda at: today_view.when_text(at, datetime.now(timezone.utc)), cap=ask.cap(), part=part)
    if part:
        return render("ui/_ask.html", **context)
    return _more_page("ask", "Ask", back=back or subject.href or MORE, **context)


@router.get("/ask", response_class=HTMLResponse)
def ask_page(about: str = "", selected: str = "", part: str = "") -> HTMLResponse:
    return _ask_page(bool(part), about=about, selected=selected)


@router.get("/ask/history", response_class=HTMLResponse)
def ask_history(q: str = "") -> HTMLResponse:
    q = q.strip()[:80]
    return _more_page("ask_history", "Ask history", about="", q=q, rows=ask.history(q), any=ask.question_count(),
                      when=lambda at: today_view.when_text(at, datetime.now(timezone.utc)))


@router.get("/ask/{thread_id}", response_class=HTMLResponse)
def ask_thread(thread_id: int, part: str = "") -> HTMLResponse:
    thread = ask.load(thread_id)
    if thread is None:
        raise HTTPException(status_code=404)
    return _ask_page(bool(part), thread, back=f"{ask.PREFIX}/history")


def _asked(thread_id: int, part: str) -> RedirectResponse:
    return _go(f"{ask.PREFIX}/{thread_id}" + ("?part=1" if part else ""))


@router.post("/ask")
def ask_new(question: str = Form(""), about: str = Form(""), selected: str = Form(""), part: str = "") -> Response:
    try:
        return _asked(ask.ask(question, about, selected), part)
    except ask.Refused as exc:
        return _ask_page(bool(part), about=about, selected=selected, question=question, problem=str(exc))


@router.post("/ask/{thread_id}")
def ask_more(thread_id: int, question: str = Form(""), part: str = "") -> Response:
    try:
        return _asked(ask.ask(question, thread_id=thread_id), part)
    except ask.Refused as exc:
        thread = ask.load(thread_id)
        if thread is None:
            raise HTTPException(status_code=404) from exc
        return _ask_page(bool(part), thread, question=question, problem=str(exc), back=f"{ask.PREFIX}/history")


@router.post("/ask/{thread_id}/retry")
def ask_retry(thread_id: int, part: str = "") -> Response:
    try:
        ask.retry(thread_id)
    except ask.Refused as exc:
        return _ask_page(bool(part), ask.load(thread_id), problem=str(exc), back=f"{ask.PREFIX}/history")
    return _asked(thread_id, part)
