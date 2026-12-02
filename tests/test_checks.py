import sys
import time

from orch.checks import _run, run_check


def test_python_project_lints_tests_and_runs(tmp_path):
    (tmp_path / "shortener.py").write_text(
        "def shorten(url):\n    return url\n\nif __name__ == '__main__':\n    print(shorten('https://example.com'))\n"
    )
    (tmp_path / "test_shortener.py").write_text(
        "from shortener import shorten\n\ndef test_shorten():\n    assert shorten('https://example.com') == 'https://example.com'\n"
    )
    lint = run_check("lint", tmp_path)
    verify = run_check("test", tmp_path)
    assert lint.body["passed"] is True
    assert verify.body["passed"] is True
    assert [item["name"] for item in verify.body["commands"]] == ["pytest", "python shortener.py"]


def test_bad_syntax_fails_lint(tmp_path):
    (tmp_path / "shortener.py").write_text("def (\n")
    result = run_check("lint", tmp_path)
    assert result.body["passed"] is False
    assert result.body["failures"] == ["python syntax check failed"]


def test_node_server_is_linted_tested_and_started(tmp_path):
    (tmp_path / "server.js").write_text(
        "const http = require('http');\n"
        "const port = process.env.PORT;\n"
        "http.createServer((req, res) => res.end('ok')).listen(port);\n"
    )
    (tmp_path / "server.test.js").write_text(
        "const assert = require('node:assert');\n"
        "const test = require('node:test');\n"
        "test('adds', () => assert.equal(1 + 1, 2));\n"
    )
    lint = run_check("lint", tmp_path)
    verify = run_check("test", tmp_path)
    assert lint.body["passed"] is True
    assert verify.body["passed"] is True, verify.body


def test_http_error_still_counts_as_started(tmp_path):
    (tmp_path / "server.js").write_text(
        "const http = require('http');\n"
        "const port = process.env.PORT;\n"
        "http.createServer((req, res) => { res.statusCode = 404; res.end('missing'); }).listen(port);\n"
    )
    (tmp_path / "server.test.js").write_text(
        "const test = require('node:test');\ntest('ok', () => {});\n"
    )
    verify = run_check("test", tmp_path)
    assert verify.body["passed"] is True, verify.body
    assert verify.body["commands"][-1]["output"] == "accepted a request"


def test_python_server_accepts_a_request(tmp_path):
    (tmp_path / "server.py").write_text(
        "import os\n"
        "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
        "class Handler(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200)\n"
        "        self.end_headers()\n"
        "    def log_message(self, *args):\n"
        "        return\n"
        "if __name__ == '__main__':\n"
        "    ThreadingHTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()\n"
    )
    (tmp_path / "test_server.py").write_text("def test_ok():\n    assert True\n")
    verify = run_check("test", tmp_path)
    assert verify.body["passed"] is True, verify.body
    assert verify.body["commands"][-1]["name"] == "python server.py"
    assert verify.body["commands"][-1]["output"] == "accepted a request"


def test_several_python_entry_points_fail(tmp_path):
    (tmp_path / "a.py").write_text("if __name__ == '__main__':\n    print('a')\n")
    (tmp_path / "b.py").write_text("if __name__ == '__main__':\n    print('b')\n")
    (tmp_path / "test_a.py").write_text("def test_ok():\n    assert True\n")
    verify = run_check("test", tmp_path)
    assert "several python entry points" in verify.body["failures"]


def test_spring_boot_uses_maven(tmp_path, monkeypatch):
    (tmp_path / "pom.xml").write_text("<project></project>\n")
    calls = []

    def fake_run(argv, cwd, timeout, env=None):
        calls.append(argv)
        return 0, "ok"

    def fake_smoke(argv, root, commands, failures, label, http, timeout=8):
        calls.append(argv)
        commands.append({"name": label, "code": 0, "output": "accepted a request"})
        assert http is True
        assert timeout == 90
        return True

    monkeypatch.setattr("orch.checks._run", fake_run)
    monkeypatch.setattr("orch.checks._smoke", fake_smoke)
    lint = run_check("lint", tmp_path)
    verify = run_check("test", tmp_path)
    assert lint.body["passed"] is True, lint.body
    assert verify.body["passed"] is True, verify.body
    assert calls[0][-2:] == ["-DskipTests", "compile"]
    assert "test" in calls[1]
    assert calls[2][-1] == "spring-boot:run"


def test_hung_command_is_killed(tmp_path):
    started = time.time()
    code, _ = _run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, 1)
    assert code == 124
    assert time.time() - started < 8
