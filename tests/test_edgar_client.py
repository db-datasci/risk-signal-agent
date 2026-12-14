"""Tests for the SEC fair-access layer: rate limiter, process lock, HTTP retries."""

from __future__ import annotations

import gzip
import http.client
import io
import threading
import urllib.error
import zlib
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from risk_signal_agent import edgar

# --------------------------------------------------------------------- helpers


class FakeClock:
    """Deterministic time: sleep() advances the clock and records the wait."""

    def __init__(self, start: float = 1000.0):
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, encoding: str | None = None):
        super().__init__(body)
        self.headers = http.client.HTTPMessage()
        if encoding:
            self.headers["Content-Encoding"] = encoding

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code: int, body: bytes = b"", retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = http.client.HTTPMessage()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://x", code, "err", headers, io.BytesIO(body))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(autouse=True)
def no_jitter(monkeypatch):
    monkeypatch.setattr(edgar.random, "uniform", lambda a, b: 0.0)


@pytest.fixture
def script(monkeypatch):
    """Serve a scripted sequence of responses/exceptions from urlopen; record requests."""
    state = {"queue": [], "requests": []}

    def urlopen(req, timeout):
        state["requests"].append(req)
        item = state["queue"].pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(edgar.urllib.request, "urlopen", urlopen)

    def load(*items):
        state["queue"][:] = list(items)
        return state

    return load


def make_client(clock: FakeClock, **kw) -> edgar.EdgarClient:
    limiter = kw.pop("limiter", None) or edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep)
    return edgar.EdgarClient(user_agent="Test t@example.com", limiter=limiter, process_lock=None, **kw)


def waits_at_least(clock: FakeClock, minimum: float) -> list[float]:
    """Sleeps long enough to be back-off/cool-down rather than normal pacing."""
    return [round(s, 3) for s in clock.sleeps if s >= minimum]


# ----------------------------------------------------------------- RateLimiter


class TestRateLimiter:
    @pytest.mark.parametrize("rate", [0, -1, 10.01, 20])
    def test_rejects_rates_outside_sec_limit(self, rate):
        with pytest.raises(ValueError, match="10"):
            edgar.RateLimiter(rate)

    def test_accepts_exactly_sec_limit(self):
        assert edgar.RateLimiter(10).min_interval == pytest.approx(0.1)

    def test_default_is_below_sec_limit(self):
        assert edgar.DEFAULT_REQUESTS_PER_SECOND < edgar.SEC_MAX_REQUESTS_PER_SECOND
        assert edgar.DEFAULT_LIMITER.min_interval == pytest.approx(1 / 8)

    def test_back_to_back_requests_are_spaced(self, clock):
        lim = edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep)
        for _ in range(3):
            lim.acquire()
        assert clock.sleeps == [pytest.approx(0.125), pytest.approx(0.125)]

    def test_no_wait_when_requests_are_already_slow(self, clock):
        lim = edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep)
        for _ in range(3):
            lim.acquire()
            clock.t += 1
        assert clock.sleeps == []

    @pytest.mark.parametrize("rate", [8, 10])
    def test_never_more_than_rate_in_any_one_second_window(self, clock, rate):
        lim = edgar.RateLimiter(rate, clock=clock.now, sleep=clock.sleep)
        starts = []
        for _ in range(200):
            lim.acquire()
            starts.append(clock.t)
        for i, t in enumerate(starts):
            in_window = sum(1 for u in starts[i:] if u < t + 1.0)
            assert in_window <= rate

    def test_pause_delays_next_request(self, clock):
        lim = edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep)
        lim.acquire()
        lim.pause(600)
        lim.acquire()
        assert clock.sleeps == [pytest.approx(600)]

    def test_pause_never_shortens_an_existing_wait(self, clock):
        lim = edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep)
        lim.pause(600)
        lim.pause(5)
        lim.acquire()
        assert clock.sleeps == [pytest.approx(600)]

    def test_threads_get_distinct_spaced_slots(self):
        # Frozen clock, no-op sleep: each thread's wait reveals the slot it reserved.
        waits, lock = [], threading.Lock()

        def record(s):
            with lock:
                waits.append(s)

        lim = edgar.RateLimiter(8, clock=lambda: 0.0, sleep=record)
        threads = [threading.Thread(target=lim.acquire) for _ in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(round(w, 6) for w in waits) == [round(k * 0.125, 6) for k in range(1, 50)]


# ----------------------------------------------------------------- ProcessLock


class TestProcessLock:
    def test_second_holder_waits_then_times_out(self, tmp_path):
        a, b = edgar.ProcessLock(tmp_path / "x.lock"), edgar.ProcessLock(tmp_path / "x.lock")
        a.acquire()
        try:
            with pytest.raises(edgar.EdgarAccessError, match="Another EDGAR download"):
                b.acquire(timeout=0.2, poll=0.05)
            assert not b.held
        finally:
            a.release()

    def test_released_lock_can_be_taken(self, tmp_path):
        a, b = edgar.ProcessLock(tmp_path / "x.lock"), edgar.ProcessLock(tmp_path / "x.lock")
        a.acquire()
        a.release()
        b.acquire(timeout=1)
        assert b.held
        b.release()

    def test_acquire_is_idempotent_and_release_safe(self, tmp_path):
        a = edgar.ProcessLock(tmp_path / "sub" / "x.lock")
        a.acquire()
        a.acquire()
        assert a.held and (tmp_path / "sub" / "x.lock").exists()
        a.release()
        a.release()
        assert not a.held

    def test_client_takes_lock_on_first_request(self, tmp_path, clock, script):
        lock = edgar.ProcessLock(tmp_path / "x.lock")
        script(FakeResponse(b"ok"))
        c = edgar.EdgarClient(
            user_agent="T t@example.com",
            limiter=edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep),
            process_lock=lock,
        )
        assert not lock.held
        c.get("https://x")
        assert lock.held
        lock.release()


