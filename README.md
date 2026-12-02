make start

Opens the dashboard on a local SQLite file with the fake agent. No API key and no Docker. The empty database seeds three example runs. Audit and Docs are in the header.

![Dashboard waiting at the release gate](docs/images/dashboard.png)

[Setup](docs/setup.md). [Architecture](docs/architecture.md). [Engineering output](docs/engineering-output.md). [Testing](docs/testing.md).

make live

Starts Postgres, then the dashboard with the live model. Copy `.env.example` to `.env` and set `OPENAI_API_KEY`. Spring checks need `JAVA_HOME` and Maven.

make test
