from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import pytest

from risk_signal_agent import extract
from risk_signal_agent.schema import Event, ExtractionResult, FilingExtraction, RunInfo
from risk_signal_agent.taxonomy import EventType

HTML = """<?xml version='1.0' encoding='ASCII'?>
<html><body>
<div style="display:none"><ix:header><ix:hidden>dei:EntityRegistrantName HIDDEN XBRL</ix:hidden></ix:header></div>
<script>var x = 1;</script><style>p {}</style>
<p>Item 5.02 Departure of Directors or Certain Officers.</p>
<p>On October 23, 2025, Carolyn L. O&#8217;Boyle informed the Company that she will be
   stepping down as the Company&#8217;s Chief People Officer.</p>
<table><tr><td>Name:</td><td>C. James Koch</td></tr></table>
<p>Ms. O&#8217;Boyle will remain at the Company until November 7, 2025.</p>
</body></html>
"""

METADATA = {
    "cik": "949870",
    "company": "BOSTON BEER CO INC",
    "ticker": "SAM",
    "form": "8-K",
    "accession_number": "0001193125-25-256350",
    "filing_date": "2025-10-29",
    "items": ["5.02"],
    "primary_document": "sam-20251023.htm",
}

EVENT = {
    "event_type": "leadership.executive_departure",
    "reported_as": "stepping down",
    "item": "5.02",
    "announced_date": "2025-10-23",
    "effective_date": "2025-11-07",
    "people": [{"name": "Carolyn L. O'Boyle", "titles": ["Chief People Officer"], "role": "departing"}],
    "summary": "The Chief People Officer is stepping down.",
    "impact": "The company loses its head of people.",
    "evidence": [
        # Straight apostrophes and different spacing than the source: still a faithful copy.
        "Carolyn L. O'Boyle informed the Company that she will be stepping down",
        "Ms. O’Boyle will remain at the Company until November 7, 2025.",
    ],
}