# ----------------------------------------------------------- EdgarClient basics


class TestEdgarClientInit:
    def test_requires_user_agent(self, monkeypatch):
        monkeypatch.delenv("SEC_USER_AGENT", raising=False)
        with pytest.raises(ValueError, match="User-Agent"):
            edgar.EdgarClient()

    def test_rejects_user_agent_without_email(self):
        with pytest.raises(ValueError):
            edgar.EdgarClient(user_agent="just-a-name")

    def test_reads_user_agent_from_env(self, monkeypatch):
        monkeypatch.setenv("SEC_USER_AGENT", "Env Name env@example.com")
        assert edgar.EdgarClient().user_agent == "Env Name env@example.com"

    def test_argument_overrides_env(self, monkeypatch):
        monkeypatch.setenv("SEC_USER_AGENT", "Env Name env@example.com")
        assert edgar.EdgarClient(user_agent="Arg a@example.com").user_agent == "Arg a@example.com"

    def test_clients_share_the_process_limiter_by_default(self):
        a = edgar.EdgarClient(user_agent="A a@example.com")
        b = edgar.EdgarClient(user_agent="B b@example.com")
        assert a.limiter is b.limiter is edgar.DEFAULT_LIMITER


class TestRequestsAndEncoding:
    def test_sends_user_agent_and_asks_for_compression(self, clock, script):
        state = script(FakeResponse(b"body"))
        assert make_client(clock).get("https://example.test/a") == b"body"
        req = state["requests"][0]
        assert req.get_header("User-agent") == "Test t@example.com"
        assert req.get_header("Accept-encoding") == "gzip, deflate"

    def test_decodes_gzip(self, clock, script):
        script(FakeResponse(gzip.compress(b"hello"), "gzip"))
        assert make_client(clock).get("https://x") == b"hello"

    def test_decodes_zlib_deflate(self, clock, script):
        script(FakeResponse(zlib.compress(b"hello"), "deflate"))
        assert make_client(clock).get("https://x") == b"hello"

    def test_decodes_raw_deflate(self, clock, script):
        c = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        script(FakeResponse(c.compress(b"hello") + c.flush(), "deflate"))
        assert make_client(clock).get("https://x") == b"hello"

    def test_get_json(self, clock, script):
        script(FakeResponse(gzip.compress(b'{"a": 1}'), "gzip"))
        assert make_client(clock).get_json("https://x") == {"a": 1}

    def test_counts_every_request_including_retries(self, clock, script):
        script(http_error(503), FakeResponse(b"ok"))
        c = make_client(clock)
        c.get("https://x")
        assert c.requests_made == 2


# ---------------------------------------------------------------- retry rules


