"""LLM judge: check stored extractions against the filing they came from.

    python -m risk_signal_agent.judge                  # every extraction under data/extractions
    python -m risk_signal_agent.judge --ticker TDOC

For each filing the judge gets the primary document and the extracted events, and
returns a verdict per event plus any risk events the extractor missed:

- **Grounding**: each claim (dates, people, summary, impact) is checked against the
  event's evidence quotes alone. A claim the quotes do not back is ``unsupported``,
  even if it is true elsewhere in the document: the quotes must carry the event.
- **Correctness**: whether the event is a risk event at all, and whether its code is
  the right one, checked against the document and the code definitions.
- **Completeness**: risk events in the document that the extraction left out.

The judge runs on a different model from the extractor (``JUDGE_MODEL``). A stored
judgement made by another model is redone.

Whether an event passes is decided in code from those checks, not by the judge, so
the rule stays the same across runs. Results go to ``data/judgements/<ticker>/<accession>.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, ConfigDict, Field, computed_field

from risk_signal_agent.extract import (
    DEFAULT_EFFORT,
    DEFAULT_FILINGS_DIR,
    FALLBACK_BETA,
    MAX_TOKENS,
    RISK_SCOPE,
    Effort,
    ExtractionError,
    PrimaryDocument,
    estimated_cost,
    event_type_lines,
    item_guidance_lines,
    iter_filing_dirs,
    load_primary_document,
    output_path,
)
from risk_signal_agent.schema import Event, FilingExtraction, Person, RunInfo
from risk_signal_agent.taxonomy import EventType

# A different model from the extractor's (claude-opus-5-5), so the judge does not share its blind spots
# or favour its own output.
JUDGE_MODEL = "claude-sonnet-5-5"

DEFAULT_EXTRACTIONS_DIR = Path("data/extractions")
DEFAULT_JUDGEMENTS_DIR = Path("data/judgements")

CheckVerdict = Literal["supported", "unsupported", "not_applicable"]
JUDGED_FIELDS = ("announced_date", "effective_date", "people", "summary", "impact")


class FieldCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: CheckVerdict = Field(
        description="supported: the evidence quotes back the value; unsupported: they do not, or contradict it; "
        "not_applicable: the value is null or empty and the document gives nothing for it."
    )
    note: str = Field(description="One short sentence: what backs the value, or what is wrong or missing.")


class EventVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_index: int = Field(description="Position of the event in the extraction, starting at 0.")
    is_risk_event: bool = Field(
        description="True if the event has a negative impact on the business or its ability to serve customers."
    )
    event_type_correct: bool = Field(description="True if the event_type code is the best fit among the codes.")
    suggested_event_type: EventType | None = Field(
        default=None, description="The better code when event_type_correct is false; otherwise null."
    )
    announced_date: FieldCheck
    effective_date: FieldCheck
    people: FieldCheck
    summary: FieldCheck
    impact: FieldCheck
    reasoning: str = Field(description="Two or three sentences explaining the verdicts.")


class MissedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: EventType
    description: str = Field(description="One sentence on the risk event the extraction left out.")
    evidence: list[str] = Field(description="Verbatim quotes from the document showing the event.")


class JudgeResult(BaseModel):
    """What the judge returns for one filing."""

    model_config = ConfigDict(extra="forbid")

    events: list[EventVerdict] = Field(description="One verdict per extracted event, in order.")
    missed_events: list[MissedEvent] = Field(description="Risk events the extraction missed; empty if none.")


def event_passes(verdict: EventVerdict) -> bool:
    """The pass rule: a real risk event, the right code, and no claim the quotes fail to back."""
    checks = (getattr(verdict, name) for name in JUDGED_FIELDS)
    return verdict.is_risk_event and verdict.event_type_correct and all(c.verdict != "unsupported" for c in checks)


class FilingJudgement(BaseModel):
    """A stored judgement of one filing's extraction."""

    # Computed fields are written out for readers of the JSON; on reload they are recomputed, so ignore them.
    model_config = ConfigDict(extra="ignore")

    accession_number: str
    ticker: str | None
    filing_date: str
    result: JudgeResult
    run: RunInfo

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed_events(self) -> list[int]:
        return [v.event_index for v in self.result.events if event_passes(v)]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def filing_passed(self) -> bool:
        """Every event passes and nothing was missed."""
        return len(self.passed_events) == len(self.result.events) and not self.result.missed_events


# ------------------------------------------------------------------- prompting


def field_definition_lines() -> list[str]:
    """What each extracted field means, from the schema, so the judge applies the extractor's definitions."""
    lines = [f"- {name}: {info.description}" for name, info in Event.model_fields.items() if info.description]
    lines.append(f"- people[].role: {Person.model_fields['role'].description}")
    return lines


def build_judge_system_prompt() -> str:
    lines = [
        "You review risk events extracted from the primary document of a US SEC Form 8-K filing.",
        RISK_SCOPE,
        "",
        "For each extracted event, in order:",
        "- is_risk_event and event_type_correct: judge against the document and the code definitions below.",
        "- announced_date, effective_date, people, summary, impact: judge each against the event's evidence quotes "
        "ONLY. If the quotes do not back a value, mark it unsupported, even if the document elsewhere does. Check "
        "names, titles, dates and amounts exactly.",
        "Then list in missed_events any risk event in the document that the extraction left out, judged by the "
        "same definition of a risk event and the item notes below. Do not list an event that is already "
        "extracted, even under a different code.",
        "Judge each field by its definition below, not by the everyday meaning of its name.",
        "Be strict and specific. Do not reward length.",
        "",
        "Field definitions (what the extractor was asked to produce):",
        *field_definition_lines(),
        "",
        "Event types (code: definition):",
        *event_type_lines(),
        "",
        "Form 8-K items (number | title | how often it discloses a risk event | usual codes | note):",
        *item_guidance_lines(),
    ]
    return "\n".join(lines)


