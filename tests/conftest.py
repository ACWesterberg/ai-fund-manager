"""Shared test fixtures."""
import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_alias_store(tmp_path, monkeypatch):
    """Point the learned-alias store at a temp file for every test.

    Autouse and unconditional: importing through the web routes records aliases
    as a side effect, so without this a test run writes into the real DATA_DIR
    and then leaks into later tests — a learned name would silently outrank the
    universe ISIN map, which is exactly what aliases are designed to do.
    """
    monkeypatch.setenv("FUND_ALIAS_PATH", str(tmp_path / "ticker_aliases.json"))


@pytest.fixture(autouse=True)
def no_live_llm_calls(monkeypatch):
    """Fail any unmocked LLM call instead of billing a real one.

    Without credentials `call_llm` raises LLMError on its own, so this changes
    nothing on CI — but on a developer box with keys in .env the learning
    distillation inside `fund run` / `paper-track` would otherwise reach the API
    during a test run. Tests that want a response monkeypatch their own.
    """
    from fundmgr.engine import client

    def _refuse(*a, **k):
        raise client.LLMError("live LLM calls are disabled under test")

    monkeypatch.setattr(client, "call_llm", _refuse)


@pytest.fixture(autouse=True)
def no_real_lab_runs(tmp_path, monkeypatch):
    """Today and the Lab list the stored What-If results: never the developer's own,
    and never the job another test left in the slot."""
    from fundmgr.engine import whatif
    from fundmgr.web import whatif as web_whatif

    monkeypatch.setattr(whatif, "WHATIF_DIR", tmp_path / "whatif-results")
    monkeypatch.setattr(web_whatif, "_job", None)


@pytest.fixture
def alias_file() -> Path:
    """The isolated alias file for the current test."""
    return Path(os.environ["FUND_ALIAS_PATH"])


@pytest.fixture(autouse=True)
def authenticated_dashboard_tests(monkeypatch):
    """Existing route tests exercise authenticated access; auth tests opt out per client."""
    from starlette.testclient import TestClient

    monkeypatch.setenv("FUND_WEB_USERNAME", "fund")
    monkeypatch.setenv("FUND_WEB_PASSWORD", "test-password")
    # Never create the host's session key file inside the checkout.
    monkeypatch.setenv("FUND_WEB_SESSION_SECRET", "test-session-secret-" + "0" * 32)
    original = TestClient.__init__

    def init(self, *args, **kwargs):
        headers = dict(kwargs.get("headers") or {})
        headers.setdefault("Authorization", "Basic ZnVuZDp0ZXN0LXBhc3N3b3Jk")
        kwargs["headers"] = headers
        original(self, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", init)


@pytest.fixture(autouse=True)
def own_ask_history(tmp_path, monkeypatch):
    """Questions land in a file of the test's own, and no account list is remembered."""
    from fundmgr.web import add_account, ask
    monkeypatch.setattr(ask, "DB_PATH", tmp_path / "ask" / "ask.db")
    monkeypatch.setattr(add_account, "_listed", None)
