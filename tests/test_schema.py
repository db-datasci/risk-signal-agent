from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from risk_signal_agent.schema import (
    Company,
    Event,
    EventCategory,
    EventType,
    ExtractionResult,
    FilingExtraction,
)

EVENT = {
    "event_type": "leadership.executive_departure",
    "reported_as": "stepping down",
    "item": "5.02",
    "announced_date": "2025-10-29",
    "effective_date": "2025-11-07",
    "people": [{"name": "Carolyn L. O'Boyle", "titles": ["Chief People Officer"], "role": "departing"}],
    "summary": "Chief People Officer Carolyn L. O'Boyle is stepping down, effective November 7, 2025.",
    "impact": "The company loses its head of people and culture after more than five years.",
    "evidence": [
        "On October 23, 2025, Carolyn L. O'Boyle informed the Company that she will be stepping down after more "
        "than five years as the Company's Chief People Officer.",
        "Ms. O'Boyle will remain at the Company until November 7, 2025.",
    ],
}


class TestEventType:
    def test_every_code_belongs_to_a_known_category(self):
        for event_type in EventType:
            assert isinstance(event_type.category, EventCategory)
            assert event_type.subtype

    def test_every_category_has_a_code(self):
        assert {t.category for t in EventType} == set(EventCategory)

    def test_category_and_subtype_split(self):
        assert EventType.RANSOMWARE.category is EventCategory.CYBERSECURITY
        assert EventType.RANSOMWARE.subtype == "ransomware"

    def test_codes_are_unique(self):
        values = [t.value for t in EventType]
        assert len(values) == len(set(values))


class TestEvent:
    def test_parses_model_output(self):
        event = Event.model_validate(EVENT)
        assert event.event_type is EventType.EXECUTIVE_DEPARTURE
        assert event.announced_date == date(2025, 10, 29)
        assert event.effective_date == date(2025, 11, 7)
        assert event.people[0].role == "departing"

    def test_dates_serialise_as_iso_8601(self):
        dumped = Event.model_validate(EVENT).model_dump(mode="json")
        assert (dumped["announced_date"], dumped["effective_date"]) == ("2025-10-29", "2025-11-07")

    def test_optional_fields_default(self):
        event = Event.model_validate(
            {"event_type": "other.other", "reported_as": "x", "summary": "y", "impact": "i", "evidence": ["z"]}
        )
        assert (event.item, event.announced_date, event.effective_date, event.people) == (None, None, None, [])

    @pytest.mark.parametrize("evidence", [[], None])
    def test_requires_at_least_one_quote(self, evidence):
        payload = {**EVENT, "evidence": evidence}
        if evidence is None:
            del payload["evidence"]
        with pytest.raises(ValidationError):
            Event.model_validate(payload)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("event_type", "cyber attack"),  # free text is not a taxonomy code
            ("announced_date", "29 October 2025"),  # not ISO 8601
            ("effective_date", "11/07/2025"),  # not ISO 8601
            ("people", [{"name": "A", "role": "fired"}]),  # unknown role
        ],
    )
    def test_rejects_non_standard_values(self, field, value):
        with pytest.raises(ValidationError):
            Event.model_validate({**EVENT, field: value})

    def test_rejects_unknown_fields(self):
        with pytest.raises(ValidationError):
            Event.model_validate({**EVENT, "company": "Boston Beer"})


class TestExtractionResult:
    def test_json_schema_has_no_company_field(self):
        # The company comes from SEC metadata, so the model is never asked for it.
        schema = ExtractionResult.model_json_schema()
        models = [schema, *schema["$defs"].values()]
        assert not any("company" in m.get("properties", {}) for m in models)

    def test_no_risk_events_is_a_valid_result(self):
        assert ExtractionResult.model_validate({"events": []}).events == []

    @pytest.mark.parametrize("field", ["impact", "summary"])
    def test_requires_impact_and_summary(self, field):
        payload = {k: v for k, v in EVENT.items() if k != field}
        with pytest.raises(ValidationError):
            Event.model_validate(payload)

    def test_json_schema_lists_taxonomy_codes(self):
        schema = ExtractionResult.model_json_schema()
        assert set(schema["$defs"]["EventType"]["enum"]) == {t.value for t in EventType}


class TestFilingExtraction:
    def test_round_trips(self):
        record = FilingExtraction(
            company=Company(cik="949870", name="BOSTON BEER CO INC", ticker="SAM"),
            accession_number="0001193125-25-250000",
            filing_date=date(2025, 10, 29),
            form="8-K",
            items=["5.02"],
            primary_document="sam-20251029.htm",
            events=[Event.model_validate(EVENT)],
        )
        assert FilingExtraction.model_validate_json(record.model_dump_json()) == record
