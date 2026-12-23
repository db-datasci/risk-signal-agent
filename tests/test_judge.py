from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import pytest
from test_extract import EVENT, FakeClient, make_filing
from test_extract import response as extraction_response

from risk_signal_agent import extract, judge
from risk_signal_agent.taxonomy import EventType

OK = {"verdict": "supported", "note": "quoted"}


def verdict(index: int = 0, **overrides: Any) -> dict[str, Any]:
    return {
        "event_index": index,
        "is_risk_event": True,
        "event_type_correct": True,
        "suggested_event_type": None,
        "announced_date": OK,
        "effective_date": OK,
        "people": OK,
        "summary": OK,
        "impact": OK,
        "reasoning": "Fine.",
        **overrides,
    }


def judge_response(events=(), missed=(), stop_reason="end_turn", parsed=True, model="claude-sonnet-5-5"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        parsed_output=judge.JudgeResult.model_validate({"events": list(events), "missed_events": list(missed)})
        if parsed
        else None,
        model=model,
        _request_id="req_judge",
        usage=SimpleNamespace(
            input_tokens=2000, output_tokens=800, cache_creation_input_tokens=0, cache_read_input_tokens=None
        ),
    )  # fmt: skip


def extracted(tmp_path: Path, events=(EVENT,)):
    doc = extract.load_primary_document(make_filing(tmp_path / "filings"))
    record = extract.extract_filing(doc, FakeClient(extraction_response(events=events)))
    return doc, record


class TestPassRule:
    def test_clean_event_passes(self):
        assert judge.event_passes(judge.EventVerdict.model_validate(verdict()))

    @pytest.mark.parametrize(
        "overrides",
        [
            {"is_risk_event": False},
            {"event_type_correct": False, "suggested_event_type": "operational.restructuring"},
            {"people": {"verdict": "unsupported", "note": "title not quoted"}},
            {"effective_date": {"verdict": "unsupported", "note": "wrong date"}},
        ],
    )
    def test_any_failed_check_fails(self, overrides):
        assert not judge.event_passes(judge.EventVerdict.model_validate(verdict(**overrides)))

    def test_not_applicable_is_not_a_failure(self):
        na = {"verdict": "not_applicable", "note": "no date given"}
        assert judge.event_passes(judge.EventVerdict.model_validate(verdict(announced_date=na)))


class TestPrompt:
    def test_system_prompt_has_rules_and_codes(self):
        prompt = judge.build_judge_system_prompt()
        assert "evidence quotes ONLY" in prompt
        assert all(f"- {t.value}: " in prompt for t in EventType)

    def test_user_message_has_document_and_events(self, tmp_path):
        doc, record = extracted(tmp_path)
        message = judge.build_judge_user_message(doc, record)
        assert message.startswith("<document>\nItem 5.02")
        assert '"event_type": "leadership.executive_departure"' in message
        assert "O'Boyle" in message  # written as text, not as a JSON unicode escape


class TestJudgeFiling:
    def test_stores_result_and_pass_status(self, tmp_path):
        doc, record = extracted(tmp_path)
        client = FakeClient(judge_response(events=[verdict()]))
        j = judge.judge_filing(doc, record, client, effort="medium")
        assert j.passed_events == [0] and j.filing_passed
        assert j.run.cache_read_input_tokens == 0
        call = client.calls[0]
        assert call["output_format"] is judge.JudgeResult
        assert call["output_config"] == {"effort": "medium"}
        assert call["fallbacks"] == "default"
        assert call["model"] == "claude-sonnet-5-5"  # not the extractor's model

    def test_missed_event_fails_the_filing(self, tmp_path):
        doc, record = extracted(tmp_path)
        missed = {"event_type": "operational.restructuring", "description": "Layoffs.", "evidence": ["x"]}
        j = judge.judge_filing(doc, record, FakeClient(judge_response(events=[verdict()], missed=[missed])))
        assert j.passed_events == [0] and not j.filing_passed

    def test_round_trips_with_computed_fields(self, tmp_path):
        doc, record = extracted(tmp_path)
        j = judge.judge_filing(doc, record, FakeClient(judge_response(events=[verdict(is_risk_event=False)])))
        dumped = j.model_dump_json()
        assert '"filing_passed":false' in dumped
        assert judge.FilingJudgement.model_validate_json(dumped) == j

    @pytest.mark.parametrize("kwargs", [{"stop_reason": "refusal"}, {"stop_reason": "max_tokens"}, {"parsed": False}])
    def test_unusable_responses_raise(self, tmp_path, kwargs):
        doc, record = extracted(tmp_path)
        with pytest.raises(extract.ExtractionError, match="no usable result"):
            judge.judge_filing(doc, record, FakeClient(judge_response(events=[verdict()], **kwargs)))

    @pytest.mark.parametrize("events", [[], [verdict(1)], [verdict(0), verdict(1)]])
    def test_verdicts_must_match_events_one_to_one(self, tmp_path, events):
        doc, record = extracted(tmp_path)
        with pytest.raises(extract.ExtractionError, match="expected one per event"):
            judge.judge_filing(doc, record, FakeClient(judge_response(events=events)))


