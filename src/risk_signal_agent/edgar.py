"""Download filings of any form type, for any company, from SEC EDGAR.

The SEC requires every automated request to identify itself with a User-Agent
that includes a contact email. Set it in the environment, never in code:

    PowerShell:  $env:SEC_USER_AGENT = "Your Name you@example.com"
    Bash:        export SEC_USER_AGENT="Your Name you@example.com"

How this module stays inside SEC fair-access rules
(https://www.sec.gov/os/accessing-edgar-data):

- Limit is 10 requests/second per user, across all machines. Every request in
  this process goes through one shared RateLimiter (default 8/s, never above 10),
  so threads and multiple EdgarClient objects cannot add up past it.
- A process lock lets only one EDGAR download run per user account on this
  machine at a time; a second run waits instead of doubling the rate.
- If the SEC still signals a rate block (429, or 403 "Request Rate Threshold
  Exceeded"), all requests stop for a cool-down longer than the SEC's 10-minute
  recovery window, because any request during the block extends it.
- Server errors and network failures back off with jitter, and the back-off
  pauses every thread, not just the one that failed.
- Responses are requested gzip-compressed, as the SEC recommends.
- Fewer requests: filings already complete on disk are skipped without any
  request, and older submission pages are only fetched when needed.

Layout on disk (one folder per filing, so exhibits and metadata stay together):

    data/edgar_filings/<TICKER>/<FORM>/<YEAR>/<FILING-DATE>_<ACCESSION>/
        metadata.json           (written last: its presence marks the filing complete)
        <primary document>.htm
        <exhibits>.htm          (when documents="all")

Command line:

    python -m risk_signal_agent.edgar JPM XOM --form 8-K --limit 20 --documents all
"""

from __future__ import annotations

import argparse
import email.utils
import gzip
import http.client
import json
import logging
import os
import random
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import IO, Any, Literal, cast

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "edgar_filings"

SUBMISSIONS_URL = "https://data.sec.gov/submissions/{name}"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_nodash}/{name}"

SEC_MAX_REQUESTS_PER_SECOND = 10.0
DEFAULT_REQUESTS_PER_SECOND = 8.0
# The SEC lifts a block once requests stay below the limit for 10 minutes. Wait a bit longer.
RATE_BLOCK_COOLDOWN_SECONDS = 11 * 60
LOCK_FILE = Path(tempfile.gettempdir()) / "risk_signal_agent_edgar.lock"

# Files in a filing folder that are not documents worth keeping.
_SKIP_FILE = re.compile(
    r"(^R\d+\.htm$|-index\.html?$|-index-headers\.html?$|^FilingSummary\.xml$|\.(jpg|jpeg|gif|png|css|js|zip|xsd|xml|xlsx|json)$)",
    re.IGNORECASE,
)

Documents = Literal["primary", "all", "full_submission"]


class EdgarAccessError(RuntimeError):
    """The SEC refused access (e.g. User-Agent rejected) or kept rate-blocking us."""


# ------------------------------------------------------------------ rate limit


class RateLimiter:
    """Thread-safe request pacer: hands out start times at least 1/rate apart.

    Threads reserve the next free slot under a lock, then sleep outside it, so
    any number of threads together never exceed the rate. pause() pushes the
    next free slot into the future for everyone (back-off and cool-down).
    """

    def __init__(
        self,
        max_per_second: float = DEFAULT_REQUESTS_PER_SECOND,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ):
        if not 0 < max_per_second <= SEC_MAX_REQUESTS_PER_SECOND:
            raise ValueError(
                f"max_per_second must be in (0, {SEC_MAX_REQUESTS_PER_SECOND:g}]: the SEC limit "
                f"is {SEC_MAX_REQUESTS_PER_SECOND:g} requests/second per user"
            )
        self.min_interval = 1.0 / max_per_second
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._lock = threading.Lock()
        self._next_slot = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self.min_interval
        if slot > now:
            self._sleep(slot - now)

    def pause(self, seconds: float) -> None:
        with self._lock:
            self._next_slot = max(self._next_slot, self._clock() + seconds)


# One limiter for the whole process, shared by every EdgarClient by default.
DEFAULT_LIMITER = RateLimiter()


# ---------------------------------------------------------------- process lock


