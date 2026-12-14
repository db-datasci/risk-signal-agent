"""Record real SEC responses for the offline integration tests.

Run once, and again whenever the fetch flow changes (needs SEC_USER_AGENT):

    python tests/integration/record_sec_fixtures.py

It runs one real fetch, saves every response it received, then trims the two
large listing files (all US tickers; the company's full filing history) down to
what the replay needs, so the recording stays small. About 10 requests.

Output, committed to the repo, in tests/integration/fixtures/sec/:
    manifest.json   URL -> saved response file
    expected.json   what the fetch produced: the replay must reproduce it exactly
    <hash>.<ext>    response bodies
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from risk_signal_agent import edgar

COMPANY = "TDOC"  # small-cap, files 8-Ks with exhibits regularly
FORM = "8-K"
LIMIT = 2
DOCUMENTS: edgar.Documents = "all"
MIN_RECENT_ROWS = 25  # rows kept from the filing history (more if needed to reach the chosen filings)

FIXTURES = Path(__file__).parent / "fixtures" / "sec"


class RecordingClient(edgar.EdgarClient):
    def __init__(self) -> None:
        super().__init__()
        self.recorded: dict[str, bytes] = {}

    def get(self, url: str) -> bytes:
        body = super().get(url)
        self.recorded[url] = body
        return body


def _trim_tickers(body: bytes, keep_ticker: str) -> bytes:
    data = json.loads(body)
    kept = {k: v for k, v in data.items() if v["ticker"].upper() == keep_ticker}
    return json.dumps(kept, indent=1).encode()


def _trim_submissions(body: bytes, accessions: set[str]) -> bytes:
    data: dict[str, Any] = json.loads(body)
    recent = data["filings"]["recent"]
    last_needed = max(i for i, a in enumerate(recent["accessionNumber"]) if a in accessions)
    keep = max(MIN_RECENT_ROWS, last_needed + 1)
    data["filings"]["recent"] = {k: v[:keep] for k, v in recent.items()}
    return json.dumps(data, indent=1).encode()


def _filename(url: str) -> str:
    ext = Path(url.rsplit("/", 1)[1]).suffix or ".bin"
    return hashlib.sha256(url.encode()).hexdigest()[:16] + ext


def main() -> int:
    client = RecordingClient()
    with tempfile.TemporaryDirectory() as tmp:
        filings = edgar.fetch_filings(
            COMPANY, FORM, limit=LIMIT, documents=DOCUMENTS, output_dir=Path(tmp), client=client
        )
        if len(filings) < LIMIT:
            print(f"Only {len(filings)} filings found for {COMPANY}; pick another company.", file=sys.stderr)
            return 1
        expected = {
            "company": COMPANY,
            "form": FORM,
            "limit": LIMIT,
            "documents": DOCUMENTS,
            "filings": [
                {
                    "company": f.company,
                    "ticker": f.ticker,
                    "form": f.form,
                    "accession_number": f.accession_number,
                    "filing_date": f.filing_date,
                    "items": f.items,
                    "primary_document": f.primary_document,
                    "downloaded_files": f.downloaded_files,
                    "relative_dir": Path(f.local_dir or "").relative_to(tmp).as_posix(),
                }
                for f in filings
            ],
        }

    accessions = {f.accession_number for f in filings}
    if FIXTURES.exists():
        shutil.rmtree(FIXTURES)
    FIXTURES.mkdir(parents=True)
    manifest = {}
    for url, body in client.recorded.items():
        if url == edgar.TICKERS_URL:
            body = _trim_tickers(body, COMPANY)
        elif url.startswith("https://data.sec.gov/submissions/"):
            body = _trim_submissions(body, accessions)
        name = _filename(url)
        (FIXTURES / name).write_bytes(body)
        manifest[url] = name
    (FIXTURES / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (FIXTURES / "expected.json").write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")

    size = sum(p.stat().st_size for p in FIXTURES.iterdir())
    print(f"Recorded {len(manifest)} responses ({size / 1024:.0f} KB) for {COMPANY} into {FIXTURES}")
    print(f"{client.requests_made} requests to SEC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
