# Customer Care Platform

Multi-tenant AI customer care. See [CLAUDE.md](CLAUDE.md) for the rules and
[docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) for the current stage.

You need Docker, [uv](https://docs.astral.sh/uv/) and Node 24.

    make setup      # once, after cloning
    make db         # Postgres on port 5433, with migrations applied
    make backend    # http://localhost:8000/api/health
    make frontend   # http://localhost:5173
    make check      # lint, types and tests
