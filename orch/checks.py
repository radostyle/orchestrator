import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from orch.agents import StageResult
from orch.policy import compliance, scan

SKIP = {"node_modules", ".venv", "__pycache__", ".git"}


def run_check(kind: str, workspace: Path, allowed_text="") -> StageResult:
    workspace = Path(workspace)
    if kind == "lint":
        return _report(_lint(workspace, allowed_text), "lint")
    if kind == "test":
        return _report(_verify(workspace), "test")
    raise ValueError("unknown check " + kind)


def _report(outcome, name: str) -> StageResult:
    ok, failures, commands = outcome[:3]
    policy = outcome[3] if len(outcome) > 3 else []
    compliance_hits = outcome[4] if len(outcome) > 4 else []
    summary = name + (" passed" if ok else " failed")
    rationale = failures[0] if failures else "the workspace check exited clean"
    body = {"passed": ok, "failures": failures, "commands": commands}
    if name == "lint":
        body["policy"] = policy
        body["compliance"] = compliance_hits
    return StageResult(body, summary, rationale)


def _lint(root: Path, allowed_text=""):
    failures = []
    commands = []
    if not root.is_dir():
        failures.append("workspace is missing")
    elif (root / "pom.xml").is_file():
        code, out = _run(["mvn", "-q", "-f", str(root / "pom.xml"), "-DskipTests", "compile"], root, 300)
        commands.append(_cmd("mvn compile", code, out))
        if code != 0:
            failures.append("mvn compile failed")
    else:
        py = _sources(root, ".py")
        js = _sources(root, ".js")
        if not py and not js:
            failures.append("no source files")
        if py:
            code, out = _run([sys.executable, "-m", "py_compile", *map(str, py)], root, 30)
            commands.append(_cmd("py_compile", code, out))
            if code != 0:
                failures.append("python syntax check failed")
        if js:
            for path in js:
                code, out = _run(["node", "--check", str(path)], root, 30)
                commands.append(_cmd("node --check " + path.name, code, out))
                if code != 0:
                    failures.append(path.name + " failed node --check")
    violations = scan(root, allowed_text) if root.is_dir() else []
    compliance_hits = compliance(root, allowed_text) if root.is_dir() else []
    commands.append(_cmd("policy", 1 if violations else 0, "\n".join(violations)))
    commands.append(_cmd("compliance", 1 if compliance_hits else 0, "\n".join(compliance_hits)))
    failures.extend(violations)
    failures.extend(compliance_hits)
    return not failures, failures, commands, violations, compliance_hits


def _verify(root: Path):
    if not root.is_dir():
        return False, ["workspace is missing"], []
    failures = []
    commands = []
    if (root / "pom.xml").is_file():
        code, out = _run(["mvn", "-q", "-f", str(root / "pom.xml"), "test"], root, 300)
        commands.append(_cmd("mvn test", code, out))
        if code != 0:
            failures.append("mvn test failed")
        _smoke(
            ["mvn", "-q", "-f", str(root / "pom.xml"), "spring-boot:run"],
            root,
            commands,
            failures,
            "mvn spring-boot:run",
            http=True,
            timeout=90,
        )
        return not failures, failures, commands
    pkg = _package(root)
    if pkg is not None:
        code, out = _run(["npm", "install", "--silent"], root, 180)
        commands.append(_cmd("npm install", code, out))
        if code != 0:
            return False, ["npm install failed"], commands
    tested = _run_tests(root, pkg, commands, failures)
    if not tested:
        failures.append("no tests")
    ran = _run_app(root, pkg, commands, failures)
    if not ran:
        failures.append("nothing to run")
    return not failures, failures, commands


def _run_tests(root, pkg, commands, failures) -> bool:
    tests = [path for path in _sources(root, ".py") if path.name.startswith("test_") or path.name.endswith("_test.py")]
    if tests:
        code, out = _run(
            [sys.executable, "-m", "pytest", "-q", "--rootdir", str(root), str(root)],
            root,
            60,
        )
        commands.append(_cmd("pytest", code, out))
        if code != 0:
            failures.append("pytest failed")
        return True
    script = (pkg or {}).get("scripts", {}).get("test")
    if isinstance(script, str) and script and "no test specified" not in script:
        env = os.environ.copy()
        env["PORT"] = str(_free_port())
        code, out = _run(["npm", "test", "--silent"], root, 60, env)
        commands.append(_cmd("npm test", code, out))
        if code != 0:
            failures.append("npm test failed")
        return True
    js_tests = [path for path in _sources(root, ".js") if ".test." in path.name]
    if js_tests:
        code, out = _run(["node", "--test", *map(str, js_tests)], root, 60)
        commands.append(_cmd("node --test", code, out))
        if code != 0:
            failures.append("node --test failed")
        return True
    return False


def _run_app(root, pkg, commands, failures) -> bool:
    start = (pkg or {}).get("scripts", {}).get("start")
    if isinstance(start, str) and start:
        return _smoke(["npm", "start"], root, commands, failures, "npm start", http=True)
    server = root / "server.js"
    if not server.exists():
        server = root / "src" / "server.js"
    if server.exists():
        return _smoke(["node", str(server)], root, commands, failures, "node server", http=True)
    main, error = _python_entry(root)
    if error:
        failures.append(error)
        return True
    if main is not None:
        return _smoke([sys.executable, str(main)], root, commands, failures, "python " + main.name, http=True)
    return False


def _smoke(argv, root, commands, failures, label, http, timeout=8) -> bool:
    env = os.environ.copy()
    port = _free_port() if http else None
    if port is not None:
        env["PORT"] = str(port)
        env["SERVER_PORT"] = str(port)
    proc = subprocess.Popen(
        argv,
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    chunks = []
    threading.Thread(target=lambda: chunks.append(proc.stdout.read()), daemon=True).start()
    output = ""
    ok = False
    try:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if http and _http_ok(port):
                ok = True
                output = "accepted a request"
                break
            if proc.poll() is not None:
                ok = proc.returncode == 0
                output = "".join(chunks)
                break
            time.sleep(0.1)
        else:
            output = "did not start"
    finally:
        _kill(proc)
    commands.append(_cmd(label, 0 if ok else 1, output))
    if not ok:
        failures.append(label + " failed")
    return True


def _http_ok(port) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=0.3) as response:
            response.read(200)
        return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _kill(proc) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=3)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _package(root: Path):
    path = root / "package.json"
    if not path.exists():
        return None
    import json

    return json.loads(path.read_text())


def _python_entry(root: Path):
    for name in ("server.py", "src/server.py"):
        path = root / name
        if path.is_file():
            return path, None
    mains = []
    for path in _sources(root, ".py"):
        if path.name.startswith("test_") or path.name.endswith("_test.py"):
            continue
        if "__main__" in path.read_text(errors="replace"):
            mains.append(path)
    if len(mains) == 1:
        return mains[0], None
    if len(mains) > 1:
        return None, "several python entry points"
    return None, None


def _sources(root: Path, suffix: str):
    found = []
    for path in root.rglob("*" + suffix):
        if any(part in SKIP or part.startswith(".") for part in path.relative_to(root).parts):
            continue
        found.append(path)
    return found


def _run(argv, cwd, timeout, env=None):
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return 127, str(exc)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill(proc)
        return 124, _text(exc.stdout) or "timed out"
    return proc.returncode, out or ""


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)


def _cmd(name, code, output):
    text = output or ""
    if len(text) > 1500:
        text = text[-1500:]
    return {"name": name, "code": code, "output": text}