def make_filing(root: Path, ticker: str = "SAM", **overrides: Any) -> Path:
    meta = {**METADATA, "ticker": ticker, **overrides}
    d = root / ticker / "8-K" / "2025" / f"{meta['filing_date']}_{meta['accession_number']}"
    d.mkdir(parents=True)
    (d / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (d / meta["primary_document"]).write_text(HTML, encoding="utf-8")
    (d / "exhibit99.htm").write_text("<p>EXHIBIT TEXT that must never be read</p>", encoding="utf-8")
    return d


def response(events=(EVENT,), stop_reason="end_turn", parsed=True, model="claude-opus-5-5"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=None,
        parsed_output=ExtractionResult.model_validate({"events": list(events)}) if parsed else None,
        model=model,
        _request_id="req_test",
        usage=SimpleNamespace(
            input_tokens=1000, output_tokens=500, cache_creation_input_tokens=None, cache_read_input_tokens=6000
        ),
    )


class FakeClient:
    def __init__(self, *responses: Any):
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


# ---------------------------------------------------------------- documents


class TestHtmlToText:
    def test_drops_hidden_xbrl_scripts_and_styles(self):
        text = extract.html_to_text(HTML)
        assert "HIDDEN XBRL" not in text
        assert "var x" not in text
        assert "p {}" not in text

    def test_one_block_per_line_with_entities_decoded(self):
        lines = extract.html_to_text(HTML).splitlines()
        assert lines[0] == "Item 5.02 Departure of Directors or Certain Officers."
        assert lines[1].startswith("On October 23, 2025, Carolyn L. O’Boyle informed")
        assert "Name: C. James Koch" in lines

    def test_unbalanced_skip_tags_do_not_go_negative(self):
        assert extract.html_to_text("</script><p>kept</p>") == "kept"


class TestLoading:
    def test_reads_only_the_primary_document(self, tmp_path):
        doc = extract.load_primary_document(make_filing(tmp_path))
        assert doc.metadata["accession_number"] == METADATA["accession_number"]
        assert "stepping down" in doc.text
        assert "EXHIBIT TEXT" not in doc.text

    def test_iter_filing_dirs_filters_by_ticker(self, tmp_path):
        make_filing(tmp_path, "SAM")
        make_filing(tmp_path, "JPM", accession_number="0000019617-26-000001")
        assert [d.parts[-4] for d in extract.iter_filing_dirs(tmp_path)] == ["JPM", "SAM"]
        assert [d.parts[-4] for d in extract.iter_filing_dirs(tmp_path, ["sam"])] == ["SAM"]


# ---------------------------------------------------------- evidence check


class TestEvidence:
    def test_normalize_folds_quotes_dashes_and_spacing(self):
        assert extract.normalize_for_match("O’Boyle “X” – a  b\n c") == 'O\'Boyle "X" - a b c'

    def test_faithful_quotes_are_not_flagged(self):
        events = [Event.model_validate(EVENT)]
        assert extract.evidence_flags(events, extract.html_to_text(HTML)) == []

    def test_invented_quote_is_flagged(self):
        events = [Event.model_validate({**EVENT, "evidence": ["She was fired for cause."]})]
        flags = extract.evidence_flags(events, extract.html_to_text(HTML))
        assert [(f.event_index, f.code) for f in flags] == [(0, "evidence_not_found")]
        assert "fired for cause" in flags[0].message


# ----------------------------------------------------------------- prompting


class TestPrompt:
    def test_system_prompt_lists_every_code_and_item(self):
        prompt = extract.build_system_prompt()
        assert all(f"- {t.value}: " in prompt for t in EventType)
        assert "- 1.05 | Material Cybersecurity Incidents | risk | cybersecurity.ransomware" in prompt
        assert "- 9.01 | Financial Statements and Exhibits | never | - | " in prompt
        assert "negative impact on the business" in prompt

    def test_system_prompt_is_stable_for_caching(self):
        assert extract.build_system_prompt() == extract.build_system_prompt()

    def test_user_message_carries_filing_identity_and_text(self, tmp_path):
        message = extract.build_user_message(extract.load_primary_document(make_filing(tmp_path)))
        assert message.startswith("Company: BOSTON BEER CO INC (CIK 949870)\nForm: 8-K, filed 2025-10-29\n")
        assert "Items listed for this filing: 5.02" in message
        assert "<document>\nItem 5.02" in message

    def test_user_message_without_items(self, tmp_path):
        doc = extract.load_primary_document(make_filing(tmp_path, items=[]))
        assert "Items listed for this filing: none" in extract.build_user_message(doc)


# ---------------------------------------------------------------- extraction


class TestExtractFiling:
    def test_builds_a_checked_record(self, tmp_path):
        client = FakeClient(response())
        record = extract.extract_filing(extract.load_primary_document(make_filing(tmp_path)), client)
        assert record.company.name == "BOSTON BEER CO INC"
        assert record.events[0].event_type is EventType.EXECUTIVE_DEPARTURE
        assert record.flags == []
        assert record.run == RunInfo(
            model="claude-opus-5-5",
            effort="high",
            request_id="req_test",
            input_tokens=1000,
            output_tokens=500,
            cache_creation_input_tokens=0,
            cache_read_input_tokens=6000,
        )

    def test_request_shape(self, tmp_path):
        client = FakeClient(response())
        extract.extract_filing(extract.load_primary_document(make_filing(tmp_path)), client, effort="low")
        call = client.calls[0]
        assert call["model"] == "claude-opus-5-5"
        assert call["output_format"] is ExtractionResult
        assert call["output_config"] == {"effort": "low"}
        assert call["fallbacks"] == "default"
        assert call["betas"] == ["server-side-fallback-2026-07-01"]
        assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert "EXHIBIT TEXT" not in call["messages"][0]["content"]

    def test_flags_from_items_and_evidence_are_combined(self, tmp_path):
        bad = {**EVENT, "item": "1.05", "evidence": ["not in the filing"]}
        record = extract.extract_filing(
            extract.load_primary_document(make_filing(tmp_path)), FakeClient(response(events=[bad]))
        )
        assert sorted(f.code for f in record.flags) == [
            "evidence_not_found",
            "item_not_in_filing",
            "item_type_mismatch",
        ]

    def test_evidence_flags_survive_a_reload(self, tmp_path):
        bad = {**EVENT, "evidence": ["not in the filing"]}
        record = extract.extract_filing(
            extract.load_primary_document(make_filing(tmp_path)), FakeClient(response(events=[bad]))
        )
        reloaded = FilingExtraction.model_validate_json(record.model_dump_json())
        assert [f.code for f in reloaded.flags] == ["evidence_not_found"]

    def test_records_the_fallback_model_that_served(self, tmp_path):
        client = FakeClient(response(model="claude-opus-4-8"))
        record = extract.extract_filing(extract.load_primary_document(make_filing(tmp_path)), client)
        assert record.run is not None and record.run.model == "claude-opus-4-8"

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"stop_reason": "refusal"}, "declined"),
            ({"stop_reason": "max_tokens"}, "max_tokens"),
            ({"parsed": False}, "no structured output"),
        ],
    )
    def test_unusable_responses_raise(self, tmp_path, kwargs, match):
        doc = extract.load_primary_document(make_filing(tmp_path))
        with pytest.raises(extract.ExtractionError, match=match):
            extract.extract_filing(doc, FakeClient(response(**kwargs)))


