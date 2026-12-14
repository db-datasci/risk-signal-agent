from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from conftest import OLDER_PAGE

from risk_signal_agent import edgar

# ------------------------------------------------------------- resolve_company


class TestResolveCompany:
    @pytest.mark.parametrize("value", [19617, "19617", "0000019617", " 19617 "])
    def test_cik_forms_need_no_lookup(self, client, value):
        assert edgar.resolve_company(value, client) == ("19617", None)
        assert client.calls == []

    @pytest.mark.parametrize("value", ["TST", "tst", " Tst "])
    def test_ticker_case_insensitive(self, client, value):
        assert edgar.resolve_company(value, client) == ("1", "TST")

    def test_dotted_ticker_maps_to_sec_dash(self, client):
        assert edgar.resolve_company("BRK.B", client) == ("1067983", "BRK-B")

    def test_unknown_ticker_raises(self, client):
        with pytest.raises(ValueError, match="Unknown ticker"):
            edgar.resolve_company("NOPE", client)

    def test_ticker_file_fetched_once(self, client):
        edgar.resolve_company("TST", client)
        edgar.resolve_company("BRK-B", client)
        assert client.calls.count(edgar.TICKERS_URL) == 1


# ---------------------------------------------------------------- iter_filings


def test_rows_transposes_columns():
    block = {"form": ["8-K", "10-K"], "filingDate": ["2026-01-02", "2026-01-01"]}
    assert list(edgar._rows(block)) == [
        {"form": "8-K", "filingDate": "2026-01-02"},
        {"form": "10-K", "filingDate": "2026-01-01"},
    ]


def test_iter_filings_follows_older_pages_lazily(client):
    it = edgar.iter_filings("1", client)
    first = next(it)
    assert first[1:] == ("TestCo", "TST")
    assert OLDER_PAGE not in client.calls
    rest = list(it)
    assert OLDER_PAGE in client.calls
    assert [r["accessionNumber"] for r, _, _ in [first, *rest]][-1] == "0000000001-24-000009"


# --------------------------------------------------------------- fetch_filings


def dates(filings):
    return [f.filing_date for f in filings]


