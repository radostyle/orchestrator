# Testing approach, limitations, and trade-offs

## Testing approach

`python3 -m pytest -q` is the default suite. It uses SQLite in memory or a temp file. It does not call OpenAI, Docker, or a live port.

The tests are split by the boundary they hold.

- **Engine.** The graph walks to release and stops for a human. Ambiguity blocks instead of guessing. A failed check goes to fix and sees the failure text. An unchanged repair counts once. The retry cap safe-stops and does not restart requirement. Revise invalidates only dependents, keeps old artifacts, and grants a new attempt budget. A body that fails the exit gate writes nothing. Brownfield refuses a run with no base, and a failed run does not write back.
- **Checks and policy.** Python, Node, and Maven projects are recognized by their files. Policy and compliance scans fail lint without a model call. The OpenAI client is tested with an injected `post`, so a missing key or a bad payload fails in-process.
- **Workspace and tasks.** Seed skips `target`, `node_modules`, `.git`, `.venv`, and `__pycache__`. Overlay writes only returned files. Task order rejects cycles and shared writes.
- **Dashboard.** The page and the audit trail serve a real run. A release wait counts toward the success rate. A bad revise is rejected. Approve and revise return while later work continues.

`pytest --postgres` runs the same suite against the Docker database. It truncates tables between tests. If Postgres is down, that run skips. It is not the default, because a laptop should be able to test without a daemon.

A live model run is a manual check, not a unit test. The suite proves the gates. It does not prove that a particular model will choose Spring Boot or write a complete diff.

## Limitations

- The engine does not commit or push. Brownfield copies a tree and writes passing files back. Git stays with the human.
- A failed authoring gate ends the run. Implement returning no files is a failed `diff_present` gate, not a repair. That run cannot be revised. Safe-stop is sticky and cannot be cleared.
- The test stage has two meanings. The model reviews the diff against the requirement. The check runner then executes pytest, npm test, or `mvn test`, and tries to start the app. A green review is not a substitute for the command.
- Policy is a file scan, not a data-loss system. It catches private keys, a few token prefixes, hardcoded secrets, and a fixed list of personal-data words. It will miss a renamed field and a secret built at runtime.
- The dashboard has no accounts. The name on an approval or a revise is whatever the caller sends.
- Timestamps are ISO text so both databases can compare them as strings. That is not `timestamptz`.
- SQLite will lock if two connections write at once. Postgres is the shared database. The default tests do not cover concurrent writers.
- Spring checks need a JDK and Maven on `PATH`. A keg-only Homebrew JDK is invisible unless `JAVA_HOME` is set.
- The fake agent ignores the design and writes two Python files. It is for the graph, not for a demo of the model.

## Trade-offs

- **A closed graph instead of a free agent.** The model cannot add a stage, skip release, or approve itself. The cost is that a new kind of work means a schema change, not a prompt change.
- **Repair only for failed checks.** Lint and test can go back to fix. A bad design or an empty diff stops the run. That keeps the audit honest. It also means a missing stack name cannot be patched on the same run.
- **Deterministic scans instead of a model judge for policy.** The same file fails the same way every time, with no extra call. The scan is narrow on purpose.
- **One implement call per task.** Waves respect dependencies and keep each prompt small. The engine merges files afterward, so two tasks can still disagree on a shared path if the task split was wrong.
- **SQLite by default, Postgres when asked.** Local setup is one command. The trigger text has to be written twice. The repository statements stay shared by using `?` placeholders and `RETURNING`.
- **Append-only history.** A replan does not delete the old artifact. The log is longer, and a later stage must read the head, not the first version.
- **Humans at the open decisions.** Ambiguity and release wait. The run is slower, and nothing ships because the model said it was done.
