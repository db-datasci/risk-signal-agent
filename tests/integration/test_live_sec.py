"""Checks against the real SEC EDGAR service.

Deselected by default. Run with:  pytest -m live   (needs SEC_USER_AGENT)

Kept deliberately tiny (a hard request budget) because the SEC rate limit is per
user across all machines: CI runs these one job at a time, never in parallel.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from contracts import assert_index_contract, assert_submissions_contract, assert_tickers_contract

from risk_signal_agent import edgar

pytestmark = pytest.mark.live

COMPANY = "TDOC"
CIK = "1477449"
REQUEST_BUDGET = 12


@pytest.fixture(scope="module")
def client() -> Iterator[edgar.EdgarClient]:
    if not os.environ.get("SEC_USER_AGENT"):
        pytest.skip("SEC_USER_AGENT is not set")
    c = edgar.EdgarClient()
    yield c
    assert c.requests_made <= REQUEST_BUDGET, f"live suite used {c.requests_made} requests (budget {REQUEST_BUDGET})"


def test_tickers_contract(client):
    data = client.get_json(edgar.TICKERS_URL)
    assert_tickers_contract(data)
    assert any(row["ticker"] == COMPANY and str(row["cik_str"]) == CIK for row in data.values())


def test_submissions_contract(client):
    data = client.get_json(edgar.SUBMISSIONS_URL.format(name=f"CIK{CIK.zfill(10)}.json"))
    assert_submissions_contract(data)
    assert "8-K" in data["filings"]["recent"]["form"]


def test_end_to_end_download(client, tmp_path: Path):
    filings = edgar.fetch_filings(COMPANY, "8-K", limit=1, documents="all", output_dir=tmp_path, client=client)
    assert len(filings) == 1
    f = filings[0]
    assert_index_contract(client.get_json(f.url("index.json")))
    folder = Path(f.local_dir)
    assert (folder / f.primary_document).stat().st_size > 0
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    assert meta["accession_number"] == f.accession_number
