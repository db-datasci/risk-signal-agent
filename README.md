# Risk Signal Agent

An agentic AI system that turns public SEC 8-K filings into verified, cited risk briefs.

It watches filings for a list of companies, detects risk events (executive departures,
restatements, cyber incidents, litigation), checks every claim against the source text,
and writes a short analyst brief. A human approval gate sits in front of anything it sends.

## Why this exists
A hands-on study of how production agentic systems are designed, evaluated and governed,
built alongside *Systems Thinking for Agentic AI* (Ediz Najim). The focus is on what happens
after the demo works: reliability, cost, evaluation, observability and risk controls.

## What's inside
- **Workflows → agent:** starts as a prompt-chained pipeline, evolves into a custom agent loop
- **Tools & MCP:** EDGAR search and retrieval exposed as an MCP server
- **RAG:** hybrid search over filings with paragraph-level citations
- **Memory & planning:** plan-then-execute with step and token budgets; per-company memory
- **Multi-agent:** researcher, analyst and reviewer agents on Google ADK
- **Evaluation:** error analysis, code-based checks, LLM-as-judge validated against human labels,
  trajectory evals with Inspect, regression suite in CI
- **Observability:** full tracing, cost and latency dashboards in self-hosted Langfuse
- **Security & governance:** OWASP Agentic Top 10 threat model, red-team tests, system card,
  risk register mapped to EU AI Act high-risk duties

## Data
Public SEC EDGAR filings only. No proprietary or employer data.

## Status
🚧 In progress: see `notes/` for the weekly build log.

## Development
```bash
python -m venv .venv
.venv/Scripts/activate            # Windows (PowerShell: .venv\Scripts\Activate.ps1); macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

Every change ships with unit tests for the functionality it adds.

| Check | Command | Network |
|---|---|---|
| Lint + format | `ruff check . && ruff format --check .` | no |
| Types | `mypy` | no |
| Unit + integration tests (coverage >= 85%) | `pytest --cov` | no: integration tests replay recorded SEC responses |
| Live SEC tests (~10 requests) | `pytest -m live` | yes, needs `SEC_USER_AGENT` |
| Re-record SEC responses | `python tests/integration/record_sec_fixtures.py` | yes, needs `SEC_USER_AGENT` |

Re-record when the fetch flow changes (the replay fails on any URL it has no recording for).

## Fetching filings
SEC fair-access rules require a contact User-Agent, set in the environment:
```bash
export SEC_USER_AGENT="Your Name you@example.com"   # PowerShell: $env:SEC_USER_AGENT = "..."
python -m risk_signal_agent.edgar JPM --form 8-K --limit 20 --documents all
```
The fetcher keeps under the SEC's 10 requests/second limit (8/s by default, shared by all
threads), allows one download process at a time, and pauses for 11 minutes if the SEC ever
signals a rate block. Filings already on disk are skipped without any request.
