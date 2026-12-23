from __future__ import annotations

import urllib.parse
from typing import Any

import pytest

from risk_signal_agent import search
from risk_signal_agent.edgar import Filing


def source(adsh: str, cik: str = "0001020859", date: str = "2025-06-26", form: str = "8-K", items=("1.05",)):
    return {
        "adsh": adsh,
        "ciks": [cik],
        "display_names": [f"UNITED NATURAL FOODS INC  (UNFI)  (CIK {cik})"],
        "file_date": date,
        "form": form,
        "items": list(items),
    }


class FakeEdgar:
    def __init__(self, *pages: list[dict[str, Any]]):
        self.pages = list(pages)
        self.urls: list[str] = []
        self.requests_made = 0

    def get_json(self, url: str) -> dict[str, Any]:
        self.urls.append(url)
        self.requests_made += 1
        page = self.pages.pop(0) if self.pages else []
        return {"hits": {"hits": [{"_source": s} for s in page]}}


def query(url: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


class TestHit:
    def test_parses_company_ticker_and_cik(self):
        hit = search._hit(source("a"))
        assert (hit.cik, hit.company, hit.ticker) == ("1020859", "UNITED NATURAL FOODS INC", "UNFI")

    def test_first_of_several_tickers_and_no_ticker(self):
        several = {**source("a"), "display_names": ["CareCloud, Inc.  (CCLD, CCLDO)  (CIK 0001582982)"]}
        assert search._hit(several).ticker == "CCLD"
        none = {**source("a"), "display_names": ["BRANDYWINE OPERATING PARTNERSHIP, L.P.  (CIK 0001060386)"]}
        assert search._hit(none).ticker is None


class TestSearch:
    def test_builds_the_query_from_the_item_heading(self):
        client = FakeEdgar([source("a")])
        list(search.search_8k("Item 1.5", client, start_date="2024-01-01", end_date="2026-12-31"))  # type: ignore[arg-type]
        q = query(client.urls[0])
        assert q == {
            "q": '"Item 1.05"',
            "forms": "8-K",
            "dateRange": "custom",
            "startdt": "2024-01-01",
            "enddt": "2026-12-31",
            "from": "0",
        }

    def test_custom_query(self):
        client = FakeEdgar([])
        list(search.search_8k("8.01", client, query='"jury verdict"'))  # type: ignore[arg-type]
        assert query(client.urls[0])["q"] == '"jury verdict"'
        assert "enddt" not in query(client.urls[0])

    def test_keeps_only_real_item_matches_originals_and_first_copy(self):
        client = FakeEdgar(
            [
                source("a"),
                source("a"),  # same filing, another document
                source("b", items=("8.01",)),  # mentions Item 1.05 but files under 8.01
                source("c", form="8-K/A"),
            ]
        )
        assert [h.accession_number for h in search.search_8k("1.05", client)] == ["a"]  # type: ignore[arg-type]

    def test_amendments_on_request(self):
        client = FakeEdgar([source("c", form="8-K/A")])
        hits = search.search_8k("1.05", client, include_amendments=True)  # type: ignore[arg-type]
        assert [h.form for h in hits] == ["8-K/A"]

    def test_pages_until_a_short_page(self):
        full = [source(f"p{i}") for i in range(search.PAGE_SIZE)]
        client = FakeEdgar(full, [source("last")])
        hits = list(search.search_8k("1.05", client))  # type: ignore[arg-type]
        assert len(hits) == search.PAGE_SIZE + 1
        assert [query(u)["from"] for u in client.urls] == ["0", str(search.PAGE_SIZE)]

    def test_max_pages(self):
        full = [source(f"p{i}") for i in range(search.PAGE_SIZE)]
        client = FakeEdgar(full, full)
        list(search.search_8k("1.05", client, max_pages=1))  # type: ignore[arg-type]
        assert len(client.urls) == 1

    def test_rejects_non_items(self):
        with pytest.raises(ValueError):
            list(search.search_8k("Section 1", FakeEdgar()))  # type: ignore[arg-type]


def test_pick_per_company_keeps_newest_and_limits():
    hits = [
        search._hit(source("old", cik="1", date="2024-05-01")),
        search._hit(source("new", cik="1", date="2025-05-01")),
        search._hit(source("two", cik="2", date="2024-09-01")),
        search._hit(source("three", cik="3", date="2026-01-01")),
    ]
    picks = search.pick_per_company(iter(hits), 2)
    assert [h.accession_number for h in picks] == ["three", "new"]
    assert [h.cik for h in search.pick_per_company(iter(hits), 5, frozenset({"1"}))] == ["3", "2"]


def filing(adsh: str) -> Filing:
    return Filing(
        cik="1020859",
        company="UNITED NATURAL FOODS INC",
        ticker="UNFI",
        form="8-K",
        accession_number=adsh,
        filing_date="2025-06-26",
        report_date=None,
        primary_document="unfi.htm",
        items=["1.05"],
    )


class TestDownload:
    def test_downloads_the_matching_filing(self, monkeypatch, tmp_path):
        listed: dict[str, Any] = {}
        downloaded: list[tuple[str, str]] = []

        def fake_fetch(cik, form, **kwargs):
            listed.update(cik=cik, form=form, **kwargs)
            return [filing("other"), filing("a")]

        monkeypatch.setattr(search, "fetch_filings", fake_fetch)
        monkeypatch.setattr(
            search,
            "download_filing",
            lambda f, out, client, documents: downloaded.append((f.accession_number, documents)),
        )
        hit = search._hit(source("a"))
        assert search.download_hit(hit, FakeEdgar(), tmp_path, "all").accession_number == "a"  # type: ignore[arg-type]
        assert downloaded == [("a", "all")]
        assert listed["output_dir"] is None  # list first, download only the match
        assert (listed["start_date"], listed["end_date"]) == ("2025-06-26", "2025-06-26")

    def test_missing_filing_raises(self, monkeypatch, tmp_path):
        monkeypatch.setattr(search, "fetch_filings", lambda *a, **k: [filing("other")])
        with pytest.raises(LookupError, match="not in the submissions"):
            search.download_hit(search._hit(source("a")), FakeEdgar(), tmp_path)  # type: ignore[arg-type]


class TestMain:
    def test_list_only(self, capsys):
        client = FakeEdgar([source("a")])
        assert search.main(["1.05", "--list-only"], client=client) == 0  # type: ignore[arg-type]
        out = capsys.readouterr().out
        assert "Item 1.05 (Material Cybersecurity Incidents): 1 filing(s)" in out
        assert "2025-06-26  a  UNFI" in out

    def test_downloads_and_reports_failures(self, monkeypatch, tmp_path, capsys):
        client = FakeEdgar([source("a", cik="1"), source("b", cik="2", date="2025-01-01")])

        def fake_download(hit, client, output_dir, documents):
            if hit.accession_number == "b":
                raise LookupError("gone")
            return filing(hit.accession_number)

        monkeypatch.setattr(search, "download_hit", fake_download)
        args = ["1.05", "--output-dir", str(tmp_path), "--per-item", "2"]
        assert search.main(args, client=client) == 1  # type: ignore[arg-type]
        captured = capsys.readouterr()
        assert "2025-06-26  a" in captured.out
        assert "FAILED - gone" in captured.err
