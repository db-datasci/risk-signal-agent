from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from risk_signal_agent.schema import Company, Event, ExtractionResult, FilingExtraction
from risk_signal_agent.taxonomy import EventType, ItemNumber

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


class TestEvent:
    def test_parses_model_output(self):
        event = Event.model_validate(EVENT)
        assert event.event_type is EventType.EXECUTIVE_DEPARTURE
        assert event.announced_date == date(2025, 10, 29)
        assert event.effective_date == date(2025, 11, 7)
        assert event.people[0].role == "departing"
        assert event.item is ItemNumber.ITEM_5_02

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
            ("item", "5.10"),  # not a Form 8-K item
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


def _filing(events, items=("5.02",)):
    return FilingExtraction(
        company=Company(cik="1", name="TEST CO"),
        accession_number="0000000001-26-000001",
        filing_date=date(2026, 1, 2),
        form="8-K",
        items=list(items),
        primary_document="test.htm",
        events=[Event.model_validate({**EVENT, **e}) for e in events],
    )


class TestFlags:
    def test_consistent_events_are_not_flagged(self):
        assert _filing([{}]).flags == []

    def test_open_item_accepts_any_code(self):
        assert _filing([{"item": "8.01", "event_type": "operational.product_recall"}], items=["8.01"]).flags == []

    def test_event_without_item_is_not_checked(self):
        assert _filing([{"item": None, "event_type": "operational.bankruptcy"}]).flags == []

    def test_wrong_code_under_risk_item_is_flagged_not_rejected(self):
        filing = _filing([{}, {"item": "1.05", "event_type": "legal_regulatory.litigation"}], items=["5.02", "1.05"])
        assert [(f.event_index, f.code) for f in filing.flags] == [(1, "item_type_mismatch")]
        assert (
            "legal_regulatory.litigation under Item 1.05 (Material Cybersecurity Incidents)" in filing.flags[0].message
        )
        assert "cybersecurity.ransomware" in filing.flags[0].message
        assert len(filing.events) == 2

    def test_event_under_exhibit_list_is_flagged(self):
        filing = _filing([{"item": "9.01"}], items=["5.02", "9.01"])
        assert [f.code for f in filing.flags] == ["event_under_non_event_item"]
        assert "never discloses an event" in filing.flags[0].message

    def test_item_missing_from_filing_is_flagged(self):
        filing = _filing([{"item": "8.01"}], items=["5.02"])
        assert [f.code for f in filing.flags] == ["item_not_in_filing"]
        assert "(5.02)" in filing.flags[0].message

    def test_both_flags_on_one_event(self):
        filing = _filing([{"item": "4.02", "event_type": "leadership.executive_departure"}], items=[])
        assert [f.code for f in filing.flags] == ["item_not_in_filing", "item_type_mismatch"]
        assert "(none)" in filing.flags[0].message

    def test_flags_are_recomputed_not_trusted(self):
        filing = _filing([{}])
        stale = filing.model_dump(mode="json")
        stale["flags"] = [{"event_index": 0, "code": "item_type_mismatch", "message": "stale"}]
        assert FilingExtraction.model_validate(stale).flags == []
