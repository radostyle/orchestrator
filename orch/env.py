import os
from pathlib import Path


def load_dotenv() -> None:
    roots = (Path.cwd(), Path(__file__).resolve().parents[1])
    seen = set()
    for root in roots:
        path = root / ".env"
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))
