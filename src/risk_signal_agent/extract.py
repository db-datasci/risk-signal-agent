"""Extract risk events from the primary document of fetched 8-K filings.

    python -m risk_signal_agent.extract                       # every filing under data/edgar_filings
    python -m risk_signal_agent.extract --ticker SAM --limit 3
    python -m risk_signal_agent.extract --filing data/edgar_filings/SAM/8-K/2025/2025-10-29_...

Reads only ``metadata.json`` -> ``primary_document`` of each filing, never its exhibits.
Results go to ``data/extractions/<ticker>/<accession>.json`` as ``FilingExtraction``;
filings already extracted are skipped unless ``--force``. Credentials come from the
environment (``ANTHROPIC_API_KEY``, loaded from ``.env`` if present).
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import anthropic

from risk_signal_agent.schema import (
    Company,
    Event,
    ExtractionResult,
    FilingExtraction,
    Flag,
    RunInfo,
)
from risk_signal_agent.taxonomy import EVENT_TYPE_DEFINITIONS, ITEMS, EventCategory, EventType

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16000
Effort = Literal["low", "medium", "high", "xhigh", "max"]
DEFAULT_EFFORT: Effort = "high"

DEFAULT_FILINGS_DIR = Path("data/edgar_filings")
DEFAULT_OUTPUT_DIR = Path("data/extractions")


class ExtractionError(RuntimeError):
    """The model returned no usable result for a filing."""


# ------------------------------------------------------------------ documents

_BLOCK_TAGS = {"p", "div", "br", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6"}
_SKIP_TAGS = {"script", "style", "ix:header"}


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """Readable text of an EDGAR HTML/iXBRL document: one block per line, hidden XBRL data dropped."""
    parser = _TextParser()
    parser.feed(html)
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


@dataclass(frozen=True)
class PrimaryDocument:
    filing_dir: Path
    metadata: dict[str, Any]
    text: str


def load_primary_document(filing_dir: Path) -> PrimaryDocument:
    """The metadata and the text of a filing's primary document (the 8-K itself, no exhibits)."""
    metadata = json.loads((filing_dir / "metadata.json").read_text(encoding="utf-8"))
    html = (filing_dir / metadata["primary_document"]).read_text(encoding="utf-8", errors="replace")
    return PrimaryDocument(filing_dir, metadata, html_to_text(html))


def iter_filing_dirs(root: Path, tickers: Iterable[str] = ()) -> Iterator[Path]:
    """Filing folders under ``root`` in a stable order, optionally only for some tickers."""
    wanted = {t.upper() for t in tickers}
    for meta in sorted(root.rglob("metadata.json")):
        if not wanted or meta.relative_to(root).parts[0].upper() in wanted:
            yield meta.parent


# ------------------------------------------------------------- evidence check

