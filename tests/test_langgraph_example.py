"""Check the optional LangGraph example without a live service."""

import json
from pathlib import Path

import pytest


def test_denied_redirect_is_visible_in_the_export(aura_home):
    pytest.importorskip("langgraph.graph")
    from integrations.langgraph.guarded_node import example

    session = example()
    report = json.loads(Path(session.exports["summary"]).read_text(encoding="utf-8"))[
        "audit_report"
    ]
    assert report["verdict"] == "fail"
    assert report["scorecard"]["tools"]["calls"] == 1
    assert report["scorecard"]["tools"]["denied"] == 1
    assert [
        e.kind
        for e in session.get_events()
        if e.kind in {"tool.call", "tool.result", "constraint.violated"}
    ] == ["tool.call", "tool.result", "constraint.violated"]
