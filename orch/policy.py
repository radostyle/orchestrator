import re
from pathlib import Path

SKIP = {"target", "node_modules", ".git", ".venv", "__pycache__"}
PRIVATE_KEYS = ("BEGIN PRIVATE KEY", "BEGIN RSA PRIVATE KEY")
KEY_PREFIXES = ("AKIA", "ghp_", "xoxb-", "sk-")
ASSIGN = re.compile(r"(?i)\b(password|secret|api_key|token)\b\s*[:=]\s*(['\"])(.*?)\2")
PLACEHOLDERS = {"", "changeme", "password", "secret", "token", "placeholder", "xxx", "redacted"}
PERSONAL = ("email", "phone", "ssn", "ipaddress", "useragent", "cookie", "ip_address", "user_agent")


def scan(root, allowed_text="") -> list:
    return _walk(root, _security)


def compliance(root, allowed_text="") -> list:
    allowed = (allowed_text or "").lower()
    return _walk(root, lambda text, name: _personal(text, name, allowed))


def _security(text, name):
    found = []
    if any(marker in text for marker in PRIVATE_KEYS):
        found.append("private key in " + name)
    if any(re.search(r"(?<![A-Za-z0-9])" + re.escape(prefix), text) for prefix in KEY_PREFIXES):
        found.append("live key in " + name)
    for match in ASSIGN.finditer(text):
        value = match.group(3).strip()
        if value.startswith("${") or value.lower() in PLACEHOLDERS:
            continue
        found.append("hardcoded " + match.group(1).lower() + " in " + name)
        break
    return found


def _personal(text, name, allowed):
    for word in PERSONAL:
        if word in allowed:
            continue
        if re.search(r"\b" + word + r"\b", text, re.I):
            return ["personal data " + word + " in " + name]
    return []


def _walk(root, check):
    root = Path(root)
    if not root.is_dir():
        return []
    violations = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or any(part in SKIP for part in rel.parts):
            continue
        text = path.read_text(errors="replace")
        violations.extend(check(text, rel.as_posix()))
    return violations