def test_summarize_counts_failures():
    def stored(events, missed=()):
        return judge.FilingJudgement(
            accession_number="a",
            ticker="T",
            filing_date="2026-01-01",
            result=judge.JudgeResult.model_validate({"events": events, "missed_events": list(missed)}),
            run=extract.RunInfo(model="m", effort="high", input_tokens=1, output_tokens=1),
        )

    bad = verdict(1, event_type_correct=False, summary={"verdict": "unsupported", "note": "n"})
    missed = {"event_type": "other.other", "description": "d", "evidence": ["e"]}
    text = judge.summarize([stored([verdict(0), bad]), stored([], [missed])])
    assert "Filings judged: 2, fully passed: 0" in text
    assert "Events: 2, passed: 1 (50%)" in text
    assert "Missed risk events: 1" in text
    assert "wrong event type: 1" in text and "summary unsupported: 1" in text
    assert "Events: 0, passed: 0\n" in judge.summarize([stored([])]) + "\n"


class TestMain:
    def _setup(self, tmp_path):
        filings, extractions, out = tmp_path / "filings", tmp_path / "ex", tmp_path / "out"
        make_filing(filings, "SAM")
        make_filing(filings, "JPM", accession_number="0000019617-26-000001")  # never extracted: skipped
        args = ["--filings-dir", str(filings), "--output-dir", str(extractions), "--ticker", "SAM"]
        extract.main(args, client=FakeClient(extraction_response()))
        return ["--filings-dir", str(filings), "--extractions-dir", str(extractions), "--output-dir", str(out)], out

    def test_judges_writes_and_reuses(self, tmp_path, capsys):
        args, out = self._setup(tmp_path)
        assert judge.main(args, client=FakeClient(judge_response(events=[verdict()]))) == 0
        assert (out / "SAM" / "0001193125-25-256350.json").exists()
        text = capsys.readouterr().out
        assert "pass  SAM 2025-10-29: 1/1 events passed, 0 missed" in text
        assert "Filings judged: 1, fully passed: 1" in text

        client = FakeClient()  # already judged: read from disk, no call
        assert judge.main(args, client=client) == 0
        assert client.calls == []
        assert "Filings judged: 1" in capsys.readouterr().out

    def test_judgement_by_another_model_is_redone(self, tmp_path, capsys):
        args, _ = self._setup(tmp_path)
        judge.main(args, client=FakeClient(judge_response(events=[verdict()], model="claude-opus-5-5")))
        client = FakeClient(judge_response(events=[verdict()]))
        assert judge.main(args, client=client) == 0
        assert len(client.calls) == 1

    def test_model_option(self, tmp_path):
        args, _ = self._setup(tmp_path)
        client = FakeClient(judge_response(events=[verdict()], model="claude-fable-5-2"))
        judge.main([*args, "--model", "claude-fable-5-2"], client=client)
        assert client.calls[0]["model"] == "claude-fable-5-2"

    def test_force_and_failures(self, tmp_path, capsys):
        args, _ = self._setup(tmp_path)
        request = SimpleNamespace(method="POST", url="https://api.anthropic.com/v1/messages")
        client = FakeClient(anthropic.APIConnectionError(request=request))  # type: ignore[arg-type]
        assert judge.main([*args, "--force"], client=client) == 1
        assert "FAILED  SAM 2025-10-29" in capsys.readouterr().err

    def test_failed_filing_is_marked(self, tmp_path, capsys):
        args, _ = self._setup(tmp_path)
        judge.main(args, client=FakeClient(judge_response(events=[verdict(is_risk_event=False)])))
        assert "FAIL  SAM 2025-10-29: 0/1 events passed" in capsys.readouterr().out


class TestJudgeSharesTheExtractorsRules:
    def test_same_scope_codes_and_item_notes(self):
        extractor, reviewer = extract.build_system_prompt(), judge.build_judge_system_prompt()
        assert extract.RISK_SCOPE in extractor and extract.RISK_SCOPE in reviewer
        for line in extract.event_type_lines() + extract.item_guidance_lines():
            assert line in extractor and line in reviewer
        assert "A voluntary transfer of listing is not a risk." in reviewer

    def test_gets_the_field_definitions(self):
        prompt = judge.build_judge_system_prompt()
        assert "- announced_date: When the company announced or learned of the event" in prompt
        assert "- people[].role: departing:" in prompt
        assert "not by the everyday meaning of its name" in prompt
