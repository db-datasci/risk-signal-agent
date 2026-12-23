"""Draft schema for structured extraction of risk events from 8-K filings.

Scope: **risk events only**, meaning any event with a negative impact on the business
itself or on its ability to serve its customers. Routine disclosures (earnings in line
with plan, ordinary debt issuance, by-law updates, appointments that fill no gap) are
not events; a filing with none returns an empty ``events`` list.

Extraction reads only the primary 8-K document of a filing (``metadata.json`` ->
``primary_document``), never its exhibits.

Standardisation is built into the schema rather than done afterwards:

- **Event type**: the model picks one code from a fixed two-level taxonomy
  (``EventType``, written ``"<category>.<subtype>"``). Filer wording such as
  "ransomware attack" or "cyber event" therefore always lands on the same code;
  the wording itself is kept in ``Event.reported_as``. The taxonomy is a maintained
  standard: the model cannot add codes. New codes come from reviewing ``other.other``
  events and are added here, in a reviewed change.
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
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EventCategory(str, Enum):
    """Top level of the taxonomy."""

    LEADERSHIP = "leadership"
    CYBERSECURITY = "cybersecurity"
    FINANCIAL_REPORTING = "financial_reporting"
    LEGAL_REGULATORY = "legal_regulatory"
    FINANCIAL_DISTRESS = "financial_distress"
    CORPORATE_TRANSACTION = "corporate_transaction"
    GOVERNANCE = "governance"
    OPERATIONAL = "operational"
    OTHER = "other"


class EventType(str, Enum):
    """Leaf of the taxonomy: ``<category>.<subtype>``. Comments give the usual 8-K item."""

    # Leadership (5.02): loss of key people, unplanned or contested.
    EXECUTIVE_DEPARTURE = "leadership.executive_departure"
    DIRECTOR_DEPARTURE = "leadership.director_departure"
    # Cybersecurity (1.05, sometimes 8.01)
    RANSOMWARE = "cybersecurity.ransomware"
    DATA_BREACH = "cybersecurity.data_breach"
    UNAUTHORIZED_ACCESS = "cybersecurity.unauthorized_access"
    CYBER_SERVICE_DISRUPTION = "cybersecurity.service_disruption"
    CYBER_OTHER = "cybersecurity.other"
    # Financial reporting (2.02, 4.01, 4.02)
    RESTATEMENT = "financial_reporting.restatement"
    MATERIAL_WEAKNESS = "financial_reporting.material_weakness"
    AUDITOR_CHANGE = "financial_reporting.auditor_change"
    ADVERSE_RESULTS = "financial_reporting.adverse_results"
    GUIDANCE_CUT = "financial_reporting.guidance_cut"
    # Legal and regulatory (usually 8.01)
    LITIGATION = "legal_regulatory.litigation"
    REGULATORY_ACTION = "legal_regulatory.regulatory_action"
    INVESTIGATION = "legal_regulatory.investigation"
    SETTLEMENT = "legal_regulatory.settlement"
    # Financial distress (2.04, 3.01, 8.01)
    DEBT_DEFAULT = "financial_distress.debt_default"
    COVENANT_BREACH = "financial_distress.covenant_breach"
    CREDIT_DOWNGRADE = "financial_distress.credit_downgrade"
    GOING_CONCERN = "financial_distress.going_concern"
    DELISTING = "financial_distress.delisting"
    # Corporate transactions (1.02, 2.01)
    AGREEMENT_TERMINATION = "corporate_transaction.agreement_termination"
    FAILED_TRANSACTION = "corporate_transaction.failed_transaction"
    # Governance (3.03, 5.01, 5.07)
    CHANGE_IN_CONTROL = "governance.change_in_control"
    SHAREHOLDER_ACTIVISM = "governance.shareholder_activism"
    ADVERSE_RIGHTS_CHANGE = "governance.adverse_rights_change"
    # Operational (1.03, 2.05, 2.06, 8.01)
    RESTRUCTURING = "operational.restructuring"
    IMPAIRMENT = "operational.impairment"
    BANKRUPTCY = "operational.bankruptcy"
    SERVICE_OUTAGE = "operational.service_outage"
    SUPPLY_CHAIN_DISRUPTION = "operational.supply_chain_disruption"
    PRODUCT_RECALL = "operational.product_recall"
    CUSTOMER_LOSS = "operational.customer_loss"
    LABOR_ACTION = "operational.labor_action"
    FACILITY_INCIDENT = "operational.facility_incident"
    # A risk event the taxonomy does not cover yet: describe it in Event.reported_as.
    OTHER = "other.other"

    @property
    def category(self) -> EventCategory:
        return EventCategory(self.value.split(".", 1)[0])

    @property
    def subtype(self) -> str:
        return self.value.split(".", 1)[1]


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
    item: str | None = Field(
        default=None, description="The 8-K item the event is disclosed under, e.g. '5.02'; null if unclear."
    )
    announced_date: date | None = Field(
        default=None,
        description="When the company announced or learned of the event, as YYYY-MM-DD; null if not stated.",
    )
    effective_date: date | None = Field(
        default=None,
        description="When the event happened or takes effect, as YYYY-MM-DD; null if not stated.",
    )
    people: list[Person] = Field(default_factory=list)
    summary: str = Field(
        description="One to three sentences with the facts that matter: what happened, to whom, when, and any "
        "amounts. No boilerplate."
    )
    impact: str = Field(
        description="One sentence on the negative impact on the business or its ability to serve customers, as "
        "stated in or directly implied by the filing."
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


class FilingExtraction(BaseModel):
    """A stored result: filing identity from metadata plus the extracted events."""

    model_config = ConfigDict(extra="forbid")

    company: Company
    accession_number: str
    filing_date: date
    form: str
    items: list[str]
    primary_document: str
    events: list[Event]