def build_judge_user_message(document: PrimaryDocument, extraction: FilingExtraction) -> str:
    events = [e.model_dump(mode="json") for e in extraction.events]
    return (
        f"<document>\n{document.text}\n</document>\n\n"
        f"<extraction>\n{json.dumps({'events': events}, indent=2, ensure_ascii=False)}\n</extraction>"
    )


# --------------------------------------------------------------------- judging


def judge_filing(
    document: PrimaryDocument,
    extraction: FilingExtraction,
    client: anthropic.Anthropic,
    *,
    model: str = JUDGE_MODEL,
    effort: Effort = DEFAULT_EFFORT,
    system_prompt: str | None = None,
) -> FilingJudgement:
    response = client.beta.messages.parse(
        model=model,
        max_tokens=MAX_TOKENS,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        output_config={"effort": effort},
        system=[
            {
                "type": "text",
                "text": system_prompt or build_judge_system_prompt(),
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": build_judge_user_message(document, extraction)}],
        output_format=JudgeResult,
    )
    accession = extraction.accession_number
    if response.stop_reason in ("refusal", "max_tokens") or response.parsed_output is None:
        raise ExtractionError(f"{accession}: judge gave no usable result (stop_reason={response.stop_reason})")
    result = response.parsed_output
    indices = [v.event_index for v in result.events]
    if indices != list(range(len(extraction.events))):
        raise ExtractionError(f"{accession}: judge returned verdicts for events {indices}, expected one per event")
    usage = response.usage
    return FilingJudgement(
        accession_number=accession,
        ticker=extraction.company.ticker,
        filing_date=extraction.filing_date.isoformat(),
        result=result,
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


def iter_judgeable(
    filings_dir: Path, extractions_dir: Path, tickers: list[str]
) -> Iterator[tuple[PrimaryDocument, FilingExtraction]]:
    """Filings that have a stored extraction, with their documents."""
    for filing_dir in iter_filing_dirs(filings_dir, tickers):
        document = load_primary_document(filing_dir)
        path = output_path(document.metadata, extractions_dir)
        if path.exists():
            yield document, FilingExtraction.model_validate_json(path.read_text(encoding="utf-8"))


def summarize(judgements: list[FilingJudgement]) -> str:
    events = [v for j in judgements for v in j.result.events]
    passed = sum(event_passes(v) for v in events)
    failures: Counter[str] = Counter()
    for v in events:
        if not v.is_risk_event:
            failures["not a risk event"] += 1
        if not v.event_type_correct:
            failures["wrong event type"] += 1
        for name in JUDGED_FIELDS:
            if getattr(v, name).verdict == "unsupported":
                failures[f"{name} unsupported"] += 1
    missed = sum(len(j.result.missed_events) for j in judgements)
    lines = [
        f"Filings judged: {len(judgements)}, fully passed: {sum(j.filing_passed for j in judgements)}",
        f"Events: {len(events)}, passed: {passed}" + (f" ({passed / len(events):.0%})" if events else ""),
        f"Missed risk events: {missed}",
    ]
    lines += [f"  {reason}: {n}" for reason, n in failures.most_common()]
    return "\n".join(lines)


def main(argv: list[str] | None = None, client: anthropic.Anthropic | None = None) -> int:
    parser = argparse.ArgumentParser(description="Judge stored extractions against their filings.")
    parser.add_argument("--filings-dir", type=Path, default=DEFAULT_FILINGS_DIR)
    parser.add_argument("--extractions-dir", type=Path, default=DEFAULT_EXTRACTIONS_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_JUDGEMENTS_DIR)
    parser.add_argument("--ticker", action="append", default=[])
    parser.add_argument("--model", default=JUDGE_MODEL, help=f"judge model (default {JUDGE_MODEL})")
    parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default=DEFAULT_EFFORT)
    parser.add_argument("--force", action="store_true", help="re-judge filings that already have a judgement")
    args = parser.parse_args(argv)

    if client is None:  # pragma: no cover - real client only outside tests
        from dotenv import load_dotenv

        load_dotenv()
        client = anthropic.Anthropic()

    system_prompt = build_judge_system_prompt()
    judgements: list[FilingJudgement] = []
    failed = 0
    cost = 0.0
    for document, extraction in iter_judgeable(args.filings_dir, args.extractions_dir, args.ticker):
        dest = output_path(document.metadata, args.output_dir)
        if dest.exists() and not args.force:
            stored = FilingJudgement.model_validate_json(dest.read_text(encoding="utf-8"))
            if stored.run.model == args.model:
                judgements.append(stored)
                continue
        label = f"{extraction.company.ticker} {extraction.filing_date}"
        try:
            judgement = judge_filing(
                document, extraction, client, model=args.model, effort=args.effort, system_prompt=system_prompt
            )
        except (ExtractionError, anthropic.APIError) as e:
            failed += 1
            print(f"FAILED  {label}: {e}", file=sys.stderr)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(judgement.model_dump_json(indent=2), encoding="utf-8")
        judgements.append(judgement)
        cost += estimated_cost(judgement.run)
        status = "pass" if judgement.filing_passed else "FAIL"
        print(f"{status}  {label}: {len(judgement.passed_events)}/{len(judgement.result.events)} events passed, "
              f"{len(judgement.result.missed_events)} missed")  # fmt: skip
    print("\n" + summarize(judgements))
    print(f"{failed} failed, estimated cost of new judgements ${cost:.2f}")
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
