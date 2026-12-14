"""End-to-end fetch flow against recorded real SEC responses (offline)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from contracts import assert_index_contract, assert_submissions_contract, assert_tickers_contract
from replay import ReplayClient, load_expected

from risk_signal_agent import edgar

pytestmark = pytest.mark.integration


@pytest.fixture
def expected() -> dict[str, Any]:
    return load_expected()


@pytest.fixture
def replay() -> ReplayClient:
    return ReplayClient()


def run_fetch(expected: dict[str, Any], replay: ReplayClient, out: Path) -> list[edgar.Filing]:
    return edgar.fetch_filings(
        expected["company"],
        expected["form"],
        limit=expected["limit"],
        documents=expected["documents"],
        output_dir=out,
        client=replay,
    )


class TestRecordedResponsesMatchContract:
    def test_tickers(self, replay):
        assert_tickers_contract(replay.get_json(edgar.TICKERS_URL))

    def test_submissions(self, replay):
        url = next(u for u in replay.manifest if u.startswith("https://data.sec.gov/submissions/"))
        assert_submissions_contract(replay.get_json(url))

    def test_filing_indexes(self, replay):
        indexes = [u for u in replay.manifest if u.endswith("/index.json")]
        assert indexes
        for url in indexes:
            assert_index_contract(replay.get_json(url))


class TestFetchFlow:
    def test_reproduces_recorded_result(self, expected, replay, tmp_path):
        filings = run_fetch(expected, replay, tmp_path)
        got = [
            {
                "company": f.company,
                "ticker": f.ticker,
                "form": f.form,
                "accession_number": f.accession_number,
                "filing_date": f.filing_date,
                "items": f.items,
                "primary_document": f.primary_document,
                "downloaded_files": f.downloaded_files,
                "relative_dir": Path(f.local_dir).relative_to(tmp_path).as_posix(),
            }
            for f in filings
        ]
        assert got == expected["filings"]

    def test_newest_first_and_correct_form(self, expected, replay, tmp_path):
        filings = run_fetch(expected, replay, tmp_path)
        assert [f.filing_date for f in filings] == sorted((f.filing_date for f in filings), reverse=True)
        assert {f.form for f in filings} == {expected["form"]}

    def test_files_on_disk_are_real_documents(self, expected, replay, tmp_path):
        for f in run_fetch(expected, replay, tmp_path):
            folder = Path(f.local_dir)
            primary = (folder / f.primary_document).read_bytes()
            assert b"8-K" in primary.upper(), "primary document does not look like an 8-K"
            for name in f.downloaded_files:
                assert (folder / name).stat().st_size > 0
            assert not list(folder.rglob("*.part"))

    def test_metadata_describes_filing(self, expected, replay, tmp_path):
        for f in run_fetch(expected, replay, tmp_path):
            meta = json.loads(Path(f.local_dir, "metadata.json").read_text(encoding="utf-8"))
            assert meta["accession_number"] == f.accession_number
            assert meta["documents_mode"] == expected["documents"]
            assert meta["source_url"].startswith("https://www.sec.gov/Archives/edgar/data/")
            assert meta["downloaded_files"] == f.downloaded_files

    def test_rerun_downloads_nothing(self, expected, replay, tmp_path):
        run_fetch(expected, replay, tmp_path)
        replay.calls.clear()
        run_fetch(expected, replay, tmp_path)
        assert not any("/Archives/" in u for u in replay.calls)

    def test_request_count_is_small(self, expected, replay, tmp_path):
        run_fetch(expected, replay, tmp_path)
        assert replay.requests_made <= 2 + 4 * expected["limit"]

    def test_command_line(self, expected, replay, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(edgar, "EdgarClient", lambda **kw: replay)
        code = edgar.main(
            [
                expected["company"],
                "--form",
                expected["form"],
                "--limit",
                str(expected["limit"]),
                "--documents",
                expected["documents"],
                "--output-dir",
                str(tmp_path),
            ]
        )
        assert code == 0
        out = capsys.readouterr().out
        assert expected["filings"][0]["accession_number"] in out
        for f in expected["filings"]:
            assert (tmp_path / f["relative_dir"] / "metadata.json").is_file()
