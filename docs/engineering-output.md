# Engineering output generation

Item 5 is what a run must emit, not a writeup about the orchestrator.

A release cannot start unless the workspace holds all four:

- Application code the check runner can start.
- An API or schema file: `openapi.yaml`, `openapi.yml`, `openapi.json`, or `schema.sql`.
- A unit test and an integration test. Python uses `test_*.py` and `test_integration_*.py`. Java uses `*Test.java` and `*IT.java`.
- A documentation file. The docs stage must return `setup.md` or another markdown file with content, and that file is written into the workspace.

The test gate adds `missing api schema`, `missing unit test`, or `missing integration test` to the failure list. That sends the run through fix. A docs artifact that only names a file, with no content, fails `docs_present`.

The live prompt tells implement, fix, and docs to write those files. The fake agent writes them so the graph tests still reach release.
