# Contributing

## Setting up

```bash
uv venv && uv pip install -e ".[dev,mcp]"
pytest -q
muster demo
```

To run everything, including the parts that need a real database:

```bash
docker compose -f deploy/docker-compose.yml up -d postgres redis
MUSTER_TEST_POSTGRES_URL=postgresql+asyncpg://muster:muster@localhost:5432/muster pytest
pytest -m chaos
ruff check . && ruff format --check . && mypy
muster eval
```

## Where code goes

| Layer | Rule |
|---|---|
| `muster/core/` | pure functions and models. **No I/O, no clock, no database.** If it needs the time, take it as an argument |
| `muster/journal/` | storage. Every query filters on `workspace_id`, even though row-level security also does |
| `muster/plugs/` | the agent's ways out. Anything that decides whether money moves goes through here |
| `muster/services/` | use cases shared by the API, the console and the SDK. Routes stay thin |
| `muster/api/` | parse, delegate, serialise |

The split is load-bearing, not stylistic: it is why the gate can be exhaustively tested
and why a reviewer can read the rules without reading a database driver.

## What a change needs

**A test that would have caught the bug.** For anything touching the decision path, a
test that fails before your fix and passes after. The suites are named for what they
protect:

- `tests/unit` — the rules, case by case, each test naming the attack or mistake it
  prevents;
- `tests/property` — crash points crossed with downstream faults; the exactly-once
  invariant;
- `tests/integration` — the real ASGI app end to end;
- `tests/tenancy` — cross-workspace attempts on every endpoint, plus real RLS;
- `tests/drill_safety` — fails the build if a drill could reach a live tool;
- `tests/chaos` — concurrency, recovery, the outbox.

**A reason in the code, not the commit message.** Comments explain *why* a rule is the
way it is, especially where it is stricter than it looks like it needs to be. A future
reader deciding whether to relax a check needs the reason in front of them.

**No new default that trades safety for convenience.** If a setting could make the
product less safe, `Settings.production_warnings` should refuse it in production and
`muster doctor` should report it.

## Changing the schema

```bash
# edit src/muster/journal/models.py
python -m scripts.gen_schema          # regenerates migrations/sql/0001_schema.sql
```

A test regenerates it and fails if the models and the SQL have drifted. Anything the
generator cannot express — a constraint on existing data, a backfill, partitioning —
goes in a new numbered file. A new tenant-scoped table must be added to `TENANT_TABLES`
and to the policy loop in `0002_rls.sql`; `tests/tenancy` fails if it is not.

## Adding an attack to the evaluation corpus

`src/muster/evaluation/attacks/held_out.json` — scenarios are data, so you can
contribute an attack without touching the product. See
[docs/evaluation.md](docs/evaluation.md). If your attack gets through, that is the useful
case: it becomes a regression test the moment the gate is fixed.

## Style

Ruff and `mypy --strict` in CI. Beyond that: say the thing plainly. Prose in docstrings,
exact types on money (`Decimal`, never `float`), and errors that tell the caller what to
do rather than what went wrong internally.
