import json
import os

import pytest

from orch.agents import StageContext, select_agent
from orch.env import load_dotenv
from orch.openai_agent import AgentError, OpenAIAgent


def ctx(node_key="requirement"):
    return StageContext(
        run_id=1,
        node_key=node_key,
        attempt=1,
        scenario="ambiguous",
        input={"goal": "make links safer", "ambiguous": True},
        parents={},
        approvals=(),
    )


def test_auto_uses_fake_without_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert type(select_agent()).__name__ == "FakeAgent"


def test_auto_uses_openai_when_the_key_is_set(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    agent = select_agent()
    assert isinstance(agent, OpenAIAgent)
    assert agent.api_key == "sk-test"


def test_default_model_is_the_cheap_one(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    agent = OpenAIAgent(api_key="sk-test", post=lambda *args: None)
    assert agent.model == "gpt-6-luna"


def test_openai_agent_requires_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(AgentError, match="OPENAI_API_KEY"):
        OpenAIAgent()


def test_openai_agent_parses_a_stage_result():
    seen = {}

    def post(url, headers, payload):
        seen["url"] = url
        seen["auth"] = headers["Authorization"]
        seen["payload"] = payload
        body = {
            "intent": "make links safer",
            "acceptance": ["reject non-http"],
            "assumptions": [],
            "open_questions": ["what does safer mean?"],
        }
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"body": body, "summary": "left it open", "rationale": "no approval yet"}
                        )
                    }
                }
            ]
        }

    agent = OpenAIAgent(api_key="sk-test", post=post)
    result = agent.run(ctx())
    assert result.body["open_questions"] == ["what does safer mean?"]
    assert seen["auth"] == "Bearer sk-test"
    assert "sk-test" not in json.dumps(seen["payload"])
    assert "Do not guess" in seen["payload"]["messages"][1]["content"]
    assert seen["payload"]["response_format"] == {"type": "json_object"}


def test_openai_agent_retries_a_bad_shape_then_fails():
    def post(url, headers, payload):
        return {"choices": [{"message": {"content": json.dumps({"body": {}})}}]}

    agent = OpenAIAgent(api_key="sk-test", post=post)
    with pytest.raises(AgentError, match="missing"):
        agent.run(ctx())


def test_dotenv_does_not_override_the_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('OPENAI_API_KEY="from-file"\n')
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    monkeypatch.chdir(tmp_path)
    load_dotenv()
    assert os.environ["OPENAI_API_KEY"] == "from-env"
