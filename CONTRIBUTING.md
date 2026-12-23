# Contributing

Thanks for helping. Bug reports, rule ideas and pull requests are all welcome.

## Set up

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
```

Python 3.11 or newer. The only runtime dependencies are PyYAML and jsonschema; please keep
it that way unless there is a strong reason.

## Before you open a pull request

```bash
pytest -q
ruff check . && ruff format --check .
mypy
cmdb validate examples/inventory
cmdb docs --check
```

CI runs the same commands on Python 3.11, 3.12 and 3.13.

## Golden files

Two sets of files are compared byte for byte in tests:

- `tests/golden/small-site/`: docs generated from `tests/fixtures/small-inventory/`.
- `examples/site/`: docs generated from the example inventory.

If you change the docs output on purpose, regenerate both and review the diff like any other
code change:

```bash
UPDATE_GOLDEN=1 pytest tests/test_docs.py
cmdb docs
git diff tests/golden examples/site
```

If you edit the example inventory, run `cmdb docs` and commit `examples/site/` with it.

## Changing the record format

The schema lives in `src/cmdb_as_code/schema/component.schema.json`, which is what the
package loads. `schema/component.schema.json` is a copy for editors and for people browsing
the repository; a test fails if the two differ. After editing the packaged schema:

```bash
cmdb schema > schema/component.schema.json
```

Also update `docs/record-format.md`, and add good and bad cases to `tests/test_schema.py`.

## Adding a rule

1. Add its defaults to `DEFAULT_RULES` in `src/cmdb_as_code/config.py`.
2. Implement it in `src/cmdb_as_code/rules.py` and register it in `RULES`. A rule gets the
   inventory, its options and a severity, and yields `Issue`s built with `issue_at(...)` so
   errors point at a file and line.
3. Test the passing and failing cases in `tests/test_rules.py`.
4. Document it in the rules tables in `README.md` and `docs/record-format.md`.

Rules should explain how to fix the problem, not only what is wrong.

## Design decisions

Significant decisions are recorded as ADRs in `docs/adr/`. If a change alters one, add a new
ADR that supersedes it instead of rewriting history.

## Style

- Type hints everywhere; `mypy --strict` must pass.
- Deterministic output: sort before printing or rendering.
- Exit codes: 0 OK, 1 findings, 2 usage or input error.
- Fictional examples only: no real company, host or person names in fixtures.