class TestFetchFilingsSelection:
    def test_exact_form_match_excludes_amendments(self, client):
        r = edgar.fetch_filings("TST", "8-K", limit=None, output_dir=None, client=client)
        assert dates(r) == ["2026-04-01", "2025-12-01", "2024-06-01"]

    def test_form_match_is_case_insensitive(self, client):
        r = edgar.fetch_filings("TST", "8-k", limit=None, output_dir=None, client=client)
        assert len(r) == 3

    def test_include_amendments(self, client):
        r = edgar.fetch_filings("TST", "8-K", limit=None, include_amendments=True, output_dir=None, client=client)
        assert [f.form for f in r] == ["8-K", "8-K/A", "8-K", "8-K"]

    def test_multiple_forms(self, client):
        r = edgar.fetch_filings("TST", ["10-Q", "8-K/A"], limit=None, output_dir=None, client=client)
        assert [f.form for f in r] == ["10-Q", "8-K/A"]

    def test_limit_returns_newest_and_skips_older_pages(self, client):
        r = edgar.fetch_filings("TST", "8-K", limit=2, output_dir=None, client=client)
        assert dates(r) == ["2026-04-01", "2025-12-01"]
        assert OLDER_PAGE not in client.calls

    def test_limit_none_reads_older_pages(self, client):
        r = edgar.fetch_filings("TST", "8-K", limit=None, output_dir=None, client=client)
        assert r[-1].filing_date == "2024-06-01"
        assert OLDER_PAGE in client.calls

    def test_date_range_is_inclusive(self, client):
        r = edgar.fetch_filings(
            "TST",
            "8-K",
            limit=None,
            start_date="2025-12-01",
            end_date="2026-04-01",
            output_dir=None,
            client=client,
        )
        assert dates(r) == ["2026-04-01", "2025-12-01"]

    def test_date_objects_accepted(self, client):
        r = edgar.fetch_filings(
            "TST",
            "8-K",
            limit=None,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            output_dir=None,
            client=client,
        )
        assert dates(r) == ["2026-04-01"]

    def test_start_date_stops_before_older_pages(self, client):
        # The newest page already reaches back past start_date, so the older page is never needed.
        edgar.fetch_filings("TST", "8-K", limit=None, start_date="2026-01-01", output_dir=None, client=client)
        assert OLDER_PAGE not in client.calls

    def test_start_date_reads_older_pages_when_needed(self, client):
        r = edgar.fetch_filings("TST", "8-K", limit=None, start_date="2024-01-01", output_dir=None, client=client)
        assert dates(r)[-1] == "2024-06-01"

    def test_limit_zero_returns_nothing_without_fetching_filings(self, client):
        assert edgar.fetch_filings("TST", "8-K", limit=0, output_dir=None, client=client) == []
        assert not any("submissions" in u for u in client.calls)

    def test_no_matches_returns_empty(self, client):
        assert edgar.fetch_filings("TST", "S-1", limit=None, output_dir=None, client=client) == []

    def test_record_fields(self, client):
        f = edgar.fetch_filings("TST", "8-K", limit=1, output_dir=None, client=client)[0]
        assert (f.cik, f.company, f.ticker, f.accession_number) == ("1", "TestCo", "TST", "0000000001-26-000004")
        assert f.items == ["2.02", "9.01"]
        assert f.report_date == "2026-03-31"
        assert f.url() == "https://www.sec.gov/Archives/edgar/data/1/000000000126000004/a.htm"
        assert f.local_dir is None and f.downloaded_files == []

    def test_empty_items_and_report_date(self, client):
        f = edgar.fetch_filings("TST", "8-K", limit=2, output_dir=None, client=client)[1]
        assert f.items == [] and f.report_date is None

    def test_cik_input_uses_ticker_from_submissions(self, client):
        f = edgar.fetch_filings(1, "8-K", limit=1, output_dir=None, client=client)[0]
        assert f.ticker == "TST"

    def test_label_overrides_ticker(self, client):
        f = edgar.fetch_filings("1", "8-K", limit=1, output_dir=None, client=client, label="OLD")[0]
        assert f.ticker == "OLD"

    def test_output_dir_none_downloads_nothing(self, client):
        edgar.fetch_filings("TST", "8-K", limit=1, output_dir=None, client=client)
        assert not any("/Archives/" in u for u in client.calls)


# ------------------------------------------------------------------- download


def make_filing(**kw) -> edgar.Filing:
    base = dict(
        cik="1",
        company="TestCo",
        ticker="TST",
        form="8-K",
        accession_number="0000000001-26-000004",
        filing_date="2026-04-01",
        report_date=None,
        primary_document="a.htm",
    )
    return edgar.Filing(**(base | kw))


class TestFilingDir:
    def test_layout(self, tmp_path):
        assert edgar.filing_dir(make_filing(), tmp_path) == (
            tmp_path / "TST" / "8-K" / "2026" / "2026-04-01_0000000001-26-000004"
        )

    def test_amendment_slash_replaced(self, tmp_path):
        assert edgar.filing_dir(make_filing(form="8-K/A"), tmp_path).parts[-3] == "8-K_A"

    def test_falls_back_to_padded_cik(self, tmp_path):
        assert edgar.filing_dir(make_filing(ticker=None), tmp_path).parts[-4] == "CIK0000000001"


class TestDocumentNames:
    def test_primary(self, client):
        assert edgar._document_names(make_filing(), client, "primary") == ["a.htm"]
        assert client.calls == []

    def test_full_submission(self, client):
        assert edgar._document_names(make_filing(), client, "full_submission") == ["0000000001-26-000004.txt"]

    def test_all_keeps_documents_and_drops_noise(self, client):
        assert edgar._document_names(make_filing(), client, "all") == ["a.htm", "ex99-1.htm", "ex10-1.htm"]

    def test_all_puts_primary_first_even_if_filtered(self, client):
        f = make_filing(primary_document="primary_doc.xml")
        names = edgar._document_names(f, client, "all")
        assert names[0] == "primary_doc.xml"
        assert names.count("primary_doc.xml") == 1


