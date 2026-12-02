# Setup instructions

Python 3.10 or newer. Run the commands from the repository root.

## Local dashboard

No API key and no Docker. The fake agent writes a canned shortener so the graph can be walked.

```bash
python3 -m orch --agent fake dashboard
```

Open http://127.0.0.1:8765/. An empty `orch.sqlite` is seeded with three example runs. Audit is in the header. Stop the process with Ctrl-C.

The database file and `workspaces/` are gitignored.

## Tests

```bash
python3 -m pytest -q
```

The default suite uses SQLite in memory. It does not call the network.

## Live model

Copy a gitignored env file and set the key. The process reads `OPENAI_API_KEY` from the environment or from `.env` in the repo root. It does not read the key from code.

```bash
printf 'OPENAI_API_KEY=\n' > .env
python3 -m orch --agent openai dashboard
```

`--agent auto` uses OpenAI when the key is set, and the fake agent when it is not. The default model is `gpt-6-luna`. Override it with `OPENAI_MODEL`.

## Postgres

Install the driver once, then start the database.

```bash
python3 -m pip install 'psycopg[binary]>=3.2'
docker-compose up -d
```

The compose file publishes Postgres 16 on port 5432 as user `orch`, database `orch`. The password in that file is a local default, not a production secret.

```bash
python3 -m orch --agent fake \
  --database-url postgresql://orch:orch@127.0.0.1:5432/orch \
  dashboard
```

`DATABASE_URL` is the same flag. If it is set, it wins over `--db`.

```bash
python3 -m pytest -q --postgres
```

That reruns the suite against the Docker database. If the container is down, those tests skip.

## Spring checks

A run that writes Maven needs a JDK and Maven on the path. Homebrew's OpenJDK is keg-only, so export it before starting the dashboard or a live run.

```bash
export JAVA_HOME=/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home
export PATH="$JAVA_HOME/bin:/opt/homebrew/opt/maven/bin:$PATH"
```

Python and Node checks use the interpreters already on `PATH`. They do not need Java.
