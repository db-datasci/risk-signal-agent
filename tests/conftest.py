"""Shared fixtures. Every test runs offline: no request ever reaches the SEC."""

from __future__ import annotations

import pytest

from risk_signal_agent import edgar

CIK = "1"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK0000000001.json"
OLDER_PAGE = "https://data.sec.gov/submissions/CIK0000000001-submissions-001.json"


def columns(rows: list[dict]) -> dict:
    """Build EDGAR's column-oriented filings block from row dicts."""
    keys = ["accessionNumber", "filingDate", "reportDate", "form", "primaryDocument", "items", "primaryDocDescription"]
    return {k: [r.get(k, "") for r in rows] for k in keys}


RECENT_ROWS = [
    {
        "accessionNumber": "0000000001-26-000004",
        "filingDate": "2026-04-01",
        "form": "8-K",
        "primaryDocument": "a.htm",
        "items": "2.02,9.01",
        "reportDate": "2026-03-31",
    },
    {"accessionNumber": "0000000001-26-000003", "filingDate": "2026-03-01", "form": "10-Q", "primaryDocument": "q.htm"},
    {
        "accessionNumber": "0000000001-26-000002",
        "filingDate": "2026-02-01",
        "form": "8-K/A",
        "primaryDocument": "b.htm",
        "items": "5.02",
    },
    {
        "accessionNumber": "0000000001-25-000001",
        "filingDate": "2025-12-01",
        "form": "8-K",
        "primaryDocument": "c.htm",
        "items": "",
    },
]
OLDER_ROWS = [
    {
        "accessionNumber": "0000000001-24-000009",
        "filingDate": "2024-06-01",
        "form": "8-K",
        "primaryDocument": "d.htm",
        "items": "1.01",
    },
]


class FakeClient(edgar.EdgarClient):
    """EdgarClient that serves canned JSON/bytes and records every URL requested."""

    def __init__(self, json_responses: dict | None = None, index_items: list[str] | None = None):
        self.user_agent = "Test Suite test@example.com"
        self.calls: list[str] = []
        self.json_responses = json_responses or {}
        self.index_items = index_items or []

    @property
    def requests_made(self) -> int:
        return len(self.calls)

    def get_json(self, url: str) -> dict:
        self.calls.append(url)
        if url.endswith("/index.json"):
            return {"directory": {"item": [{"name": n, "type": "text.gif"} for n in self.index_items]}}
        if url not in self.json_responses:
            raise AssertionError(f"unexpected request: {url}")
        return self.json_responses[url]

    def get(self, url: str) -> bytes:
        self.calls.append(url)
        return f"<html>{url}</html>".encode()


@pytest.fixture(autouse=True)
def reset_ticker_cache():
    edgar._ticker_cache = None
    yield
    edgar._ticker_cache = None


@pytest.fixture(autouse=True)
def no_real_network(request, monkeypatch):
    """Block all network access, except in tests marked `live`."""
    if request.node.get_closest_marker("live"):
        return

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the network; mark it `live` if that is intended")

    monkeypatch.setattr(edgar.urllib.request, "urlopen", refuse)


@pytest.fixture
def client() -> FakeClient:
    return FakeClient(
        json_responses={
            SUBMISSIONS: {
                "name": "TestCo",
                "tickers": ["TST"],
                "filings": {"recent": columns(RECENT_ROWS), "files": [{"name": OLDER_PAGE.rsplit("/", 1)[1]}]},
            },
            OLDER_PAGE: columns(OLDER_ROWS),
            edgar.TICKERS_URL: {
                "0": {"cik_str": 1, "ticker": "TST", "title": "TestCo"},
                "1": {"cik_str": 1067983, "ticker": "BRK-B", "title": "Berkshire Hathaway"},
            },
        },
        index_items=[
            "a.htm",
            "ex99-1.htm",
            "R1.htm",
            "R12.htm",
            "0000000001-26-000004-index.htm",
            "0000000001-26-000004-index-headers.html",
            "FilingSummary.xml",
            "tst-20260401_lab.xml",
            "logo.jpg",
            "Financial_Report.xlsx",
            "0000000001-26-000004.txt",
            "ex10-1.htm",
        ],
    )
