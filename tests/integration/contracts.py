"""The shape of SEC responses this project relies on.

Checked against recorded responses on every run, and against the live SEC in
the `live` suite, so a format change at the SEC fails loudly in CI instead of
silently producing empty results.
"""

from __future__ import annotations

from typing import Any

SUBMISSION_COLUMNS = {
    "accessionNumber",
    "filingDate",
    "reportDate",
    "form",
    "primaryDocument",
    "items",
    "primaryDocDescription",
}


def assert_tickers_contract(data: dict[str, Any]) -> None:
    assert data, "company_tickers.json is empty"
    for row in list(data.values())[:50]:
        assert isinstance(row["cik_str"], int)
        assert isinstance(row["ticker"], str) and row["ticker"]
        assert isinstance(row["title"], str)


def assert_submissions_contract(data: dict[str, Any]) -> None:
    assert isinstance(data["name"], str) and data["name"]
    assert isinstance(data["tickers"], list)
    recent = data["filings"]["recent"]
    missing = SUBMISSION_COLUMNS - recent.keys()
    assert not missing, f"submissions 'recent' block lost columns: {sorted(missing)}"
    lengths = {len(recent[c]) for c in SUBMISSION_COLUMNS}
    assert len(lengths) == 1, f"submissions columns have different lengths: {lengths}"
    assert lengths.pop() > 0
    for date in recent["filingDate"][:20]:
        assert len(date) == 10 and date[4] == "-" and date[7] == "-", date
    for page in data["filings"].get("files", []):
        assert page["name"].endswith(".json")


def assert_index_contract(data: dict[str, Any]) -> None:
    items = data["directory"]["item"]
    assert items, "filing index lists no files"
    for item in items:
        assert isinstance(item["name"], str) and item["name"]