class ProcessLock:
    """Exclusive OS file lock, so only one EDGAR download runs at a time.

    The OS releases the lock when the process exits, even after a crash, so a
    stale lock file never blocks future runs.
    """

    def __init__(self, path: Path = LOCK_FILE):
        self.path = Path(path)
        self._fh: IO[bytes] | None = None
        self._guard = threading.Lock()

    @property
    def held(self) -> bool:
        return self._fh is not None

    def _try_lock(self, fh: IO[bytes]) -> bool:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def acquire(self, timeout: float | None = None, poll: float = 2.0) -> None:
        """Block until the lock is ours. timeout=None waits forever."""
        with self._guard:
            if self._fh is not None:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self.path, "a+b")  # noqa: SIM115 - held open for the life of the lock
            if fh.seek(0, os.SEEK_END) == 0:
                fh.write(b"\0")  # Windows locks a byte range; make sure one exists
                fh.flush()
            deadline = None if timeout is None else time.monotonic() + timeout
            warned = False
            while not self._try_lock(fh):
                if deadline is not None and time.monotonic() >= deadline:
                    fh.close()
                    raise EdgarAccessError(
                        f"Another EDGAR download holds {self.path}; running both would break the SEC rate limit."
                    )
                if not warned:
                    log.warning("Another EDGAR download is running; waiting for it to finish (%s).", self.path)
                    warned = True
                time.sleep(poll)
            self._fh = fh

    def release(self) -> None:
        with self._guard:
            if self._fh is None:
                return
            try:
                if sys.platform == "win32":
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None


DEFAULT_PROCESS_LOCK = ProcessLock()


# --------------------------------------------------------------------------- HTTP

_TRANSIENT_STATUS = {500, 502, 503, 504}
_NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse a Retry-After header: delta-seconds or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _decode_body(raw: bytes, content_encoding: str | None) -> bytes:
    enc = (content_encoding or "").lower().strip()
    if enc == "gzip":
        return gzip.decompress(raw)
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)  # raw deflate stream
    return raw


def _error_body(e: urllib.error.HTTPError) -> bytes:
    try:
        return _decode_body(e.read() or b"", e.headers.get("Content-Encoding") if e.headers else None)
    except Exception:
        return b""


