"""Draft schema for structured extraction of risk events from 8-K filings.

Scope: **risk events only**, meaning any event with a negative impact on the business
itself or on its ability to serve its customers. Routine disclosures (earnings in line
with plan, ordinary debt issuance, by-law updates, appointments that fill no gap) are
not events; a filing with none returns an empty ``events`` list.

Extraction reads only the primary 8-K document of a filing (``metadata.json`` ->
``primary_document``), never its exhibits.

Standardisation is built into the schema rather than done afterwards:

- **Event type**: the model picks one code from a fixed two-level taxonomy
  (``taxonomy.EventType``, written ``"<category>.<subtype>"``). Filer wording such as
  "ransomware attack" or "cyber event" therefore always lands on the same code;
  the wording itself is kept in ``Event.reported_as``. The taxonomy is a maintained
  standard: the model cannot add codes. New codes come from reviewing ``other.other``
  events and are added in ``taxonomy.py``, in a reviewed change.
- **Item**: one of the official Form 8-K items (``taxonomy.ItemNumber``).
- **Company**: never extracted by the model. It comes from the SEC's own filer
  record (CIK + conformed name in ``metadata.json``), so one company has one name.
- **Dates**: ``datetime.date``, serialised as ISO 8601 (``YYYY-MM-DD``). Each event
  keeps both the date it was announced and the date it takes effect.

``Event.evidence`` holds verbatim quotes from the filing. An LLM judge uses them to
verify each extracted field against the source, so every claim in an event must be
backed by a quote.

Only ``ExtractionResult`` is sent to the model as the output schema; the filing
fields of ``FilingExtraction`` are filled from metadata.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from risk_signal_agent.taxonomy import ITEMS, EventType, ItemNumber, expected_event_types

PersonRole = Literal["departing", "appointed", "implicated", "other"]


class Person(BaseModel):
    """An individual named as involved in an event (not the filing's signatory)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Full name as written in the filing, e.g. 'Carolyn L. O'Boyle'.")
    titles: list[str] = Field(
        default_factory=list,
        description="Full titles relevant to the event, unabbreviated, e.g. 'Chief People Officer'.",
    )
    role: PersonRole = Field(
        description="departing: leaves a role; appointed: steps in, e.g. as an interim replacement; "
        "implicated: named in the wrongdoing, dispute or failure; other: mentioned for another reason."
    )


class Event(BaseModel):
    """One risk event disclosed in the 8-K. A filing can disclose several, or none."""

    model_config = ConfigDict(extra="forbid")

    event_type: EventType = Field(description="The closest taxonomy code. Use other.other only if none fits.")
    reported_as: str = Field(description="The filer's own short name for the event, e.g. 'ransomware attack'.")
    item: ItemNumber | None = Field(
        default=None, description="The Form 8-K item the event is disclosed under, e.g. '5.02'; null if unclear."
    )
    announced_date: date | None = Field(
        default=None,
        description="When the company announced or learned of the event, as YYYY-MM-DD; null if not stated.",
    )
    effective_date: date | None = Field(
        default=None,
        description="When the event happened or takes effect, as YYYY-MM-DD; null if not stated.",
    )
    people: list[Person] = Field(
        default_factory=list, description="Every individual involved in the event; empty if none is named."
    )
    summary: str = Field(
        description="One to three sentences with the facts that matter: what happened, to whom, when, and any "
        "amounts. Every fact in it must appear in the evidence quotes. No boilerplate."
    )
    impact: str = Field(
        description="One sentence on the negative impact on the business or its ability to serve customers. Every "
        "fact in it must appear in the evidence quotes; it may draw a direct inference from them."
    )
    evidence: list[str] = Field(
        min_length=1,
        description="Verbatim quotes copied exactly from the filing, character for character, that back every "
        "claim above: the event type, both dates, each person and title, the summary and the impact. Each quote "
        "is one sentence or a shorter span; no paraphrase, no ellipses.",
    )


class ExtractionResult(BaseModel):
    """What the model returns for one primary 8-K document."""

    model_config = ConfigDict(extra="forbid")

    events: list[Event] = Field(
        description="Every risk event disclosed: anything with a negative impact on the business or its ability "
        "to serve customers. Empty if there is none. Routine disclosures, Item 9.01 (exhibit lists) and "
        "signatures are not events."
    )


class Company(BaseModel):
    """The filer, as the SEC records it. Filled from metadata, never by the model."""

    model_config = ConfigDict(extra="forbid")

    cik: str
    name: str
    ticker: str | None = None


FlagCode = Literal["item_type_mismatch", "event_under_non_event_item", "item_not_in_filing", "evidence_not_found"]
# Item flags are derived from the record alone and recomputed on every validation. Evidence flags need the
# source document, so they are set when the record is created and kept as they are.
ITEM_FLAG_CODES = frozenset({"item_type_mismatch", "event_under_non_event_item", "item_not_in_filing"})


class Flag(BaseModel):
    """A consistency problem found in a stored extraction. Flags mark events for review; they never reject them."""

    model_config = ConfigDict(extra="forbid")

    event_index: int = Field(description="Position of the flagged event in FilingExtraction.events.")
    code: FlagCode = Field(
        description="item_type_mismatch: the event type is not one the item allows; event_under_non_event_item: "
        "the event is attributed to an item that never discloses events (9.01); item_not_in_filing: the event's "
        "item is not among the filing's items; evidence_not_found: an evidence quote does not appear in the "
        "primary document."
    )
    message: str = Field(description="What was found, in plain words.")


def item_flags(events: list[Event], filing_items: list[str]) -> list[Flag]:
    """Check each event's type and item against the Form 8-K item rules in ``taxonomy``."""
    flags = []
    for i, event in enumerate(events):
        if event.item is None:
            continue
        number = event.item.value
        if number not in filing_items:
            flags.append(
                Flag(
                    event_index=i,
                    code="item_not_in_filing",
                    message=f"Item {number} is not among the filing's items ({', '.join(filing_items) or 'none'}).",
                )
            )
        expected = expected_event_types(event.item)
        if expected is None or event.event_type in expected:
            continue
        if not expected:
            flags.append(
                Flag(
                    event_index=i,
                    code="event_under_non_event_item",
                    message=f"Item {number} ({ITEMS[event.item].title}) never discloses an event.",
                )
            )
        else:
            allowed = ", ".join(sorted(t.value for t in expected))
            flags.append(
                Flag(
                    event_index=i,
                    code="item_type_mismatch",
                    message=f"{event.event_type.value} under Item {number} ({ITEMS[event.item].title}); "
                    f"expected {allowed}.",
                )
            )
    return flags


class RunInfo(BaseModel):
    """How a stored result was produced, for cost tracking and evals."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(description="The model that served the request (a fallback model if one took over).")
    effort: str
    request_id: str | None = None
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


class FilingExtraction(BaseModel):
    """A stored result: filing identity from metadata, the extracted events, and consistency flags."""

    model_config = ConfigDict(extra="forbid")

    company: Company
    accession_number: str
    filing_date: date
    form: str
    items: list[str]
    primary_document: str
    events: list[Event]
    flags: list[Flag] = Field(
        default_factory=list,
        description="Item flags are recomputed on every validation from events and items; evidence_not_found "
        "flags are set at extraction, when the source text is at hand, and kept.",
    )
    run: RunInfo | None = Field(default=None, description="How the result was produced; null for hand-made records.")

    @model_validator(mode="after")
    def _compute_flags(self) -> FilingExtraction:
        kept = [f for f in self.flags if f.code not in ITEM_FLAG_CODES]
        self.flags = item_flags(self.events, self.items) + kept
        return self
