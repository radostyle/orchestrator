import os
from dataclasses import dataclass


@dataclass
class StageContext:
    run_id: int
    node_key: str
    attempt: int
    scenario: str
    input: dict
    parents: dict
    approvals: tuple
    task: dict = None
    failure: str = ""
    files: tuple = ()


@dataclass
class StageResult:
    body: dict
    summary: str
    rationale: str


class FakeAgent:
    def __init__(self, test_fails=0):
        self.test_fails = test_fails
        self.calls = []
        self.seen = []

    def run(self, ctx: StageContext) -> StageResult:
        self.calls.append(ctx.node_key)
        if ctx.task:
            self.seen.append(ctx.task.get("id"))
        if ctx.node_key == "requirement":
            return self._requirement(ctx)
        if ctx.node_key == "design":
            return self._design(ctx)
        if ctx.node_key == "tasks":
            return StageResult(
                {
                    "tasks": [
                        {
                            "id": "service",
                            "title": "Service",
                            "brief": "Write shortener.py with shorten and a __main__.",
                            "depends_on": [],
                        },
                        {
                            "id": "tests",
                            "title": "Tests",
                            "brief": "Write test_shortener.py.",
                            "depends_on": ["service"],
                        },
                    ]
                },
                "split the design into two tasks",
                "each task is small enough for one agent",
            )
        if ctx.node_key == "implement":
            return self._implement(ctx)
        if ctx.node_key == "fix":
            return self._implement(ctx)
        if ctx.node_key == "test":
            return self._test()
        if ctx.node_key == "docs":
            return StageResult(
                {
                    "documents": ["setup.md"],
                    "files": [{"path": "setup.md", "content": "# Setup\n\nRun the shortener.\n"}],
                },
                "wrote setup notes",
                "the run has to be reproducible",
            )
        return StageResult(
            {
                "risks": ["code collision"],
                "validation": ["tests passed"],
                "assumptions": ["single writer"],
                "limitations": ["no custom domain"],
            },
            "release is ready for a human",
            "tests passed and the diff is small",
        )

    def _requirement(self, ctx: StageContext) -> StageResult:
        resolved = any(
            item["purpose"] == "resolve_ambiguity" and item["status"] == "approved"
            for item in ctx.approvals
        )
        questions = []
        if ctx.input.get("ambiguous") and not resolved:
            questions = ["what does safer mean?"]
        return StageResult(
            {
                "intent": ctx.input.get("goal", ""),
                "acceptance": ["create link", "redirect", "stats"],
                "assumptions": ["http and https only"],
                "open_questions": questions,
            },
            "normalized the request",
            "separated intent from unresolved questions",
        )

    def _design(self, ctx: StageContext) -> StageResult:
        impacted = ctx.input.get("existing", [])
        if ctx.scenario == "brownfield" and ctx.files:
            impacted = [ctx.files[0]["path"]]
        return StageResult(
            {
                "api": [
                    "POST /v1/links",
                    "GET /{code}",
                    "GET /v1/links/{code}/stats",
                ],
                "decisions": ["sqlite", "302 redirect"],
                "impacted": impacted,
            },
            "chose the API and store",
            "kept analytics off the redirect path",
        )

    def _implement(self, ctx: StageContext) -> StageResult:
        if ctx.scenario == "brownfield" and ctx.files:
            item = next(
                (entry for entry in ctx.files if not entry["path"].rsplit("/", 1)[-1].startswith("test_")),
                ctx.files[0],
            )
            return StageResult(
                {"files": [{"path": item["path"], "content": item["content"] + "\n# expiry\n"}]},
                "changed " + item["path"],
                "left the rest of the tree alone",
            )
        task_id = (ctx.task or {}).get("id")
        service = {
            "path": "shortener.py",
            "content": "def shorten(url):\n    return url\n\nif __name__ == '__main__':\n    print(shorten('https://example.com'))\n",
        }
        test = {
            "path": "test_shortener.py",
            "content": "def test_shorten():\n    assert False\n" if self.test_fails else (
                "from shortener import shorten\n\n"
                "def test_shorten():\n"
                "    assert shorten('https://example.com') == 'https://example.com'\n"
            ),
        }
        integration = {
            "path": "test_integration_shortener.py",
            "content": "from shortener import shorten\n\ndef test_integration_shorten():\n    assert shorten('https://example.com')\n",
        }
        schema = {
            "path": "schema.sql",
            "content": "CREATE TABLE links (code TEXT PRIMARY KEY, destination TEXT NOT NULL);\n",
        }
        if task_id == "tests":
            files = [test, integration, schema]
        elif task_id == "service":
            files = [service]
        else:
            files = [service, test, integration, schema]
        return StageResult(
            {"files": files},
            "wrote " + (task_id or "the service diff"),
            "one task is enough for this agent",
        )

    def _test(self) -> StageResult:
        if self.test_fails > 0:
            self.test_fails -= 1
            return StageResult(
                {"passed": False, "failures": ["redirect status"]},
                "tests failed",
                "the diff did not satisfy the report",
            )
        return StageResult(
            {"passed": True, "failures": []},
            "tests passed",
            "the canned report is green",
        )


def select_agent(name="auto"):
    from orch.openai_agent import AgentError, OpenAIAgent

    if name == "fake":
        return FakeAgent()
    if name == "openai" or (name == "auto" and os.environ.get("OPENAI_API_KEY")):
        return OpenAIAgent()
    if name == "auto":
        return FakeAgent()
    raise AgentError("unknown agent " + name)