def test_estimated_cost():
    run = RunInfo(
        model="m",
        effort="high",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_creation_input_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
    )
    assert extract.estimated_cost(run) == pytest.approx(4 + 20 + 5 + 0.2)  # unknown model: Opus 5.5 prices
    sonnet = run.model_copy(update={"model": "claude-sonnet-5-5"})
    assert extract.estimated_cost(sonnet) == pytest.approx(2 + 10 + 2.5 + 0.1)


# ----------------------------------------------------------------------- CLI


class TestMain:
    def test_extracts_writes_and_skips_done(self, tmp_path, capsys):
        filings, out = tmp_path / "filings", tmp_path / "out"
        make_filing(filings)
        assert (
            extract.main(["--filings-dir", str(filings), "--output-dir", str(out)], client=FakeClient(response())) == 0
        )
        written = out / "SAM" / "0001193125-25-256350.json"
        assert FilingExtraction.model_validate_json(written.read_text()).events[0].item is not None
        assert "leadership.executive_departure" in capsys.readouterr().out

        client = FakeClient()  # would fail if called: the filing is already done
        assert extract.main(["--filings-dir", str(filings), "--output-dir", str(out)], client=client) == 0
        assert client.calls == []

    def test_force_limit_and_filing_options(self, tmp_path, capsys):
        filings, out = tmp_path / "filings", tmp_path / "out"
        a = make_filing(filings, "SAM")
        make_filing(filings, "JPM", accession_number="0000019617-26-000001")
        client = FakeClient(response(events=[]))
        args = ["--filings-dir", str(filings), "--output-dir", str(out), "--limit", "1", "--effort", "medium"]
        assert extract.main(args, client=client) == 0
        assert len(client.calls) == 1 and client.calls[0]["output_config"] == {"effort": "medium"}
        assert "no risk events" in capsys.readouterr().out

        client = FakeClient(response(events=[]))
        assert extract.main(["--filing", str(a), "--output-dir", str(out), "--force"], client=client) == 0
        assert len(client.calls) == 1

    def test_failures_are_reported_and_set_exit_code(self, tmp_path, capsys):
        filings, out = tmp_path / "filings", tmp_path / "out"
        make_filing(filings, "SAM")
        make_filing(filings, "JPM", accession_number="0000019617-26-000001")
        request = SimpleNamespace(method="POST", url="https://api.anthropic.com/v1/messages")
        error = anthropic.APIConnectionError(request=request)  # type: ignore[arg-type]
        client = FakeClient(error, response(stop_reason="refusal"))
        assert extract.main(["--filings-dir", str(filings), "--output-dir", str(out)], client=client) == 1
        captured = capsys.readouterr()
        assert captured.err.count("FAILED") == 2
        assert "0 extracted, 2 failed" in captured.out
        assert not out.exists()

    def test_flag_count_is_shown(self, tmp_path, capsys):
        filings, out = tmp_path / "filings", tmp_path / "out"
        make_filing(filings)
        bad = {**EVENT, "evidence": ["not in the filing"]}
        extract.main(["--filings-dir", str(filings), "--output-dir", str(out)], client=FakeClient(response([bad])))
        assert "1 flag(s)" in capsys.readouterr().out


class TestRules:
    def test_planned_successions_are_out_of_scope(self):
        assert "planned successions" in extract.RISK_SCOPE
        assert "outside a planned succession" in extract.build_system_prompt()

    def test_one_event_per_risk(self):
        prompt = extract.build_system_prompt()
        assert "One event per risk." in prompt
        assert "a restructuring (2.05) and the impairment it triggers (2.06)" in prompt
