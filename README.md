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
