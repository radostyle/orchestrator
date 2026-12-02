import json
import os
import re
import urllib.error
import urllib.request

from orch.agents import StageContext, StageResult
from orch.tasks import TaskError, task_order

API_URL = "https://api.openai.com/v1/chat/completions"
LISTEN = (
    "A server must listen on PORT only when that file is the entry point. "
    "Python reads os.environ['PORT'], binds 127.0.0.1 or 0.0.0.0, and stays up. "
    "Node reads process.env.PORT. Do not listen at import. "
    "Tests must use port 0, close the server, and exit."
)
SPRING = (
    "If the request asks for Spring Boot, write a Maven project with pom.xml and JUnit tests. "
    "Set server.port=${SERVER_PORT:8080} in application.properties. "
    "Do not add Python or Node files."
)


POLICY = (
    "A private key or a live credential fails the policy gate. "
    "Storing or logging email, phone, ssn, ip address, user agent, or a cookie fails the compliance gate "
    "unless the requirement asked for it. "
)


def _stack(ctx: StageContext) -> str:
    if ctx.scenario == "brownfield":
        return (
            "This is an existing project. Change only the files this work needs and return only those files. "
            "Do not resend unchanged files. "
            "If pom.xml exists, keep Maven and JUnit. Do not add Python or Node files. "
            + LISTEN + " " + POLICY
        )
    return LISTEN + " " + SPRING + " " + POLICY
REQUIRED = {
    "requirement": ("intent", "acceptance", "assumptions", "open_questions"),
    "design": ("api", "decisions"),
    "tasks": ("tasks",),
    "implement": ("files",),
    "fix": ("files",),
    "test": ("passed", "failures"),
    "docs": ("documents",),
    "release": ("risks", "validation", "assumptions", "limitations"),
}


class AgentError(Exception):
    pass


def _redact(text: str) -> str:
    return re.sub(r"sk-[A-Za-z0-9_-]+", "sk-redacted", text)


def _post(url, headers, payload):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = _redact(exc.read().decode(errors="replace")[:300])
        raise AgentError(f"OpenAI HTTP {exc.code}: {detail}") from exc


class OpenAIAgent:
    def __init__(self, api_key=None, model=None, post=None):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not self.api_key:
            raise AgentError("Set OPENAI_API_KEY in the environment or a gitignored .env file")
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-6-luna")
        self.base_url = os.environ.get("OPENAI_BASE_URL", API_URL)
        self.post = post or _post

    def run(self, ctx: StageContext) -> StageResult:
        error = None
        for _ in range(3):
            content = self._complete(ctx, error)
            try:
                return self._parse(ctx, content)
            except AgentError as exc:
                error = str(exc)
        raise AgentError(error or "model did not return a valid stage result")

    def _complete(self, ctx: StageContext, error) -> str:
        payload = {
            "model": self.model,
            "reasoning_effort": "none",
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _system(ctx.node_key)},
                {"role": "user", "content": _user(ctx, error)},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data = self.post(self.base_url, headers, payload)
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AgentError("OpenAI response had no message content") from exc

    def _parse(self, ctx: StageContext, content: str) -> StageResult:
        node_key = ctx.node_key
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise AgentError("model returned invalid json") from exc
        body = data.get("body")
        if not isinstance(body, dict):
            raise AgentError("body must be a json object")
        missing = [field for field in REQUIRED[node_key] if field not in body]
        if missing:
            raise AgentError("missing " + ", ".join(missing))
        if node_key == "test" and not isinstance(body.get("passed"), bool):
            raise AgentError("passed must be a boolean")
        if node_key == "requirement" and not isinstance(body.get("open_questions"), list):
            raise AgentError("open_questions must be a list")
        if ctx.scenario == "brownfield" and node_key == "design":
            impacted = body.get("impacted")
            if not isinstance(impacted, list) or not impacted:
                raise AgentError("missing impacted")
        if node_key == "tasks":
            try:
                task_order(body.get("tasks"))
            except TaskError as exc:
                raise AgentError(str(exc)) from exc
        return StageResult(
            body,
            str(data.get("summary") or ""),
            str(data.get("rationale") or ""),
        )


def _system(node_key: str) -> str:
    fields = ", ".join(REQUIRED[node_key])
    return (
        "You are one stage in a governed software lifecycle. "
        "Reply with a single json object with keys body, summary, and rationale. "
        f"body must include: {fields}. "
        "Do not invent an approval. Do not claim tests ran unless the parent artifacts show results."
    )


def _user(ctx: StageContext, error) -> str:
    approvals = [
        {"purpose": item["purpose"], "status": item["status"], "comment": item.get("comment")}
        for item in ctx.approvals
    ]
    lines = [
        f"stage: {ctx.node_key}",
        f"scenario: {ctx.scenario}",
        f"attempt: {ctx.attempt}",
        "input: " + json.dumps(ctx.input, sort_keys=True),
        "approvals: " + json.dumps(approvals, sort_keys=True),
        "parent artifacts: " + json.dumps(ctx.parents, sort_keys=True),
        _task(ctx),
    ]
    if ctx.files and ctx.node_key in ("requirement", "design", "tasks"):
        lines.append("current files: " + json.dumps(list(ctx.files), sort_keys=True))
    if error:
        lines.append("previous output was rejected: " + error)
    return "\n".join(lines)