class EdgarClient:
    """HTTP client for SEC EDGAR that keeps to the SEC's fair-access rules.

    Args:
        user_agent: "Name email@example.com"; defaults to $SEC_USER_AGENT.
        limiter: Shared pacer; defaults to the process-wide DEFAULT_LIMITER.
        process_lock: Lock that keeps a second download process from running at
            the same time; None disables it (tests). Taken on the first request.
        max_retries: Retries for server errors and network failures.
        max_rate_blocks: Rate blocks to sit out before giving up.
        cooldown_seconds: How long to stop all requests after a rate block.
        timeout: Socket timeout per request, seconds.
    """

    def __init__(
        self,
        user_agent: str | None = None,
        *,
        limiter: RateLimiter | None = None,
        process_lock: ProcessLock | None = DEFAULT_PROCESS_LOCK,
        max_retries: int = 5,
        max_rate_blocks: int = 2,
        cooldown_seconds: float = RATE_BLOCK_COOLDOWN_SECONDS,
        timeout: float = 30.0,
    ):
        ua = user_agent or os.environ.get("SEC_USER_AGENT")
        if not ua or "@" not in ua:
            raise ValueError(
                "SEC requires a User-Agent with a contact email. Set SEC_USER_AGENT, "
                'e.g. "Your Name you@example.com", or pass user_agent=.'
            )
        self.user_agent: str = ua
        self.limiter = limiter or DEFAULT_LIMITER
        self.process_lock = process_lock
        self.max_retries = max_retries
        self.max_rate_blocks = max_rate_blocks
        self.cooldown_seconds = cooldown_seconds
        self.timeout = timeout
        self.requests_made = 0

    def _backoff(self, attempt: int) -> float:
        return min(60.0, 2.0**attempt) + random.uniform(0, 1)

    def get(self, url: str) -> bytes:
        if self.process_lock is not None and not self.process_lock.held:
            self.process_lock.acquire()
        failures = 0
        blocks = 0
        while True:
            self.limiter.acquire()
            self.requests_made += 1
            req = urllib.request.Request(
                url, headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return _decode_body(resp.read(), resp.headers.get("Content-Encoding"))
            except urllib.error.HTTPError as e:
                body = _error_body(e)
                if e.code == 403 and b"Undeclared Automated Tool" in body:
                    raise EdgarAccessError(
                        "SEC rejected the User-Agent. Use 'Name email@example.com' in SEC_USER_AGENT."
                    ) from e
                if e.code == 429 or (e.code == 403 and b"Rate Threshold" in body):
                    blocks += 1
                    if blocks > self.max_rate_blocks:
                        raise EdgarAccessError(
                            f"SEC rate-blocked this IP {blocks} times; stopping. Try again later."
                        ) from e
                    retry_after = _retry_after_seconds(e.headers.get("Retry-After") if e.headers else None)
                    wait = retry_after if retry_after is not None else self.cooldown_seconds
                    log.warning("SEC rate limit hit (HTTP %s). Pausing all requests for %.0fs.", e.code, wait)
                    self.limiter.pause(wait)
                    continue
                if e.code in _TRANSIENT_STATUS and failures < self.max_retries:
                    delay = self._backoff(failures)
                    failures += 1
                    log.info("HTTP %s from SEC; retrying in %.1fs (%d/%d).", e.code, delay, failures, self.max_retries)
                    self.limiter.pause(delay)
                    continue
                raise
            except _NETWORK_ERRORS as e:
                if failures < self.max_retries:
                    delay = self._backoff(failures)
                    failures += 1
                    log.info("Network error (%s); retrying in %.1fs (%d/%d).", e, delay, failures, self.max_retries)
                    self.limiter.pause(delay)
                    continue
                raise

    def get_json(self, url: str) -> dict[str, Any]:
        return cast(dict[str, Any], json.loads(self.get(url)))


# ------------------------------------------------------------------- data types


@dataclass
class Filing:
    cik: str  # unpadded, e.g. "19617"
    company: str
    ticker: str | None
    form: str
    accession_number: str  # with dashes, e.g. "0000019617-25-000123"
    filing_date: str  # YYYY-MM-DD
    report_date: str | None
    primary_document: str
    items: list[str] = field(default_factory=list)  # 8-K item numbers, e.g. ["2.02", "9.01"]
    description: str | None = None
    local_dir: str | None = None
    downloaded_files: list[str] = field(default_factory=list)

    @property
    def accession_nodash(self) -> str:
        return self.accession_number.replace("-", "")

    def url(self, name: str | None = None) -> str:
        return ARCHIVE_URL.format(
            cik=self.cik, accession_nodash=self.accession_nodash, name=name or self.primary_document
        )


# -------------------------------------------------------------- company lookup

_ticker_cache: dict[str, tuple[str, str]] | None = None


def resolve_company(company: str | int, client: EdgarClient) -> tuple[str, str | None]:
    """Return (cik_unpadded, ticker_or_None) for a ticker ("JPM") or CIK (19617 / "0000019617")."""
    global _ticker_cache
    s = str(company).strip()
    if s.isdigit():
        return str(int(s)), None
    if _ticker_cache is None:
        data = client.get_json(TICKERS_URL)
        _ticker_cache = {row["ticker"].upper(): (str(row["cik_str"]), row["title"]) for row in data.values()}
    key = s.upper().replace(".", "-")  # SEC lists BRK.B as BRK-B
    if key not in _ticker_cache:
        raise ValueError(f"Unknown ticker {company!r}. Pass the CIK instead.")
    return _ticker_cache[key][0], key


# ---------------------------------------------------------- filing enumeration


def _rows(block: dict[str, list[Any]]) -> Iterator[dict[str, Any]]:
    """Turn EDGAR's column-oriented 'recent' block into row dicts (newest first)."""
    keys = list(block.keys())
    for values in zip(*(block[k] for k in keys), strict=True):
        yield dict(zip(keys, values, strict=True))


def iter_filings(cik: str, client: EdgarClient) -> Iterator[tuple[dict[str, Any], str, str | None]]:
    """Yield (row, company_name, first_ticker) for every filing, newest first.

    Older filings live in extra pages listed under filings.files; they are only
    fetched when the caller keeps iterating past the most recent ~1000.
    """
    subs = client.get_json(SUBMISSIONS_URL.format(name=f"CIK{cik.zfill(10)}.json"))
    name = subs.get("name", "")
    ticker = (subs.get("tickers") or [None])[0]
    yield from ((r, name, ticker) for r in _rows(subs["filings"]["recent"]))
    for page in subs["filings"].get("files", []):
        older = client.get_json(SUBMISSIONS_URL.format(name=page["name"]))
        yield from ((r, name, ticker) for r in _rows(older))


def _as_date(d: str | date | None) -> str | None:
    return d.isoformat() if isinstance(d, date) else d


# ------------------------------------------------------------------ main entry


def fetch_filings(
    company: str | int,
    form_type: str | Sequence[str],
    *,
    limit: int | None = 10,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    include_amendments: bool = False,
    documents: Documents = "primary",
    output_dir: str | Path | None = DEFAULT_OUTPUT_DIR,
    overwrite: bool = False,
    client: EdgarClient | None = None,
    user_agent: str | None = None,
    label: str | None = None,
) -> list[Filing]:
    """Find a company's filings of the given form type(s) and download them.

    Args:
        company: Ticker ("JPM") or CIK (19617, "0000019617").
        form_type: One form ("8-K", "10-K", "4", "S-1", ...) or several.
        limit: Most filings to return, newest first. None for all.
        start_date / end_date: Inclusive filing-date bounds, "YYYY-MM-DD" or date.
        include_amendments: Also match "<form>/A" (e.g. "8-K/A").
        documents: "primary" = main document only; "all" = main document plus
            exhibits (press releases in EX-99 are where 8-K news usually is);
            "full_submission" = the single .txt with every document embedded.
        output_dir: Root folder for downloads. None = list filings only, no download.
        overwrite: Re-download files that already exist.
        client / user_agent: Reuse an EdgarClient, or give the User-Agent directly.
        label: Folder name to file under instead of the ticker. Use it to keep a
            predecessor company's filings with its successor (e.g. CIK 34088 -> "XOM").

    Returns:
        Filing records, newest first, with local_dir and downloaded_files set
        when output_dir is given.
    """
    client = client or EdgarClient(user_agent=user_agent)
    forms = {form_type} if isinstance(form_type, str) else set(form_type)
    forms = {f.upper() for f in forms}
    if include_amendments:
        forms |= {f"{f}/A" for f in forms if not f.endswith("/A")}
    start, end = _as_date(start_date), _as_date(end_date)

    cik, ticker = resolve_company(company, client)
    results: list[Filing] = []
    if limit is not None and limit <= 0:
        return results
    for row, name, sub_ticker in iter_filings(cik, client):
        filed = row["filingDate"]
        if end and filed > end:
            continue
        if start and filed < start:
            break  # rows are newest first, so nothing older can match
        if row["form"].upper() not in forms:
            continue
        results.append(
            Filing(
                cik=cik,
                company=name,
                ticker=label or ticker or sub_ticker,
                form=row["form"],
                accession_number=row["accessionNumber"],
                filing_date=filed,
                report_date=row.get("reportDate") or None,
                primary_document=row["primaryDocument"],
                items=[i for i in (row.get("items") or "").split(",") if i],
                description=row.get("primaryDocDescription") or None,
            )
        )
        if limit is not None and len(results) >= limit:
            break  # stop before the generator fetches another page

    if output_dir is not None:
        for f in results:
            download_filing(f, Path(output_dir), client, documents=documents, overwrite=overwrite)
    return results


def filing_dir(filing: Filing, output_dir: Path) -> Path:
    """<root>/<TICKER or CIK>/<FORM>/<YEAR>/<FILING-DATE>_<ACCESSION>/"""
    who = (filing.ticker or f"CIK{filing.cik.zfill(10)}").upper()
    form = filing.form.replace("/", "_")  # "8-K/A" -> "8-K_A"
    return output_dir / who / form / filing.filing_date[:4] / f"{filing.filing_date}_{filing.accession_number}"


def _document_names(filing: Filing, client: EdgarClient, documents: Documents) -> list[str]:
    if documents == "primary":
        return [filing.primary_document]
    if documents == "full_submission":
        return [f"{filing.accession_number}.txt"]
    index = client.get_json(filing.url("index.json"))
    names = [item["name"] for item in index["directory"]["item"] if item.get("type") != "folder.gif"]
    keep = [n for n in names if not _SKIP_FILE.search(n) and n != f"{filing.accession_number}.txt"]
    # Primary document first, the rest in folder order.
    return [filing.primary_document] + [n for n in keep if n != filing.primary_document]


def download_filing(
    filing: Filing,
    output_dir: Path,
    client: EdgarClient,
    *,
    documents: Documents = "primary",
    overwrite: bool = False,
) -> Path:
    """Download one filing's documents, then write metadata.json to mark it complete.

    A filing that is already complete on disk (same documents mode, every file
    present) costs no requests at all, so reruns and resumed jobs are cheap.
    """
    dest = filing_dir(filing, output_dir)
    filing.local_dir = str(dest)
    if not overwrite:
        done = _completed_files(dest, documents)
        if done is not None:
            filing.downloaded_files = done
            return dest
    dest.mkdir(parents=True, exist_ok=True)
    filing.downloaded_files = []
    for name in _document_names(filing, client, documents):
        path = dest / name  # primary docs can sit in a subfolder (e.g. Form 4 XSLT views)
        if overwrite or not path.exists():
            _write_atomic(path, client.get(filing.url(name)))
        filing.downloaded_files.append(name)
    meta = asdict(filing) | {"source_url": filing.url(), "documents_mode": documents}
    _write_atomic(dest / "metadata.json", json.dumps(meta, indent=2).encode("utf-8"))
    return dest


def _completed_files(dest: Path, documents: Documents) -> list[str] | None:
    """File list from a finished download of the same mode, or None if it must be (re)fetched."""
    try:
        meta = json.loads((dest / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    files = meta.get("downloaded_files") or []
    if meta.get("documents_mode") != documents or not files:
        return None
    if not all((dest / f).is_file() for f in files):
        return None
    return files


def _write_atomic(path: Path, data: bytes) -> None:
    """Write via a temporary file and rename, so an interrupted run never leaves a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# ------------------------------------------------------------------------ CLI


def main(argv: Iterable[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Download SEC EDGAR filings.")
    p.add_argument("companies", nargs="+", help="Tickers or CIKs; COMPANY:LABEL files under LABEL (e.g. 34088:XOM)")
    p.add_argument("--form", action="append", required=True, help="Form type; repeat for several")
    p.add_argument("--limit", type=int, default=10, help="Filings per company (0 = all)")
    p.add_argument("--start-date")
    p.add_argument("--end-date")
    p.add_argument("--include-amendments", action="store_true")
    p.add_argument("--documents", choices=["primary", "all", "full_submission"], default="primary")
    p.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--list-only", action="store_true", help="Print matches, download nothing")
    p.add_argument(
        "--max-rps",
        type=float,
        default=DEFAULT_REQUESTS_PER_SECOND,
        help=f"Requests per second (max {SEC_MAX_REQUESTS_PER_SECOND:g}, the SEC limit)",
    )
    args = p.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        limiter = RateLimiter(args.max_rps)
    except ValueError as e:
        p.error(str(e))
    client = EdgarClient(limiter=limiter)
    failed = False
    for spec in args.companies:
        company, _, label = spec.partition(":")
        try:
            filings = fetch_filings(
                company,
                args.form,
                limit=args.limit or None,
                start_date=args.start_date,
                end_date=args.end_date,
                include_amendments=args.include_amendments,
                documents=args.documents,
                output_dir=None if args.list_only else args.output_dir,
                overwrite=args.overwrite,
                client=client,
                label=label or None,
            )
        except Exception as e:  # keep going with the other companies
            print(f"{company}: FAILED - {e}", file=sys.stderr)
            failed = True
            continue
        span = f"{filings[-1].filing_date} .. {filings[0].filing_date}" if filings else "-"
        name = filings[0].company if filings else ""
        print(f"{spec:<6} {name[:40]:<40} {len(filings):>3} filings  {span}")
        for f in filings:
            items = ",".join(f.items)
            files = len(f.downloaded_files)
            print(f"    {f.filing_date}  {f.form:<6} {f.accession_number}  items={items:<14} files={files}")
    print(f"{client.requests_made} requests to SEC", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
