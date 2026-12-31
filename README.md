# Customer Care Platform

Multi-tenant AI customer care. See [CLAUDE.md](CLAUDE.md) for the rules and
[docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) for the current stage.

You need Docker, [uv](https://docs.astral.sh/uv/), Node 24 and [Ollama](https://ollama.com), with
the models named in `.env.example` (`ollama pull <name>`).

    make setup      # once, after cloning
    make db         # Postgres on port 5433, with migrations applied
    make ollama     # local models, on port 11434
    make backend    # http://localhost:8000/api/health
    make frontend   # http://localhost:5173
    make check      # lint, types and tests

If your `.env` is older than `.env.example`, copy the missing values across before `make db`.
The app connects as a restricted database role, and only migrations and tests use the owner's.
Locally, choose a tenant by sending its ID in the `X-Dev-Tenant-ID` header.
