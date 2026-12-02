PRAGMA foreign_keys = ON;

CREATE TABLE runs (
  id INTEGER PRIMARY KEY,
  scenario TEXT NOT NULL CHECK (scenario IN ('greenfield', 'brownfield', 'ambiguous')),
  status TEXT NOT NULL DEFAULT 'running' CHECK (
    status IN ('running', 'blocked', 'succeeded', 'failed', 'stopped', 'rolled_back')
  ),
  safe_stop INTEGER NOT NULL DEFAULT 0 CHECK (safe_stop IN (0, 1)),
  input_json TEXT NOT NULL CHECK (json_valid(input_json)),
  started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  finished_at TEXT,
  CHECK (finished_at IS NULL OR finished_at >= started_at),
  CHECK (
    (status IN ('running', 'blocked') AND finished_at IS NULL)
    OR (status NOT IN ('running', 'blocked') AND finished_at IS NOT NULL)
  )
);

CREATE TABLE nodes (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
  node_key TEXT NOT NULL CHECK (length(node_key) BETWEEN 1 AND 64),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (
    status IN ('pending', 'running', 'blocked', 'succeeded', 'failed', 'stale', 'skipped')
  ),
  attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
  max_attempts INTEGER NOT NULL DEFAULT 1 CHECK (max_attempts BETWEEN 1 AND 30),
  approval_required INTEGER NOT NULL DEFAULT 0 CHECK (approval_required IN (0, 1)),
  on_exhaust TEXT NOT NULL DEFAULT 'safe_stop' CHECK (on_exhaust IN ('safe_stop', 'rollback', 'fallback')),
  started_at TEXT,
  finished_at TEXT,
  UNIQUE (run_id, node_key),
  CHECK (attempt <= max_attempts),
  CHECK (status != 'running' OR started_at IS NOT NULL),
  CHECK (status != 'succeeded' OR finished_at IS NOT NULL),
  CHECK (finished_at IS NULL OR started_at IS NOT NULL)
);

CREATE TABLE node_deps (
  node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
  depends_on_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
  PRIMARY KEY (node_id, depends_on_id),
  CHECK (node_id != depends_on_id)
);

CREATE TABLE gates (
  id INTEGER PRIMARY KEY,
  node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
  phase TEXT NOT NULL CHECK (phase IN ('entry', 'exit')),
  gate_key TEXT NOT NULL CHECK (length(gate_key) BETWEEN 1 AND 64),
  UNIQUE (node_id, phase, gate_key)
);

CREATE TABLE gate_evaluations (
  id INTEGER PRIMARY KEY,
  gate_id INTEGER NOT NULL REFERENCES gates(id) ON DELETE RESTRICT,
  attempt INTEGER NOT NULL CHECK (attempt >= 1),
  verdict TEXT NOT NULL CHECK (verdict IN ('pass', 'fail', 'deny')),
  retryable INTEGER NOT NULL CHECK (retryable IN (0, 1)),
  actor TEXT NOT NULL CHECK (actor IN ('engine', 'human')),
  reason TEXT NOT NULL,
  evaluated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  CHECK (verdict != 'deny' OR retryable = 0),
  UNIQUE (gate_id, attempt)
);

CREATE TABLE approvals (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
  node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
  purpose TEXT NOT NULL CHECK (purpose IN (
    'resolve_ambiguity',
    'release',
    'schema_change',
    'accept_requirement',
    'accept_design',
    'accept_tasks',
    'accept_implement',
    'accept_fix',
    'accept_lint',
    'accept_test',
    'accept_docs'
  )),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
  requested_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  decided_at TEXT,
  decided_by TEXT,
  comment TEXT,
  CHECK (
    (status = 'pending' AND decided_at IS NULL AND decided_by IS NULL)
    OR (
      status IN ('approved', 'rejected')
      AND decided_at IS NOT NULL
      AND decided_by IS NOT NULL
      AND decided_by != 'agent'
      AND decided_at >= requested_at
    )
  )
);

CREATE TABLE artifacts (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
  node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
  version INTEGER NOT NULL CHECK (version >= 1),
  kind TEXT NOT NULL CHECK (
    kind IN ('spec', 'impact_analysis', 'design', 'diff', 'test_report', 'docs', 'release_summary')
  ),
  body TEXT NOT NULL CHECK (json_valid(body)),
  content_hash TEXT NOT NULL CHECK (length(content_hash) = 64),
  created_by TEXT NOT NULL CHECK (created_by IN ('engine', 'agent', 'human')),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
  UNIQUE (node_id, version)
);

