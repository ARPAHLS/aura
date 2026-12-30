"""Look up a parcel, then attempt a change that the tool policy forbids."""

from __future__ import annotations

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


if __name__ == "__main__":
    configure()
    session = example()
    print("Dispatched lookup. Blocked redirect.")
    print("Audit verdict:", session.audit_report["verdict"])
    print("Session ID:", session.session_id)
    print("Session JSONL:", session.exports["jsonl"])
