import argparse
import json
import os
import sys
from pathlib import Path

from orch.agents import select_agent
from orch.db import IntegrityError, connect
from orch.engine import Engine, OrchestratorError
from orch.env import load_dotenv
from orch.openai_agent import AgentError


def main(argv=None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="orch")
    parser.add_argument("--db", default="orch.sqlite")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--agent", choices=["auto", "fake", "openai"], default="auto")
    parser.add_argument("--workspace", default="workspaces")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run")
    run_p.add_argument("scenario")

    resume_p = sub.add_parser("resume")
    resume_p.add_argument("run_id", type=int)

    status_p = sub.add_parser("status")
    status_p.add_argument("run_id", type=int)

    revise_p = sub.add_parser("revise")
    revise_p.add_argument("run_id", type=int)
    revise_p.add_argument("node")
    revise_p.add_argument("body")
    revise_p.add_argument("--by", required=True)

    approve_p = sub.add_parser("approve")
    approve_p.add_argument("run_id", type=int)
    approve_p.add_argument("purpose")
    approve_p.add_argument("--by", required=True)
    approve_p.add_argument("--reject", action="store_true")
    approve_p.add_argument("--comment", default=None)

    dash_p = sub.add_parser("dashboard")
    dash_p.add_argument("--port", type=int, default=8765)
    dash_p.add_argument("--no-browser", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "dashboard":
        from orch.dashboard import serve
        serve(_target(args), args.port, open_browser=not args.no_browser, workspace_root=args.workspace, agent=args.agent)
        return 0
    engine = Engine(connect(_target(args)), select_agent(args.agent), args.workspace)
    try:
        if args.cmd == "run":
            data = json.loads(Path(args.scenario).read_text())
            run_id = engine.start(data["scenario"], data["input"], approvals=data.get("approvals"))
            engine.drive(run_id)
            _print_status(engine, run_id)
        elif args.cmd == "resume":
            engine.resume(args.run_id)
            _print_status(engine, args.run_id)
        elif args.cmd == "status":
            _print_status(engine, args.run_id)
        elif args.cmd == "revise":
            engine.revise(args.run_id, args.node, json.loads(Path(args.body).read_text()), by=args.by)
            engine.drive(args.run_id)
            _print_status(engine, args.run_id)
        else:
            engine.approve(
                args.run_id,
                args.purpose,
                args.by,
                reject=args.reject,
                comment=args.comment,
            )
            _print_status(engine, args.run_id)
    except (OrchestratorError, AgentError, IntegrityError, KeyError, json.JSONDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 2
    status = engine.status(_run_id(args, engine))["run"]["status"]
    if status in ("failed", "stopped", "rolled_back"):
        return 1
    return 0


def _target(args) -> str:
    return args.database_url or args.db


def _run_id(args, engine) -> int:
    if args.cmd == "run":
        return engine.repo.latest_run_id()
    return args.run_id


def _print_status(engine, run_id: int) -> None:
    snap = engine.status(run_id)
    print(f"{run_id} {snap['run']['status']}")
    for node in snap["nodes"]:
        print(f"{node['node_key']} {node['status']}")
    for approval in snap["approvals"]:
        print(f"approval {approval['purpose']} {approval['status']}")
