"""Replay recorded SEC responses, so integration tests run offline and deterministically."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from risk_signal_agent import edgar

FIXTURES = Path(__file__).parent / "fixtures" / "sec"
MANIFEST = FIXTURES / "manifest.json"
EXPECTED = FIXTURES / "expected.json"

RECORD_HINT = (
    "Recorded SEC responses are missing. Record them once (needs SEC_USER_AGENT):\n"
    "    python tests/integration/record_sec_fixtures.py"
)


def load_expected() -> dict[str, Any]:
    if not EXPECTED.exists():
        raise AssertionError(RECORD_HINT)
    return json.loads(EXPECTED.read_text(encoding="utf-8"))


class ReplayClient(edgar.EdgarClient):
    """Serves each URL from the recording; any unrecorded URL fails the test."""

    def __init__(self) -> None:
        if not MANIFEST.exists():
            raise AssertionError(RECORD_HINT)
        self.user_agent = "Replay replay@example.com"
        self.manifest: dict[str, str] = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.calls: list[str] = []

    @property  # type: ignore[override]
    def requests_made(self) -> int:
        return len(self.calls)

    def get(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.manifest:
            raise AssertionError(f"No recorded response for {url}. Re-record the fixtures if the flow changed.")
        return (FIXTURES / self.manifest[url]).read_bytes()
