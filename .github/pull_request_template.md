## Summary
<!-- What changed and why. -->

## Tests
<!-- Every change ships with unit tests for the functionality it adds. -->
- [ ] Unit tests added or updated for new/changed functionality
- [ ] `ruff check . && ruff format --check .`
- [ ] `mypy`
- [ ] `pytest --cov` (unit + offline integration, coverage >= 85%)
- [ ] Re-recorded SEC fixtures if the fetch flow changed (`python tests/integration/record_sec_fixtures.py`)

## Promotion
<!-- feature/* -> dev -> prod-test -> main. hotfix/* may go to main, then must be merged back into dev. -->
- [ ] Targets the right stage
