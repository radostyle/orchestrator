from pathlib import Path

SKIP = {"node_modules", ".venv", "__pycache__", ".git", "target"}
SCHEMA_NAMES = {"openapi.yaml", "openapi.yml", "openapi.json", "schema.sql"}


def missing_outputs(root: Path) -> list[str]:
    root = Path(root)
    if not root.is_dir():
        return ["missing api schema", "missing unit test", "missing integration test"]
    files = _files(root)
    missing = []
    if not any(path.name in SCHEMA_NAMES for path in files):
        missing.append("missing api schema")
    if not any(_unit(path) for path in files):
        missing.append("missing unit test")
    if not any(_integration(path) for path in files):
        missing.append("missing integration test")
    return missing


def docs_ready(body: dict) -> bool:
    return any(_markdown(item) for item in body.get("files") or [])


def _files(root: Path):
    found = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if any(part in SKIP or part.startswith(".") for part in parts):
            continue
        found.append(path)
    return found


def _unit(path: Path) -> bool:
    name = path.name
    if _integration(path):
        return False
    return (
        (name.startswith("test_") and name.endswith(".py"))
        or (name.endswith("Test.java") and "IT" not in name)
        or (name.endswith(".test.js") and "integration" not in name)
    )


def _integration(path: Path) -> bool:
    name = path.name
    return (
        name.startswith("test_integration")
        or name.endswith("IT.java")
        or name.endswith("IntegrationTest.java")
        or "integration" in name and name.endswith(".test.js")
    )


def _markdown(item) -> bool:
    if not isinstance(item, dict):
        return False
    path = str(item.get("path") or "")
    content = item.get("content") or ""
    return path.endswith(".md") and bool(str(content).strip())
