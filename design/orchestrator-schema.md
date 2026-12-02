# Orchestrator schema

```mermaid
erDiagram
  runs ||--o{ nodes : has
  runs ||--o{ approvals : requests
  runs ||--o{ artifacts : records
  runs ||--o{ decisions : records
  runs ||--o{ events : logs

  nodes ||--o{ node_deps : waits_on
  nodes ||--o{ node_deps : unblocks
  nodes ||--o{ gates : defines
  nodes ||--o{ approvals : gated_by
  nodes ||--o{ artifacts : writes
  nodes ||--o{ decisions : makes
  nodes o|--o{ events : emits

  gates ||--o{ gate_evaluations : judged_by

  artifacts ||--o{ artifact_parents : child
  artifacts ||--o{ artifact_parents : parent
  artifacts o|--o{ decisions : cited_by

  decisions ||--o{ decision_parents : child
  decisions ||--o{ decision_parents : parent

  runs {
    int id PK
    string scenario
    string status
    int safe_stop
    string input_json
    string started_at
    string finished_at
  }
  nodes {
    int id PK
    int run_id FK
    string node_key
    string status
    int attempt
    int max_attempts
    int approval_required
    string on_exhaust
    string started_at
    string finished_at
  }
  node_deps {
    int node_id PK
    int depends_on_id PK
  }
  gates {
    int id PK
    int node_id FK
    string phase
    string gate_key
  }
  gate_evaluations {
    int id PK
    int gate_id FK
    int attempt
    string verdict
    int retryable
    string actor
    string reason
    string evaluated_at
  }
  approvals {
    int id PK
    int run_id FK
    int node_id FK
    string purpose
    string status
    string requested_at
    string decided_at
    string decided_by
    string comment
  }
  artifacts {
    int id PK
    int run_id FK
    int node_id FK
    int version
    string kind
    string body
    string content_hash
    string created_by
    string created_at
  }
  artifact_parents {
    int artifact_id PK
    int parent_artifact_id PK
  }
  decisions {
    int id PK
    int run_id FK
    int node_id FK
    int artifact_id FK
    string summary
    string rationale
    string created_at
  }
  decision_parents {
    int decision_id PK
    int parent_decision_id PK
  }
  events {
    int id PK
    int run_id FK
    int node_id FK
    string event_type
    int attempt
    string actor
    string payload
    string occurred_at
  }
```
