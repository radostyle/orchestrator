# SDLC

```mermaid
flowchart TD
  start([Run]) --> req[Requirement]
  req --> amb{Ambiguous?}
  amb -->|yes| h1[Human: pick interpretation]
  h1 --> req
  amb -->|no, spec schema ok| design[Design]
  design -->|ADR + API contract| sync{sync}

  sync --> impl[Implement]
  sync --> docs[Docs]

  impl --> test[Test]
  test -->|fail, budget left| impl
  test -->|fail, budget spent| stop([Safe-stop])
  test -->|pass| join{join}
  docs --> join

  join --> rel[Release readiness]
  rel --> h2{Human approval}
  h2 -->|approve| done([Done])
  h2 -->|reject| rb[Rollback diff] --> stop

  change[Upstream artifact changed] -.->|mark dependents stale, rerun only those| req
  change -.-> design
  change -.-> impl
```

The `implement` to `test` edge is the only retry. `docs` runs in parallel with that loop. `release` cannot start until both have exited. A spec change does not restart the chain. It invalidates nodes that read the old artifact.