class TestDownloadFiling:
    def test_writes_documents_and_metadata(self, client, tmp_path):
        f = make_filing(items=["2.02"])
        dest = edgar.download_filing(f, tmp_path, client, documents="all")
        assert sorted(p.name for p in dest.iterdir()) == ["a.htm", "ex10-1.htm", "ex99-1.htm", "metadata.json"]
        assert (dest / "a.htm").read_bytes() == f"<html>{f.url()}</html>".encode()
        meta = json.loads((dest / "metadata.json").read_text(encoding="utf-8"))
        assert meta["items"] == ["2.02"]
        assert meta["source_url"] == f.url()
        assert meta["documents_mode"] == "all"
        assert meta["downloaded_files"] == ["a.htm", "ex99-1.htm", "ex10-1.htm"]
        assert f.local_dir == str(dest)

    def test_skips_existing_files(self, client, tmp_path):
        f = make_filing()
        dest = edgar.filing_dir(f, tmp_path)
        dest.mkdir(parents=True)
        (dest / "a.htm").write_text("cached")
        edgar.download_filing(f, tmp_path, client)
        assert (dest / "a.htm").read_text() == "cached"
        assert not any(u.endswith("/a.htm") for u in client.calls)
        assert f.downloaded_files == ["a.htm"]

    def test_overwrite_refetches(self, client, tmp_path):
        f = make_filing()
        dest = edgar.filing_dir(f, tmp_path)
        dest.mkdir(parents=True)
        (dest / "a.htm").write_text("cached")
        edgar.download_filing(f, tmp_path, client, overwrite=True)
        assert (dest / "a.htm").read_text() != "cached"

    def test_primary_document_in_subfolder(self, client, tmp_path):
        f = make_filing(form="4", primary_document="xslF345X05/form4.xml")
        dest = edgar.download_filing(f, tmp_path, client)
        assert (dest / "xslF345X05" / "form4.xml").is_file()

    def test_fetch_filings_downloads_into_output_dir(self, client, tmp_path):
        r = edgar.fetch_filings("TST", "8-K", limit=2, output_dir=tmp_path, client=client)
        for f in r:
            assert Path(f.local_dir, "metadata.json").is_file()
            assert Path(f.local_dir).is_relative_to(tmp_path / "TST" / "8-K")