CREATE TABLE artifact_parents (
  artifact_id INTEGER NOT NULL REFERENCES artifacts(id) ON DELETE RESTRICT,
  parent_artifact_id INTEGER NOT NULL REFERENCES artifacts(id) ON DELETE RESTRICT,
  PRIMARY KEY (artifact_id, parent_artifact_id),
  CHECK (artifact_id != parent_artifact_id)
);

CREATE TABLE decisions (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
  node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
  artifact_id INTEGER REFERENCES artifacts(id) ON DELETE RESTRICT,
  summary TEXT NOT NULL,
  rationale TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE decision_parents (
  decision_id INTEGER NOT NULL REFERENCES decisions(id) ON DELETE RESTRICT,
  parent_decision_id INTEGER NOT NULL REFERENCES decisions(id) ON DELETE RESTRICT,
  PRIMARY KEY (decision_id, parent_decision_id),
  CHECK (decision_id != parent_decision_id)
);

CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
  node_id INTEGER REFERENCES nodes(id) ON DELETE RESTRICT,
  event_type TEXT NOT NULL CHECK (
    event_type IN (
      'run_started',
      'node_started',
      'node_succeeded',
      'node_failed',
      'gate_evaluated',
      'retry',
      'fallback',
      'rollback',
      'safe_stop',
      'approval_requested',
      'approval_decided',
      'artifact_written',
      'invalidated',
      'replanned'
    )
  ),
  attempt INTEGER CHECK (attempt IS NULL OR attempt >= 0),
  actor TEXT NOT NULL CHECK (actor IN ('engine', 'agent', 'human')),
  payload TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
  occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX nodes_run_status_idx ON nodes(run_id, status);
CREATE INDEX events_run_occurred_idx ON events(run_id, occurred_at);
CREATE INDEX events_type_idx ON events(event_type);
CREATE INDEX approvals_node_status_idx ON approvals(node_id, status);
CREATE INDEX artifacts_node_version_idx ON artifacts(node_id, version);

CREATE TRIGGER runs_safe_stop_sticky
BEFORE UPDATE OF safe_stop ON runs
WHEN OLD.safe_stop = 1 AND NEW.safe_stop = 0
BEGIN
  SELECT RAISE(ABORT, 'safe-stop is sticky');
END;

CREATE TRIGGER node_deps_same_run
BEFORE INSERT ON node_deps
WHEN (
  SELECT run_id FROM nodes WHERE id = NEW.node_id
) IS NOT (
  SELECT run_id FROM nodes WHERE id = NEW.depends_on_id
)
BEGIN
  SELECT RAISE(ABORT, 'dependency crosses runs');
END;

CREATE TRIGGER approvals_same_run
BEFORE INSERT ON approvals
WHEN NEW.run_id IS NOT (SELECT run_id FROM nodes WHERE id = NEW.node_id)
BEGIN
  SELECT RAISE(ABORT, 'approval crosses runs');
END;

CREATE TRIGGER approvals_agent_cannot_decide
BEFORE INSERT ON approvals
WHEN NEW.status != 'pending' OR NEW.decided_by = 'agent'
BEGIN
  SELECT RAISE(ABORT, 'agent cannot decide an approval');
END;

CREATE TRIGGER approvals_no_redecide
BEFORE UPDATE ON approvals
WHEN OLD.status != 'pending'
BEGIN
  SELECT RAISE(ABORT, 'approval is immutable once decided');
END;

CREATE TRIGGER approvals_human_only
BEFORE UPDATE ON approvals
WHEN NEW.decided_by = 'agent' OR NEW.decided_by IS NULL AND NEW.status != 'pending'
BEGIN
  SELECT RAISE(ABORT, 'agent cannot decide an approval');
END;

CREATE TRIGGER nodes_respect_safe_stop
BEFORE UPDATE OF status ON nodes
WHEN NEW.status = 'running'
  AND EXISTS (SELECT 1 FROM runs r WHERE r.id = NEW.run_id AND r.safe_stop = 1)
BEGIN
  SELECT RAISE(ABORT, 'safe-stop is set');
END;

CREATE TRIGGER nodes_deps_before_run
BEFORE UPDATE OF status ON nodes
WHEN NEW.status = 'running'
  AND EXISTS (
    SELECT 1
    FROM node_deps d
    JOIN nodes dep ON dep.id = d.depends_on_id
    WHERE d.node_id = NEW.id
      AND dep.status != 'succeeded'
  )
BEGIN
  SELECT RAISE(ABORT, 'dependencies not succeeded');
END;

CREATE TRIGGER nodes_approval_before_run
BEFORE UPDATE OF status ON nodes
WHEN NEW.status = 'running'
  AND NEW.approval_required = 1
  AND NOT EXISTS (
    SELECT 1 FROM approvals a
    WHERE a.node_id = NEW.id AND a.status = 'approved'
  )
BEGIN
  SELECT RAISE(ABORT, 'human approval required');
END;

CREATE TRIGGER nodes_entry_gates_before_run
BEFORE UPDATE OF status ON nodes
WHEN NEW.status = 'running'
  AND EXISTS (
    SELECT 1
    FROM gates g
    WHERE g.node_id = NEW.id
      AND g.phase = 'entry'
      AND NOT EXISTS (
        SELECT 1
        FROM gate_evaluations ge
        WHERE ge.gate_id = g.id
          AND ge.attempt = NEW.attempt
          AND ge.verdict = 'pass'
      )
  )
BEGIN
  SELECT RAISE(ABORT, 'entry gate not passed');
END;

CREATE TRIGGER nodes_exit_gates_before_succeed
BEFORE UPDATE OF status ON nodes
WHEN NEW.status = 'succeeded'
  AND EXISTS (
    SELECT 1
    FROM gates g
    WHERE g.node_id = NEW.id
      AND g.phase = 'exit'
      AND NOT EXISTS (
        SELECT 1
        FROM gate_evaluations ge
        WHERE ge.gate_id = g.id
          AND ge.attempt = NEW.attempt
          AND ge.verdict = 'pass'
      )
  )
BEGIN
  SELECT RAISE(ABORT, 'exit gate not passed');
END;

CREATE TRIGGER nodes_retry_increments_attempt
BEFORE UPDATE OF status ON nodes
WHEN OLD.status = 'failed' AND NEW.status = 'pending' AND NEW.attempt <= OLD.attempt
BEGIN
  SELECT RAISE(ABORT, 'retry must increment attempt');
END;

CREATE TRIGGER gate_deny_not_by_agent
BEFORE INSERT ON gate_evaluations
WHEN NEW.actor NOT IN ('engine', 'human')
BEGIN
  SELECT RAISE(ABORT, 'agent cannot write a gate verdict');
END;

CREATE TRIGGER gate_approval_pass_requires_human
BEFORE INSERT ON gate_evaluations
WHEN NEW.verdict = 'pass'
  AND EXISTS (
    SELECT 1 FROM gates g
    WHERE g.id = NEW.gate_id AND g.gate_key = 'human_approval'
  )
  AND NOT EXISTS (
    SELECT 1
    FROM approvals a
    JOIN gates g ON g.node_id = a.node_id
    WHERE g.id = NEW.gate_id AND a.status = 'approved'
  )
BEGIN
  SELECT RAISE(ABORT, 'human approval required');
END;

CREATE TRIGGER artifacts_same_run
BEFORE INSERT ON artifacts
WHEN NEW.run_id IS NOT (SELECT run_id FROM nodes WHERE id = NEW.node_id)
BEGIN
  SELECT RAISE(ABORT, 'artifact crosses runs');
END;

CREATE TRIGGER artifact_parents_same_run
BEFORE INSERT ON artifact_parents
WHEN (
  SELECT run_id FROM artifacts WHERE id = NEW.artifact_id
) IS NOT (
  SELECT run_id FROM artifacts WHERE id = NEW.parent_artifact_id
)
BEGIN
  SELECT RAISE(ABORT, 'lineage crosses runs');
END;

CREATE TRIGGER events_append_only_update
BEFORE UPDATE ON events
BEGIN
  SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER events_append_only_delete
BEFORE DELETE ON events
BEGIN
  SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER artifacts_append_only_update
BEFORE UPDATE ON artifacts
BEGIN
  SELECT RAISE(ABORT, 'artifacts are append-only');
END;

CREATE TRIGGER artifacts_append_only_delete
BEFORE DELETE ON artifacts
BEGIN
  SELECT RAISE(ABORT, 'artifacts are append-only');
END;

CREATE TRIGGER gate_evaluations_append_only_update
BEFORE UPDATE ON gate_evaluations
BEGIN
  SELECT RAISE(ABORT, 'gate evaluations are append-only');
END;

CREATE TRIGGER gate_evaluations_append_only_delete
BEFORE DELETE ON gate_evaluations
BEGIN
  SELECT RAISE(ABORT, 'gate evaluations are append-only');
END;

CREATE VIEW ready_nodes AS
SELECT n.id, n.run_id, n.node_key, n.attempt
FROM nodes n
JOIN runs r ON r.id = n.run_id
WHERE n.status = 'pending'
  AND r.status = 'running'
  AND r.safe_stop = 0
  AND n.attempt < n.max_attempts
  AND NOT EXISTS (
    SELECT 1
    FROM node_deps d
    JOIN nodes dep ON dep.id = d.depends_on_id
    WHERE d.node_id = n.id
      AND dep.status != 'succeeded'
  )
  AND NOT EXISTS (
    SELECT 1 FROM approvals a
    WHERE a.node_id = n.id AND a.status = 'pending'
  )
  AND NOT EXISTS (
    SELECT 1
    FROM node_deps d
    JOIN approvals a ON a.node_id = d.depends_on_id
    WHERE d.node_id = n.id
      AND a.purpose LIKE 'accept_%'
      AND a.status != 'approved'
  )
  AND (
    n.approval_required = 0
    OR EXISTS (
      SELECT 1 FROM approvals a
      WHERE a.node_id = n.id AND a.status = 'approved'
    )
  );

CREATE VIEW node_head AS
SELECT n.id AS node_id, a.id AS artifact_id, a.version, a.kind
FROM nodes n
JOIN artifacts a ON a.node_id = n.id
WHERE a.version = (
  SELECT MAX(a2.version) FROM artifacts a2 WHERE a2.node_id = n.id
);

CREATE VIEW stale_lineage AS
SELECT
  child.id AS artifact_id,
  child.node_id,
  parent.id AS parent_artifact_id,
  parent.node_id AS parent_node_id
FROM artifact_parents ap
JOIN artifacts child ON child.id = ap.artifact_id
JOIN artifacts parent ON parent.id = ap.parent_artifact_id
WHERE EXISTS (
  SELECT 1
  FROM artifacts newer
  WHERE newer.node_id = parent.node_id
    AND newer.version > parent.version
);

CREATE VIEW run_metrics AS
SELECT
  r.id AS run_id,
  r.scenario,
  r.status,
  CASE
    WHEN r.status = 'succeeded' THEN 1
    WHEN r.status = 'blocked' AND EXISTS (
      SELECT 1 FROM approvals a
      WHERE a.run_id = r.id AND a.purpose = 'release' AND a.status = 'pending'
    ) THEN 1
    ELSE 0
  END AS success,
  (
    SELECT COUNT(*) FROM events e
    WHERE e.run_id = r.id AND e.event_type = 'retry'
  ) AS retries,
  (
    SELECT COUNT(*) FROM events e
    WHERE e.run_id = r.id AND e.event_type = 'rollback'
  ) AS rollbacks,
  CASE
    WHEN r.finished_at IS NULL THEN NULL
    ELSE CAST((julianday(r.finished_at) - julianday(r.started_at)) * 86400000 AS INTEGER)
  END AS e2e_latency_ms
FROM runs r;

CREATE VIEW node_recovery AS
SELECT
  f.run_id,
  f.node_id,
  f.occurred_at AS failed_at,
  (
    SELECT MIN(s.occurred_at)
    FROM events s
    WHERE s.node_id = f.node_id
      AND s.event_type = 'node_succeeded'
      AND s.occurred_at > f.occurred_at
  ) AS recovered_at
FROM events f
WHERE f.event_type = 'node_failed';

CREATE VIEW mttr AS
SELECT
  run_id,
  AVG((julianday(recovered_at) - julianday(failed_at)) * 86400000) AS mttr_ms
FROM node_recovery
WHERE recovered_at IS NOT NULL
GROUP BY run_id;
