"""Enforce the promotion path between environment branches.

    feature/* ──> dev ──> prod-test ──> main
                   ^                     │
                   └──── hotfix/* ───────┘ (hotfix may go straight to main, then back to dev)

Rules for a pull request, by its target (base) branch:
- dev:        any branch, from this repo or a fork
- prod-test:  only `dev` (or `hotfix/*`), from this repo
- main:       only `prod-test` (or `hotfix/*`), from this repo

Run in CI with the pull request's details in the environment:
    BASE_REF, HEAD_REF, HEAD_REPO, BASE_REPO
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

HOTFIX_PREFIX = "hotfix/"

# target branch -> branches allowed to merge into it (None = any)
ALLOWED_SOURCES: dict[str, set[str] | None] = {
    "dev": None,
    "prod-test": {"dev"},
    "main": {"prod-test"},
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


def check(base: str, head: str, same_repo: bool = True) -> Decision:
    """Decide whether a pull request from `head` into `base` follows the promotion path."""
    if base not in ALLOWED_SOURCES:
        return Decision(True, f"'{base}' is not an environment branch; no promotion rule applies.")
    sources = ALLOWED_SOURCES[base]
    if sources is None:
        return Decision(True, f"Any branch may open a pull request into '{base}'.")
    if not same_repo:
        return Decision(False, f"Pull requests into '{base}' must come from this repository, not a fork.")
    if head in sources:
        return Decision(True, f"'{head}' -> '{base}' follows the promotion path.")
    if head.startswith(HOTFIX_PREFIX) and len(head) > len(HOTFIX_PREFIX):
        return Decision(True, f"Hotfix '{head}' -> '{base}' allowed. Merge it back into 'dev' afterwards.")
    expected = " or ".join(f"'{s}'" for s in sorted(sources))
    return Decision(
        False,
        f"'{head}' -> '{base}' skips a stage. Pull requests into '{base}' must come from {expected} "
        f"(or a '{HOTFIX_PREFIX}*' branch).",
    )


def main(env: dict[str, str] | None = None) -> int:
    env = dict(os.environ) if env is None else env
    try:
        base, head = env["BASE_REF"], env["HEAD_REF"]
    except KeyError as e:
        print(f"::error::Missing environment variable {e.args[0]}")
        return 2
    same_repo = env.get("HEAD_REPO", "") == env.get("BASE_REPO", "")
    decision = check(base, head, same_repo)
    print(decision.reason if decision.allowed else f"::error::{decision.reason}")
    return 0 if decision.allowed else 1


if __name__ == "__main__":
    sys.exit(main())
