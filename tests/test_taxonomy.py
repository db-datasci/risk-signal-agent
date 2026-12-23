from __future__ import annotations

import pytest

from risk_signal_agent.taxonomy import (
    EVENT_TYPE_DEFINITIONS,
    ITEMS,
    SECTIONS,
    EventCategory,
    EventType,
    ItemNumber,
    expected_event_types,
    normalize_item,
)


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

    def test_every_code_has_a_definition(self):
        assert set(EVENT_TYPE_DEFINITIONS) == set(EventType)
        assert all(d.strip() for d in EVENT_TYPE_DEFINITIONS.values())


class TestItems:
    def test_registry_covers_every_item_once(self):
        assert set(ITEMS) == set(ItemNumber)
        assert all(number is item.number for number, item in ITEMS.items())

    def test_form_8k_has_33_items_in_9_sections(self):
        assert len(ItemNumber) == 33
        assert {n.section for n in ItemNumber} == set(SECTIONS) == set(range(1, 10))

    @pytest.mark.parametrize(
        ("number", "title"),
        [
            ("1.05", "Material Cybersecurity Incidents"),
            ("4.02", "Non-Reliance on Previously Issued Financial Statements or a Related Audit Report or "
             "Completed Interim Review"),
            ("9.01", "Financial Statements and Exhibits"),
        ],
    )  # fmt: skip
    def test_official_titles(self, number, title):
        assert ITEMS[ItemNumber(number)].title == title

    def test_risk_items_name_their_event_types(self):
        for item in ITEMS.values():
            if item.relevance == "risk":
                assert item.typical_event_types, item.number
            if item.relevance in ("unlikely", "never"):
                assert not item.typical_event_types, item.number

    def test_exhibit_list_is_never_an_event(self):
        assert ITEMS[ItemNumber.ITEM_9_01].relevance == "never"

    def test_every_item_in_the_sample_data_is_known(self):
        # Items seen in the fetched filings (data/ is not in git, so listed here).
        seen = ["1.01", "1.02", "2.02", "2.03", "3.03", "5.01", "5.02", "5.03", "5.07", "7.01", "8.01", "9.01"]
        assert all(ItemNumber(n) in ITEMS for n in seen)


class TestNormalizeItem:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("5.02", ItemNumber.ITEM_5_02),
            ("Item 5.02.", ItemNumber.ITEM_5_02),
            ("  item 8.01 ", ItemNumber.ITEM_8_01),
            ("ITEM 1.5", ItemNumber.ITEM_1_05),
            ("5.2", ItemNumber.ITEM_5_02),
        ],
    )
    def test_normalises_written_forms(self, raw, expected):
        assert normalize_item(raw) is expected

    @pytest.mark.parametrize("raw", ["", "Item", "5", "Section 5.02", "5.02 Departure"])
    def test_rejects_non_items(self, raw):
        with pytest.raises(ValueError, match="Not a Form 8-K item"):
            normalize_item(raw)

    @pytest.mark.parametrize("raw", ["5.10", "10.01", "Item 6.07"])
    def test_rejects_numbers_not_on_the_form(self, raw):
        with pytest.raises(ValueError):
            normalize_item(raw)


class TestExpectedEventTypes:
    def test_risk_items_allow_only_their_codes(self):
        assert expected_event_types(ItemNumber.ITEM_1_03) == {EventType.BANKRUPTCY}
        allowed = expected_event_types(ItemNumber.ITEM_1_05)
        assert allowed is not None
        assert {t.category for t in allowed} == {EventCategory.CYBERSECURITY}

    def test_exhibit_list_allows_no_event(self):
        assert expected_event_types(ItemNumber.ITEM_9_01) == frozenset()

    @pytest.mark.parametrize("number", ["5.02", "8.01", "7.01", "2.02", "2.01"])
    def test_other_items_are_open(self, number):
        assert expected_event_types(ItemNumber(number)) is None
