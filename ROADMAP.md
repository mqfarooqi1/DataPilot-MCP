# Roadmap

What is built, what is next, and what is deliberately not promised. Nothing is
listed as done unless its tests run in CI.

## Shipped

**Phase 1 — database intelligence**

- Read-only SQLite connections and a read-only transaction default for PostgreSQL
- Schema discovery: tables, views, columns, types, keys, indexes, constraints,
  relationships, row-count estimates
- SQL validation on a parsed syntax tree, with a self-describing policy
- Query execution with row limits, truncation reporting and real timeouts
- Column and table profiling computed in the database, with quality findings
- Twelve core MCP tools, three generated per table, three prompts
- CLI: `serve`, `doctor`, `tools`, `database test`, `database inspect`
- 114 tests, including an adversarial SQL corpus

## Next

**Phase 2 — analysis**

- Group-by, cross-tabulation and correlation helpers that keep the computation
  in SQL
- Time-series summarisation and trend detection
- Relationship inference where foreign keys were never declared, reported as a
  hypothesis with its evidence rather than as fact

**Phase 3 — charts and exports**

- Chart generation with type recommended from the data's shape
- CSV, JSON, Parquet and Excel export into a sandboxed directory with TTL
- Artifact listing and cleanup

**Phase 4 — multi-agent workspaces and memory**

- Agent registry and isolated workspaces
- Task lifecycle, dependencies and leases
- Structured handoffs that carry context between agents
- Memory scoped to agent, task, project and session
- Optimistic concurrency with version conflict detection

A note on scope: agent isolation here means **conflict prevention, not access
control**. Any client that can reach this server can claim any agent id. Until
the server has per-agent credentials, isolation stops agents corrupting each
other by accident; it does not stop a hostile one. That will be stated in the
tool descriptions, not just the docs.

**Phase 5 — hardening**

- PostgreSQL integration tests in CI against a service container
- Docker image and compose file, actually built in CI rather than written and
  hoped for
- Performance tests against a wide schema and a large table

## Not planned

- **Write access.** Every layer here assumes read-only. Adding writes would
  mean redesigning the safety model, not adding a flag.
- **An embedded LLM.** Tools stay model-agnostic; the agent brings its own.
