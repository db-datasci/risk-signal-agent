"""Find and download 8-K filings by item, across all companies, with EDGAR full-text search.

    python -m risk_signal_agent.search 1.05 4.02 --per-item 3
    python -m risk_signal_agent.search 8.01 --query '"jury verdict"' --per-item 2

The fetcher in ``edgar`` works company by company. To find filings that disclose a
given kind of risk event (a cyber incident, a restatement), this module asks EDGAR's
full-text search (efts.sec.gov) for 8-Ks that mention the item heading, keeps hits whose
item list really contains the item, takes the newest filing from each company, and
downloads it in the usual layout. Searches run under the same rate limiter, lock and
User-Agent (``SEC_USER_AGENT``) as the fetcher.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from risk_signal_agent.edgar import DEFAULT_OUTPUT_DIR, Documents, EdgarClient, Filing, download_filing, fetch_filings
from risk_signal_agent.taxonomy import ITEMS, normalize_item

SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"
PAGE_SIZE = 100  # what efts returns per page
DEFAULT_START = "2024-01-01"

_TICKER = re.compile(r"\(([A-Z0-9.\-]+)(?:,[^)]*)?\)\s+\(CIK")


@dataclass(frozen=True)
class SearchHit:
    cik: str  # unpadded
    company: str
    ticker: str | None
    accession_number: str
    filing_date: str
    form: str
    items: tuple[str, ...]


def _hit(source: dict[str, Any]) -> SearchHit:
    name = (source.get("display_names") or [""])[0]
    ticker = _TICKER.search(name)
    return SearchHit(
        cik=str(int(source["ciks"][0])),
        company=name.split("  (")[0].strip(),
        ticker=ticker.group(1) if ticker else None,
        accession_number=source["adsh"],
        filing_date=source["file_date"],
        form=source["form"],
        items=tuple(source.get("items") or ()),
    )


def search_8k(
    item: str,
    client: EdgarClient,
    *,
    query: str | None = None,
    start_date: str = DEFAULT_START,
    end_date: str | None = None,
    include_amendments: bool = False,
    max_pages: int = 5,
) -> Iterator[SearchHit]:
    """8-K filings whose item list contains ``item``, newest first as the search ranks them.

    ``query`` defaults to the quoted item heading (e.g. '"Item 1.05"'); pass words of your
    own for catch-all items such as 8.01. A filing appears once even if several of its
    documents match.
    """
    number = normalize_item(item).value
    params = {"q": query or f'"Item {number}"', "forms": "8-K", "dateRange": "custom", "startdt": start_date}
    if end_date:
        params["enddt"] = end_date
    seen: set[str] = set()
    for page in range(max_pages):
        data = client.get_json(f"{SEARCH_URL}?{urllib.parse.urlencode({**params, 'from': page * PAGE_SIZE})}")
        hits = data["hits"]["hits"]
        for h in hits:
            hit = _hit(h["_source"])
            if hit.accession_number in seen or number not in hit.items:
                continue
            if hit.form != "8-K" and not (include_amendments and hit.form == "8-K/A"):
                continue
            seen.add(hit.accession_number)
            yield hit
        if len(hits) < PAGE_SIZE:
            return


def pick_per_company(
    hits: Iterator[SearchHit], limit: int, exclude_ciks: frozenset[str] = frozenset()
) -> list[SearchHit]:
    """The newest hit per company, up to ``limit`` companies, skipping ``exclude_ciks``."""
    by_cik: dict[str, SearchHit] = {}
    for hit in hits:
        if hit.cik in exclude_ciks:
            continue
        current = by_cik.get(hit.cik)
        if current is None or hit.filing_date > current.filing_date:
            by_cik[hit.cik] = hit
    return sorted(by_cik.values(), key=lambda h: h.filing_date, reverse=True)[:limit]


def download_hit(hit: SearchHit, client: EdgarClient, output_dir: Path, documents: Documents = "primary") -> Filing:
    """Look the filing up in the company's submissions and download it like the fetcher does."""
    listed = fetch_filings(
        hit.cik,
        hit.form,
        limit=None,
        start_date=hit.filing_date,
        end_date=hit.filing_date,
        output_dir=None,
        client=client,
    )
    match = next((f for f in listed if f.accession_number == hit.accession_number), None)
    if match is None:
        raise LookupError(f"{hit.accession_number} not in the submissions of CIK {hit.cik}")
    download_filing(match, output_dir, client, documents=documents)
    return match


def main(argv: list[str] | None = None, client: EdgarClient | None = None) -> int:
    p = argparse.ArgumentParser(description="Find and download 8-K filings by item across all companies.")
    p.add_argument("items", nargs="+", help="Form 8-K items, e.g. 1.05 4.02")
    p.add_argument("--per-item", type=int, default=3, help="companies per item (newest filing each)")
    p.add_argument("--query", help="full-text query instead of the item heading, e.g. '\"jury verdict\"'")
    p.add_argument("--start-date", default=DEFAULT_START)
    p.add_argument("--end-date")
    p.add_argument("--documents", choices=["primary", "all", "full_submission"], default="all")
    p.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    p.add_argument("--list-only", action="store_true", help="print the picks, download nothing")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    client = client or EdgarClient()
    failed = False
    for raw in args.items:
        number = normalize_item(raw)
        hits = search_8k(number.value, client, query=args.query, start_date=args.start_date, end_date=args.end_date)
        picks = pick_per_company(hits, args.per_item)
        print(f"Item {number.value} ({ITEMS[number].title}): {len(picks)} filing(s)")
        for hit in picks:
            who = f"{hit.ticker or '-':<6} {hit.company[:40]:<40}"
            line = f"    {hit.filing_date}  {hit.accession_number}  {who} items={','.join(hit.items)}"
            if args.list_only:
                print(line)
                continue
            try:
                download_hit(hit, client, args.output_dir, args.documents)
                print(line)
            except Exception as e:  # keep going with the other filings
                failed = True
                print(f"{line}  FAILED - {e}", file=sys.stderr)
    print(f"{client.requests_made} requests to SEC", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