class TestTransientFailures:
    @pytest.mark.parametrize("code", [500, 502, 503, 504])
    def test_server_errors_retry_with_exponential_backoff(self, clock, script, code):
        script(http_error(code), http_error(code), http_error(code), FakeResponse(b"ok"))
        assert make_client(clock).get("https://x") == b"ok"
        assert waits_at_least(clock, 0.5) == [1.0, 2.0, 4.0]

    def test_backoff_is_capped(self):
        c = edgar.EdgarClient(user_agent="T t@example.com", process_lock=None)
        assert c._backoff(20) == 60.0

    def test_backoff_adds_jitter(self, monkeypatch):
        monkeypatch.setattr(edgar.random, "uniform", lambda a, b: b)
        c = edgar.EdgarClient(user_agent="T t@example.com", process_lock=None)
        assert c._backoff(0) == 2.0

    def test_gives_up_after_max_retries(self, clock, script):
        state = script(*[http_error(503)] * 4)
        with pytest.raises(urllib.error.HTTPError):
            make_client(clock, max_retries=3).get("https://x")
        assert len(state["requests"]) == 4

    @pytest.mark.parametrize(
        "error",
        [
            urllib.error.URLError("dns"),
            TimeoutError("read timed out"),
            ConnectionResetError("reset"),
            http.client.IncompleteRead(b"partial"),
            http.client.RemoteDisconnected("gone"),
        ],
        ids=["url-error", "read-timeout", "reset", "incomplete-read", "disconnected"],
    )
    def test_network_errors_retry(self, clock, script, error):
        script(error, FakeResponse(b"ok"))
        assert make_client(clock).get("https://x") == b"ok"
        assert waits_at_least(clock, 0.5) == [1.0]

    def test_network_errors_give_up(self, clock, script):
        script(*[TimeoutError()] * 3)
        with pytest.raises(TimeoutError):
            make_client(clock, max_retries=2).get("https://x")

    @pytest.mark.parametrize("code", [400, 404, 410])
    def test_client_errors_do_not_retry(self, clock, script, code):
        state = script(http_error(code))
        with pytest.raises(urllib.error.HTTPError):
            make_client(clock).get("https://x")
        assert len(state["requests"]) == 1


class TestRateBlocks:
    def test_429_without_retry_after_cools_down_past_sec_window(self, clock, script):
        script(http_error(429), FakeResponse(b"ok"))
        assert make_client(clock).get("https://x") == b"ok"
        assert waits_at_least(clock, 60) == [edgar.RATE_BLOCK_COOLDOWN_SECONDS]
        assert edgar.RATE_BLOCK_COOLDOWN_SECONDS > 10 * 60

    def test_429_honours_retry_after_seconds(self, clock, script):
        script(http_error(429, retry_after="7"), FakeResponse(b"ok"))
        make_client(clock).get("https://x")
        assert waits_at_least(clock, 1) == [7.0]

    def test_403_rate_threshold_page_cools_down(self, clock, script):
        script(http_error(403, body=b"<h1>Request Rate Threshold Exceeded</h1>"), FakeResponse(b"ok"))
        make_client(clock).get("https://x")
        assert waits_at_least(clock, 60) == [edgar.RATE_BLOCK_COOLDOWN_SECONDS]

    def test_gzipped_403_rate_threshold_page_is_recognised(self, clock, script):
        err = http_error(403, body=gzip.compress(b"Request Rate Threshold Exceeded"))
        err.headers["Content-Encoding"] = "gzip"
        script(err, FakeResponse(b"ok"))
        assert make_client(clock).get("https://x") == b"ok"

    def test_stops_after_max_rate_blocks(self, clock, script):
        state = script(http_error(429), http_error(429), http_error(429))
        with pytest.raises(edgar.EdgarAccessError, match="rate-blocked"):
            make_client(clock, max_rate_blocks=2).get("https://x")
        assert len(state["requests"]) == 3

    def test_cooldown_holds_back_every_client_on_the_limiter(self, clock, script):
        lim = edgar.RateLimiter(8, clock=clock.now, sleep=clock.sleep)
        a, b = make_client(clock, limiter=lim), make_client(clock, limiter=lim)
        script(http_error(429, retry_after="30"), FakeResponse(b"a"), FakeResponse(b"b"))
        a.get("https://x")
        start = clock.t
        b.get("https://y")
        assert clock.t - start < 1  # b went after the pause, not during it
        assert waits_at_least(clock, 1) == [30.0]

    def test_undeclared_tool_403_fails_fast_with_clear_message(self, clock, script):
        state = script(http_error(403, body=b"Your Request Originates from an Undeclared Automated Tool"))
        with pytest.raises(edgar.EdgarAccessError, match="User-Agent"):
            make_client(clock).get("https://x")
        assert len(state["requests"]) == 1

    def test_other_403_is_not_retried(self, clock, script):
        state = script(http_error(403, body=b"Access Denied"))
        with pytest.raises(urllib.error.HTTPError):
            make_client(clock).get("https://x")
        assert len(state["requests"]) == 1


class TestRetryAfterParsing:
    def test_seconds(self):
        assert edgar._retry_after_seconds("120") == 120.0

    def test_http_date_in_future(self):
        when = datetime.now(timezone.utc) + timedelta(seconds=90)
        assert edgar._retry_after_seconds(format_datetime(when, usegmt=True)) == pytest.approx(90, abs=2)

    def test_http_date_in_past_is_zero(self):
        when = datetime.now(timezone.utc) - timedelta(hours=1)
        assert edgar._retry_after_seconds(format_datetime(when, usegmt=True)) == 0.0

    @pytest.mark.parametrize("value", [None, "", "soon"])
    def test_missing_or_garbage(self, value):
        assert edgar._retry_after_seconds(value) is None
