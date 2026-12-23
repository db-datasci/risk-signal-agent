from __future__ import annotations

from typing import Literal

import build_data_dictionary as bdd
import pytest

from risk_signal_agent.taxonomy import EventType, ItemNumber


class TestTypeName:
    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            (str, "str"),
            (EventType | None, "EventType | null"),
            (list[str], "list[str]"),
            (Literal["a", "b"], "`a` | `b`"),
        ],
    )
    def test_readable_names(self, annotation, expected):
        assert bdd.type_name(annotation) == expected


class TestRender:
    def test_lists_every_code_and_item(self):
        text = bdd.render()
        assert all(f"`{t.value}`" in text for t in EventType)
        assert all(f"| `{n.value}` |" in text for n in ItemNumber)

    def test_escapes_pipes_in_cells(self):
        assert "ItemNumber \\| null" in bdd.render()

    def test_open_items_show_any_and_closed_items_a_dash(self):
        text = bdd.render()
        assert "| `8.01` | Other Events | possible | any |" in text
        assert "| `9.01` | Financial Statements and Exhibits | never | - |" in text


class TestMain:
    def test_committed_doc_is_up_to_date(self):
        assert bdd.main(["--check"]) == 0, "run: python scripts/build_data_dictionary.py"

    def test_writes_and_checks(self, tmp_path, capsys):
        path = tmp_path / "dd.md"
        assert bdd.main(["--check"], path=path) == 1
        assert bdd.main([], path=path) == 0
        assert path.read_text(encoding="utf-8") == bdd.render()
        assert bdd.main(["--check"], path=path) == 0
        path.write_text("stale", encoding="utf-8")
        assert bdd.main(["--check"], path=path) == 1
        assert "out of date" in capsys.readouterr().err
