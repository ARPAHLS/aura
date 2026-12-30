"""Look up a parcel, then attempt a change that the tool policy forbids."""

from __future__ import annotations

import argparse
from typing import TypedDict

from aura import agent, configure
from aura.core.constraints import ConstraintViolation
from aura.hosts import MockSkill, SkillwareHost


class Parcel(TypedDict, total=False):
    status: str
    changed: bool


def example():
    from langgraph.graph import END, START, StateGraph

    calls = []

    def lookup(args):
        calls.append("lookup")
        return {"status": "in transit"}

    def redirect(args):
        calls.append("redirect")
        return {"changed": True}

    with agent("parcel-example").session(mode="script") as session:
        host = SkillwareHost(session._session)
        host.register(
            MockSkill(
                "parcels",
                {"lookup": lookup, "redirect": redirect},
                manifest={"deny_tools": ["redirect"]},
            )
        )

        def check(state):
            session.emit("turn.start", {"node": "check"})
            result = host.execute("parcels", "lookup", {"parcel": "demo"})
            session.emit("turn.end", {"node": "check"})
            return {"status": result["status"]}

        def change(state):
            session.emit("turn.start", {"node": "change"})
            try:
                host.execute("parcels", "redirect", {"parcel": "demo"})
            except ConstraintViolation:
                session.emit("turn.end", {"node": "change", "changed": False})
                return {"changed": False}
            raise AssertionError("redirect unexpectedly allowed")

        builder = StateGraph(Parcel)
        builder.add_node("check", check)
        builder.add_node("change", change)
        builder.add_edge(START, "check")
        builder.add_edge("check", "change")
        builder.add_edge("change", END)
        result = builder.compile().invoke({})

    assert calls == ["lookup"] and result == {"status": "in transit", "changed": False}
    return session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true")
    mode.add_argument("--read", metavar="RUN_ID")
    args = parser.parse_args()
    if args.record or args.read:
        from hexagon import Hexagon

        client = Hexagon.local()
    kinds = ("tool.result", "constraint.violated")
    if args.read:
        head = client.external_run(args.read)
        if head["executor"] != "aura-parcel" or head["state"] != "completed":
            parser.error("expected a completed parcel run")
        events = client.external_events(args.read)["events"]
        saved = [e["type"] for e in events if e["type"].startswith("aura.")]
        assert saved == ["aura." + k for k in kinds]
        assert events[-1]["type"] == "run.completed"
        assert events[-1]["data"]["audit"] == "fail"
        print(*saved, "audit=fail")
        return

    configure()
    session = example()
    progress = [e.kind for e in session.get_events() if e.kind in kinds]
    assert progress == list(kinds)
    tools = session.audit_report["scorecard"]["tools"]
    assert tools["calls"] == 1 and tools["denied"] == 1
    assert session.audit_report["verdict"] == "fail"
    print("Dispatched lookup. Blocked redirect. Audit verdict: fail.")
    print(session.exports)
    if args.record:
        run = client.track("aura-parcel", session.session_id)
        run.claim()
        for index, kind in enumerate(progress):
            run.emit(f"step/{index}", "aura." + kind)
        run.finish("completed", {"audit": session.audit_report["verdict"]})
        print(run.id)


if __name__ == "__main__":
    main()