class TestResumeAndAtomicWrites:
    def test_complete_filing_costs_no_requests_on_rerun(self, client, tmp_path):
        edgar.download_filing(make_filing(), tmp_path, client, documents="all")
        client.calls.clear()
        f = make_filing()
        dest = edgar.download_filing(f, tmp_path, client, documents="all")
        assert client.calls == []
        assert f.downloaded_files == ["a.htm", "ex99-1.htm", "ex10-1.htm"]
        assert f.local_dir == str(dest)

    def test_rerun_of_whole_fetch_only_lists_filings(self, client, tmp_path):
        edgar.fetch_filings("TST", "8-K", limit=2, documents="all", output_dir=tmp_path, client=client)
        client.calls.clear()
        edgar.fetch_filings("TST", "8-K", limit=2, documents="all", output_dir=tmp_path, client=client)
        assert not any("/Archives/" in u for u in client.calls)

    def test_different_documents_mode_refetches(self, client, tmp_path):
        edgar.download_filing(make_filing(), tmp_path, client, documents="primary")
        client.calls.clear()
        f = make_filing()
        edgar.download_filing(f, tmp_path, client, documents="all")
        assert any(u.endswith("/index.json") for u in client.calls)
        assert f.downloaded_files == ["a.htm", "ex99-1.htm", "ex10-1.htm"]

    def test_missing_file_triggers_refetch(self, client, tmp_path):
        dest = edgar.download_filing(make_filing(), tmp_path, client, documents="all")
        (dest / "ex99-1.htm").unlink()
        client.calls.clear()
        edgar.download_filing(make_filing(), tmp_path, client, documents="all")
        assert [u.rsplit("/", 1)[1] for u in client.calls] == ["index.json", "ex99-1.htm"]
        assert (dest / "ex99-1.htm").is_file()

    def test_corrupt_metadata_triggers_refetch(self, client, tmp_path):
        dest = edgar.download_filing(make_filing(), tmp_path, client)
        (dest / "metadata.json").write_text("{not json")
        edgar.download_filing(make_filing(), tmp_path, client)
        assert json.loads((dest / "metadata.json").read_text())["documents_mode"] == "primary"

    def test_overwrite_ignores_completed_marker(self, client, tmp_path):
        edgar.download_filing(make_filing(), tmp_path, client)
        client.calls.clear()
        edgar.download_filing(make_filing(), tmp_path, client, overwrite=True)
        assert any(u.endswith("/a.htm") for u in client.calls)

    def test_interrupted_download_leaves_no_marker_or_partial_files(self, client, tmp_path):
        calls = {"n": 0}
        real_get = client.get

        def flaky(url):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("connection dropped")
            return real_get(url)

        client.get = flaky
        f = make_filing()
        with pytest.raises(OSError):
            edgar.download_filing(f, tmp_path, client, documents="all")
        dest = edgar.filing_dir(f, tmp_path)
        assert not (dest / "metadata.json").exists()
        assert list(dest.rglob("*.part")) == []
        assert (dest / "a.htm").is_file()

    def test_write_atomic_replaces_existing_file(self, tmp_path):
        target = tmp_path / "deep" / "f.htm"
        edgar._write_atomic(target, b"one")
        edgar._write_atomic(target, b"two")
        assert target.read_bytes() == b"two"
        assert [p.name for p in target.parent.iterdir()] == ["f.htm"]


# ------------------------------------------------------------------------ CLI


class TestCli:
    @pytest.fixture
    def cli(self, monkeypatch, client):
        monkeypatch.setattr(edgar, "EdgarClient", lambda **kw: client)
        return client

    def test_list_only_prints_and_downloads_nothing(self, cli, capsys, tmp_path):
        code = edgar.main(["TST", "--form", "8-K", "--limit", "2", "--list-only", "--output-dir", str(tmp_path)])
        out = capsys.readouterr().out
        assert code == 0
        assert "TestCo" in out and "2 filings" in out and "items=2.02,9.01" in out
        assert list(tmp_path.iterdir()) == []

    def test_label_syntax(self, cli, tmp_path):
        edgar.main(["1:OLD", "--form", "8-K", "--limit", "1", "--output-dir", str(tmp_path)])
        assert (tmp_path / "OLD" / "8-K" / "2026").is_dir()

    def test_limit_zero_means_all(self, cli, capsys):
        edgar.main(["TST", "--form", "8-K", "--limit", "0", "--list-only"])
        assert "3 filings" in capsys.readouterr().out

    def test_rejects_rate_above_sec_limit(self, cli, capsys):
        with pytest.raises(SystemExit):
            edgar.main(["TST", "--form", "8-K", "--max-rps", "11", "--list-only"])
        assert "10" in capsys.readouterr().err

    def test_reports_request_count(self, cli, capsys):
        edgar.main(["TST", "--form", "8-K", "--limit", "1", "--list-only"])
        assert "requests to SEC" in capsys.readouterr().err

    def test_failure_continues_and_returns_1(self, cli, capsys):
        code = edgar.main(["NOPE", "TST", "--form", "8-K", "--limit", "1", "--list-only"])
        captured = capsys.readouterr()
        assert code == 1
        assert "NOPE: FAILED" in captured.err
        assert "TestCo" in captured.out