def _task(ctx: StageContext) -> str:
    resolved = any(
        item["purpose"] == "resolve_ambiguity" and item["status"] == "approved"
        for item in ctx.approvals
    )
    if ctx.node_key == "requirement":
        if ctx.input.get("ambiguous") and not resolved:
            return (
                "The request is ambiguous and no human interpretation is approved. "
                "Put the unresolved questions in open_questions. Do not guess."
            )
        return "Normalize the request. Leave open_questions empty unless something is still unresolved."
    if ctx.node_key == "design":
        if ctx.scenario == "brownfield":
            return (
                "This is an existing project. Write the API change and the decisions. "
                "body.impacted must list repository paths this change touches, and at least one must already exist. "
                "Name the data flow, not just module names."
            )
        return "Write the API and the decisions."
    if ctx.node_key == "tasks":
        if ctx.scenario == "brownfield":
            return (
                "Break the change into small steps against the existing files. "
                "Each task needs id, title, brief, and depends_on. "
                "depends_on lists task ids that must finish first. Use an empty list when nothing blocks it. "
                "Independent tasks must not write the same files. No cycles. Do not write code. "
                "Change existing files or add tests. Do not rewrite the project. "
                + _stack(ctx)
            )
        return (
            "Break the design into small steps. Each task needs id, title, brief, and depends_on. "
            "depends_on lists task ids that must finish first. Use an empty list when nothing blocks it. "
            "Independent tasks must not write the same files. No cycles. Do not write code. "
            "One task must own the tests and how to start the app. "
            "The runner accepts test_*.py, a real npm test script, or a .test.js file, "
            "and starts scripts.start, server.js, or server.py. "
            + _stack(ctx)
        )
    if ctx.node_key == "implement":
        if ctx.scenario == "brownfield":
            tree = ""
            if ctx.files:
                tree = "Existing files: " + json.dumps(list(ctx.files), sort_keys=True) + " "
            task = ""
            if ctx.task:
                task = "Implement only this task: " + json.dumps(ctx.task, sort_keys=True) + ". "
            return tree + task + _stack(ctx)
        if ctx.task:
            prior = ""
            if ctx.files:
                prior = (
                    "Dependency tasks already produced these files. Do not redo them. "
                    + json.dumps(list(ctx.files), sort_keys=True)
                    + " "
                )
            return (
                prior
                + "Implement only this task: " + json.dumps(ctx.task, sort_keys=True) + ". "
                "Write files for this task only, each with path and content. "
                "If this task owns tests, write a unit test and an integration test. "
                "Python: test_*.py and test_integration_*.py. Java: *Test.java and *IT.java. "
                "If this task owns the API, write openapi.yaml or schema.sql. "
                "If this task owns startup, use scripts.start, server.js, or server.py. "
                + _stack(ctx) + " Do not do the other tasks."
            )
        return (
            "Write the diff as files, each with path and content. "
            "Include openapi.yaml or schema.sql, a unit test, an integration test, and a way to start the app. "
            + _stack(ctx) + " Keep it small enough to review."
        )
    if ctx.node_key == "fix":
        if ctx.scenario == "brownfield":
            return (
                "The existing project failed a check. Return only the files you change. "
                "The file content must differ from the current file. Describing the change is not enough. "
                "Set deleted true to remove a file. Do not resend unchanged files. "
                + _stack(ctx) + " Do not claim the tests ran. "
                "failure: " + (ctx.failure or "unknown") + "\n"
                "current files: " + json.dumps(list(ctx.files), sort_keys=True)
            )
        return (
            "The merged files failed a check. Return the full corrected file set, every file, not a patch. "
            "Changed files must differ from the current content. Describing the change is not enough. "
            "Include openapi.yaml or schema.sql, a unit test, an integration test, and a way to start the app. "
            "Python: server.py with __main__, test_*.py, and test_integration_*.py. "
            "JavaScript: package.json scripts.start and either a real test script or a .test.js file. "
            + _stack(ctx) + " Do not claim the tests ran. "
            "failure: " + (ctx.failure or "unknown") + "\n"
            "current files: " + json.dumps(list(ctx.files), sort_keys=True)
        )
    if ctx.node_key == "test":
        return (
            "Review the implement artifact against the requirement. "
            "Set passed true only if the diff covers the acceptance criteria. "
            "This is a review, not an executed test run."
        )
    if ctx.node_key == "docs":
        rejected = ""
        if ctx.failure:
            rejected = " Previous docs output was rejected: " + ctx.failure + ". "
        return (
            "Write setup notes as files, each with path and content. "
            "Include setup.md. List that path in documents. Do not return a filename without its content. "
            + rejected
        )
    return "Summarize risks, validation, assumptions, and limitations for a human release decision."
