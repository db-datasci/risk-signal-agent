# CI/CD and promotion

## Promotion path

```
feature/* ──PR──> dev ──PR──> prod-test ──PR──> main
                   ^                              │
                   └──────── hotfix/* ────────────┘
```

- Work happens on a feature branch and reaches `dev` through a pull request.
- `dev` is promoted to `prod-test`, and `prod-test` to `main`, each through a pull request.
- Nothing is pushed straight to `dev`, `prod-test` or `main`; stages cannot be skipped.
- Urgent fixes: a `hotfix/*` branch may go straight to `prod-test` or `main`, and must
  then be merged back into `dev`.
- Merge style: **squash** feature branches into `dev`; use **merge commits** for
  `dev → prod-test → main`, so the three branches share history and later promotions don't conflict.

## Gates

Workflow: `.github/workflows/ci.yml`. Branch rules require one check, **CI passed**,
which fails if any gate that ran failed or was cancelled.

| Gate | into `dev` | into `prod-test` | into `main` |
|---|:-:|:-:|:-:|
| Promotion path (`scripts/promotion_path.py`) | ✓ | ✓ | ✓ |
| Lint, format, strict types (ruff, mypy) | ✓ | ✓ | ✓ |
| Unit + offline integration tests, coverage ≥ 85% (Python 3.10 and latest) | ✓ | ✓ | ✓ |
| Dependency vulnerability audit (pip-audit) | ✓ | ✓ | ✓ |
| Package build + clean install | ✓ | ✓ | ✓ |
| Live SEC integration tests (~10 requests) | | ✓ | ✓ |
| Manual release approval (`production` environment) | | | ✓ |

The same checks also run after each merge (push) to an environment branch.

Planned: AI code review on every pull request (needs an Anthropic API key as a secret);
eval regression against a baseline once the agent exists.

## Live SEC tests

- Run on pull requests into `prod-test` and `main`, and nightly against `dev`
  (`.github/workflows/nightly-live.yml`; schedules only start once that file is on `main`).
- Need the `SEC_USER_AGENT` secret on the `prod-test` environment. Pull requests from forks
  get no secrets, so they cannot pass this gate: promotions come from this repository only.
- One live job at a time (`concurrency: sec-live`): the SEC limit of 10 requests/second
  applies per user across all machines.

## Security

- Workflows get read-only repository access by default (`permissions: contents: read`).
- Third-party actions are pinned to a commit SHA; Dependabot proposes updates weekly
  (Python packages and actions), targeting `dev`.
- Triggers use `pull_request`, never `pull_request_target`, so fork code never sees secrets.
- Secrets live on environments (`prod-test`, `production`), not on the repository.

## Repository settings (one-time)

1. Environments: `prod-test` with secret `SEC_USER_AGENT`; `production` with
   required reviewer(s) and the same secret if needed later.
2. Branch rules on `dev`, `prod-test`, `main`: require a pull request, require the
   **CI passed** check, require conversation resolution, block force pushes and
   deletion, include administrators.
3. "Require branches to be up to date before merging": **on for `dev` only.**
   On `prod-test` and `main` it would block every promotion: each promotion's merge
   commit lands only on the target branch, so the source branch is always one commit
   behind, and updating it would be a direct push to a protected branch.
4. Merge methods (squash into `dev`, merge commits for promotions) are a convention:
   classic branch protection cannot set them per branch.

GitHub only offers a check as "required" after it has run once, so: merge the workflows,
let them run, then enable the required check.

The repository must stay **public**: on GitHub's free plan, a private repository loses
branch protection, environment secrets and required reviewers.