# Curly quotes and en/em dashes, by code point, folded to their ASCII forms.
_QUOTE_MAP = {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-"}


def normalize_for_match(text: str) -> str:
    """Fold the differences a faithful copy can still have: Unicode forms, curly quotes, dashes, spacing."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTE_MAP)
    return " ".join(text.split())


def evidence_flags(events: list[Event], source_text: str) -> list[Flag]:
    """Flag every evidence quote that does not appear in the source text."""
    source = normalize_for_match(source_text)
    flags = []
    for i, event in enumerate(events):
        for quote in event.evidence:
            if normalize_for_match(quote) not in source:
                flags.append(
                    Flag(event_index=i, code="evidence_not_found", message=f"Quote not in the filing: {quote!r}")
                )
    return flags


# ------------------------------------------------------------------- prompting


# What counts as a risk event. Shared word for word by the extractor and the judge.
RISK_SCOPE = (
    "A risk event is any event with a negative impact on the business itself or on its ability to serve its "
    "customers. These are not risk events: earnings in line with or better than before, ordinary financing, "
    "by-law updates, scheduled votes that pass, appointments that fill no gap, pay changes, planned successions "
    "(a departure announced as an orderly transition with a named successor, or a move to another role within "
    "the company), the Item 9.01 exhibit list and the signature block."
)


def event_type_lines() -> list[str]:
    """The taxonomy as prompt lines, grouped by category."""
    return [f"- {t.value}: {EVENT_TYPE_DEFINITIONS[t]}" for c in EventCategory for t in EventType if t.category is c]


def item_guidance_lines() -> list[str]:
    """Every Form 8-K item with its risk relevance, usual codes and note, as prompt lines."""
    lines = []
    for item in ITEMS.values():
        codes = ", ".join(t.value for t in item.typical_event_types) or "-"
        note = f" | {item.note}" if item.note else ""
        lines.append(f"- {item.number.value} | {item.title} | {item.relevance} | {codes}{note}")
    return lines


def build_system_prompt() -> str:
    """Instructions plus the full taxonomy and item guidance. Stable across filings, so it is cached."""
    lines = [
        "You extract risk events from the primary document of a US SEC Form 8-K filing.",
        "",
        RISK_SCOPE,
        "Report only risk events. A filing with no risk event gives an empty events list; that is a common, "
        "correct answer.",
        "",
        "Rules:",
        "- Use only the document you are given. Do not add facts from outside it.",
        "- One event per risk. When a filing reports several risks, report each as its own event, even when one "
        "causes the other: a restructuring (2.05) and the impairment it triggers (2.06), a bankruptcy and a "
        "going-concern doubt, an auditor change and a going-concern paragraph in the audit report, a debt default "
        "and the agreement it terminates. Every item listed for the filing that discloses a risk should have at "
        "least one event. Never fold a secondary risk into another event's summary.",
        "- Do not count the same occurrence twice: a section that only cross-references another item "
        "('incorporated herein by reference') is not a second event.",
        "- event_type: the closest code below. Use other.other only if none fits.",
        "- item: the item the event is disclosed under, as its number (e.g. 5.02).",
        "- announced_date: when the company announced the event or learned of it, if stated; effective_date: when "
        "it happened or takes effect, if stated. Use null rather than guessing.",
        "- people: everyone involved in the event, with full names and full, unabbreviated titles as written. "
        "Not the person who signs the filing, unless they are part of the event.",
        "- summary and impact: state only facts that appear in your evidence quotes. If a fact matters (an amount, "
        "a term, a reason), quote the sentence that gives it; if you do not quote it, leave it out. Attribute "
        "statements to whoever makes them in the document.",
        "- evidence: quotes copied exactly from the document, character for character, that support every claim "
        "in the event: the type, both dates, each person and title, the summary and the impact. A reviewer checks "
        "each quote against the document, so never paraphrase, shorten with ellipses or join separate sentences.",
        "",
        "Event types (code: definition):",
        *event_type_lines(),
        "",
        "Form 8-K items (number | title | how often it discloses a risk event | usual codes | note).",
        "For items marked 'risk', an event should use one of the usual codes:",
        *item_guidance_lines(),
    ]
    return "\n".join(lines)


def build_user_message(document: PrimaryDocument) -> str:
    m = document.metadata
    return (
        f"Company: {m['company']} (CIK {m['cik']})\n"
        f"Form: {m['form']}, filed {m['filing_date']}\n"
        f"Items listed for this filing: {', '.join(m.get('items', [])) or 'none'}\n\n"
        f"<document>\n{document.text}\n</document>"
    )


# ------------------------------------------------------------------- extraction


def extract_filing(
    document: PrimaryDocument,
    client: anthropic.Anthropic,
    *,
    model: str = MODEL,
    effort: Effort = DEFAULT_EFFORT,
    system_prompt: str | None = None,
) -> FilingExtraction:
    """Run the model on one primary document and return the checked, stored form of the result."""
    response = client.beta.messages.parse(
        model=model,
        max_tokens=MAX_TOKENS,
        betas=[FALLBACK_BETA],
        fallbacks="default",  # on a safety decline, the API re-runs the request on a fallback model
        output_config={"effort": effort},
        system=[
            {"type": "text", "text": system_prompt or build_system_prompt(), "cache_control": {"type": "ephemeral"}}
        ],
        messages=[{"role": "user", "content": build_user_message(document)}],
        output_format=ExtractionResult,
    )
    accession = document.metadata["accession_number"]
    if response.stop_reason == "refusal":
        raise ExtractionError(f"{accession}: the model declined ({response.stop_details})")
    if response.stop_reason == "max_tokens":
        raise ExtractionError(f"{accession}: output hit max_tokens={MAX_TOKENS} before finishing")
    result = response.parsed_output
    if result is None:
        raise ExtractionError(f"{accession}: no structured output (stop_reason={response.stop_reason})")

    usage = response.usage
    m = document.metadata
    return FilingExtraction(
        company=Company(cik=str(m["cik"]), name=m["company"], ticker=m.get("ticker")),
        accession_number=accession,
        filing_date=m["filing_date"],
        form=m["form"],
        items=list(m.get("items", [])),
        primary_document=m["primary_document"],
        events=result.events,
        flags=evidence_flags(result.events, document.text),
        run=RunInfo(
            model=response.model,
            effort=effort,
            request_id=getattr(response, "_request_id", None),
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
            cache_read_input_tokens=usage.cache_read_input_tokens or 0,
        ),
    )


def output_path(metadata: dict[str, Any], output_dir: Path) -> Path:
    ticker = metadata.get("ticker") or str(metadata["cik"])
    return output_dir / ticker / f"{metadata['accession_number']}.json"


# List prices per million tokens: (input, output, 5-minute cache write, cache read).
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
}


def estimated_cost(run: RunInfo) -> float:
    """Rough cost of one request at list prices. Unknown models (e.g. a fallback) are priced as Opus 5.5."""
    i, o, w, r = PRICES.get(run.model, PRICES[MODEL])
    return (
        run.input_tokens * i
        + run.output_tokens * o
        + run.cache_creation_input_tokens * w
        + run.cache_read_input_tokens * r
    ) / 1_000_000


def main(argv: list[str] | None = None, client: anthropic.Anthropic | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract risk events from fetched 8-K filings.")
    parser.add_argument("--filings-dir", type=Path, default=DEFAULT_FILINGS_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--ticker", action="append", default=[], help="only these tickers (repeatable)")
    parser.add_argument("--filing", type=Path, action="append", default=[], help="only these filing folders")
    parser.add_argument("--limit", type=int, default=None, help="stop after this many extractions")
    parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default=DEFAULT_EFFORT)
    parser.add_argument("--force", action="store_true", help="re-extract filings that already have a result")
    args = parser.parse_args(argv)

    if client is None:  # pragma: no cover - real client only outside tests
        from dotenv import load_dotenv

        load_dotenv()
        client = anthropic.Anthropic()

    dirs = list(args.filing) or list(iter_filing_dirs(args.filings_dir, args.ticker))
    system_prompt = build_system_prompt()
    done = failed = 0
    total_cost = 0.0
    for filing_dir in dirs:
        if args.limit is not None and done >= args.limit:
            break
        document = load_primary_document(filing_dir)
        dest = output_path(document.metadata, args.output_dir)
        if dest.exists() and not args.force:
            continue
        label = f"{document.metadata.get('ticker')} {document.metadata['filing_date']} {document.metadata['items']}"
        try:
            record = extract_filing(document, client, effort=args.effort, system_prompt=system_prompt)
        except (ExtractionError, anthropic.APIError) as e:
            failed += 1
            print(f"FAILED  {label}: {e}", file=sys.stderr)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(record.model_dump_json(indent=2), encoding="utf-8")
        done += 1
        assert record.run is not None
        cost = estimated_cost(record.run)
        total_cost += cost
        types = ", ".join(e.event_type.value for e in record.events) or "no risk events"
        flags = f" | {len(record.flags)} flag(s)" if record.flags else ""
        print(f"{label}: {types}{flags} | ~${cost:.3f}")
    print(f"\n{done} extracted, {failed} failed, estimated cost ${total_cost:.2f}")
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
