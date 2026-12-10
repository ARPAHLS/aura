"""Resource leases at egress: arbitration between agent sessions."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import itertools
import json
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext, suppress
from pathlib import Path
from typing import Literal, TypeGuard

import pytest

from aura import SessionRun, agent, configure
from aura.config import ResourceSettings, get_config
from aura.core.constraints import ConstraintViolation
from aura.core.errors import SessionClosedError
from aura.core.payload_redaction import redact_payload
from aura.core.resources import (
    EgressLease,
    FileBackend,
    Granted,
    LeaseRequest,
    LeaseRule,
    MemoryBackend,
    ResourceArbitrator,
    begin_egress_lease,
    parse_lease_rules,
    resource_key,
    resource_state,
)
from aura.hosts import MockSkill, SkillwareHost
from aura.membrane import egress
from aura.membrane.egress import guarded_tool_call, guarded_tool_call_async
from tests.resource_helpers import FakeClock, lease_rule

CALL_RULE = lease_rule()
TURN_RULE = lease_rule(scope="turn")
WAIT_RULE = lease_rule(scope="turn", on_conflict="block_and_wait")
READ_RULE = lease_rule(tool="read_file", mode="shared", scope="turn")
TOKEN_LIMIT: dict[str, object] = {"type": "max_tokens_per_step", "limit": 100}


def ok() -> dict[str, bool]:
    return {"ok": True}


def boom() -> object:
    raise RuntimeError("disk full")


@pytest.fixture
def fast_waits(aura_home: Path) -> None:
    configure(resources={"poll_interval_seconds": 0.01, "max_wait_seconds": 5})


@contextmanager
def sessions(*names: str, rules: list[dict[str, object]]) -> Iterator[list[SessionRun]]:
    """Open one session per name, in order, so earlier names have the older rank."""
    with ExitStack() as stack:
        yield [
            stack.enter_context(agent(name).session(export=False, rules=rules)) for name in names
        ]


def edit(
    run: SessionRun,
    path: str = "src/a.py",
    *,
    tool: str = "edit_file",
    execute: Callable[[], object] = ok,
) -> object:
    return guarded_tool_call(run._session, tool=tool, args={"path": path}, execute=execute)


def kinds(run: SessionRun) -> list[str]:
    return [event.kind for event in run.get_events()]


def payloads(run: SessionRun, kind: str) -> list[dict[str, object]]:
    return [event.payload for event in run.get_events() if event.kind == kind]


def locked(result: object) -> TypeGuard[dict[str, object]]:
    return isinstance(result, dict) and result.get("error") == "RESOURCE_LOCKED"


def wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.005)


class GatedCall:
    """A tool call on its own thread that blocks inside execute until ``finish()``."""

    def __init__(self, run: SessionRun) -> None:
        self._entered = threading.Event()
        self._go = threading.Event()
        self._results: list[object] = []

        def execute() -> dict[str, bool]:
            self._entered.set()
            assert self._go.wait(5), "gate never opened"
            return {"ok": True}

        self._thread = threading.Thread(
            target=lambda: self._results.append(edit(run, execute=execute))
        )
        self._thread.start()
        assert self._entered.wait(5), "call never reached execute"

    def finish(self) -> object:
        self._go.set()
        self._thread.join(5)
        assert not self._thread.is_alive(), "call still running"
        return self._results[0]


# Rules, keys and settings


@pytest.mark.parametrize(
    ("rules", "covered"),
    [
        pytest.param([], False, id="no-lease-rule"),
        pytest.param([lease_rule(tool="deploy")], False, id="rule-for-another-tool"),
        pytest.param([CALL_RULE], True, id="rule-names-the-tool"),
        pytest.param([lease_rule(tool="fs")], True, id="rule-names-the-skill"),
        pytest.param(
            [lease_rule(tool="fs", key_arg="other"), CALL_RULE], True, id="tool-rule-beats-skill"
        ),
    ],
)
def test_which_calls_a_rule_covers(
    aura_home: Path, rules: list[dict[str, object]], covered: bool
) -> None:
    with sessions("plain", rules=rules) as (run,):
        result = guarded_tool_call(
            run._session, tool="edit_file", skill_id="fs", args={"path": "src/a.py"}, execute=ok
        )
        assert result == {"ok": True}

    egress_kinds = [k for k in kinds(run) if k.startswith(("tool.", "resource."))]
    expected = ["tool.intent", "tool.call", "tool.result"]
    if covered:  # the edit_file rule's key_arg is present, so a lease is taken, never skipped
        expected = [
            "tool.intent",
            "tool.call",
            "resource.acquired",
            "tool.result",
            "resource.released",
        ]
    assert egress_kinds == expected
    assert ("resources" in payloads(run, "session.open")[0]["spectrum"]) is bool(rules)


TICKET_RULE = lease_rule(key_arg="id", prefix="ticket:")
SECRET_RULE = lease_rule(key_arg="api_key", prefix="cred:")
SECRET_DIGEST = hashlib.sha256(b"plainvalue-123").hexdigest()[:32]


@pytest.mark.parametrize(
    ("rule", "root", "args", "expected"),
    [
        pytest.param(CALL_RULE, ".", {"path": "./src/a.py"}, "file:src/a.py", id="dot-slash"),
        pytest.param(CALL_RULE, ".", {"path": "src/a.py"}, "file:src/a.py", id="plain"),
        pytest.param(CALL_RULE, ".", {"path": "src/../src/a.py"}, "file:src/a.py", id="dot-dot"),
        pytest.param(CALL_RULE, ".", {"path": "SRC/A.py"}, "file:src/a.py", id="case-alias"),
        pytest.param(
            CALL_RULE, ".", {"path": "cafe\u0301.py"}, "file:caf\u00e9.py", id="unicode-alias"
        ),
        pytest.param(
            CALL_RULE, "src", {"path": "a.py"}, "file:src/a.py", id="same-file-other-root"
        ),
        pytest.param(
            CALL_RULE, "other", {"path": "src/a.py"}, "file:other/src/a.py", id="other-project"
        ),
        pytest.param(
            CALL_RULE,
            ".",
            {"path": "../elsewhere.py"},
            "file:../elsewhere.py",
            id="outside-project",
        ),
        pytest.param(CALL_RULE, ".", {}, None, id="missing-key-arg"),
        pytest.param(CALL_RULE, ".", {"path": None}, None, id="null-key-arg"),
        pytest.param(TICKET_RULE, ".", {"id": 42}, "ticket:42", id="no-file"),
        pytest.param(TICKET_RULE, ".", {"id": "ABC-1"}, "ticket:ABC-1", id="non-file-keeps-case"),
        pytest.param(
            SECRET_RULE,
            ".",
            {"api_key": "plainvalue-123"},
            f"cred:sha256:{SECRET_DIGEST}",
            id="secret-arg-is-hashed",
        ),
    ],
)
def test_resource_key(
    tmp_path: Path,
    rule: dict[str, object],
    root: str,
    args: dict[str, object],
    expected: str | None,
) -> None:
    """``file:`` expectations are relative to tmp_path; the key is the absolute, folded path."""
    if expected is not None and expected.startswith("file:"):
        absolute = (tmp_path / expected.removeprefix("file:")).resolve().as_posix()
        expected = "file:" + unicodedata.normalize("NFC", absolute).casefold()
    assert resource_key(LeaseRule.from_dict(rule), args, tmp_path / root) == expected


@pytest.mark.parametrize(
    ("args", "runs"),
    [
        pytest.param({}, True, id="absent"),
        pytest.param({"path": None}, True, id="null-optional-arg"),
        pytest.param({"path": ["a.py", "b.py"]}, False, id="list"),
        pytest.param({"path": {"name": "a.py"}}, False, id="dict"),
        pytest.param({"path": 1.5}, False, id="float"),
        pytest.param({"path": True}, False, id="bool"),
        pytest.param({"path": ""}, False, id="empty"),
        pytest.param({"path": "a\x00b.py"}, False, id="nul-byte"),
    ],
)
def test_key_arg_validation(aura_home: Path, args: dict[str, object], runs: bool) -> None:
    ran: list[str] = []

    def execute() -> dict[str, bool]:
        ran.append("edit")
        return {"ok": True}

    with sessions("keys-a", rules=[CALL_RULE]) as (run,):
        result = guarded_tool_call(run._session, tool="edit_file", args=args, execute=execute)

    assert bool(ran) is runs
    assert "resource.acquired" not in kinds(run)
    assert run.audit_report is not None
    codes = [finding["code"] for finding in run.audit_report["findings"]]
    if runs:
        assert result == {"ok": True}
        assert "resource.skipped" in kinds(run)
        assert "RESOURCE_LEASE_SKIPPED" in codes
        assert run.audit_report["verdict"] == "warn"
    else:
        assert isinstance(result, dict)
        assert (result["error"], result["key_arg"]) == ("INVALID_RESOURCE_KEY", "path")
        assert "resource.invalid_key" in kinds(run)
        assert "RESOURCE_LEASE_SKIPPED" not in codes


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param([{"mode": "exclusiv"}], id="mode"),
        pytest.param([{"scope": "forever"}], id="scope"),
        pytest.param([{"on_conflict": "retry"}], id="on-conflict"),
        pytest.param([{"on_confilct": "block_and_wait"}], id="unknown-key"),
        pytest.param([{"ttl_seconds": 0}], id="ttl-zero"),
        pytest.param([{"ttl_seconds": "30"}], id="ttl-string"),
        pytest.param([{"ttl_seconds": float("nan")}], id="ttl-nan"),
        pytest.param([{"ttl_seconds": float("inf")}], id="ttl-inf"),
        pytest.param([{"key_arg": ""}], id="key-arg"),
        pytest.param([{"tool": None}], id="tool"),
        pytest.param([{}, {"key_arg": "dst"}], id="tool-in-two-rules"),
    ],
)
def test_invalid_lease_rules_are_rejected(bad: list[dict[str, object]]) -> None:
    with pytest.raises(ValueError):
        parse_lease_rules([lease_rule(**overrides) for overrides in bad])


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"backend": "redis"}, id="backend"),
        pytest.param({"poll_interval_seconds": 0}, id="poll-zero"),
        pytest.param({"max_ttl_seconds": -1}, id="max-ttl-negative"),
        pytest.param({"max_wait_seconds": float("inf")}, id="max-wait-inf"),
        pytest.param({"poll_interval_seconds": float("nan")}, id="poll-nan"),
        pytest.param({"escalation_threshold": True}, id="threshold-bool"),
    ],
)
def test_invalid_resource_settings_are_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        ResourceSettings.from_mapping(bad)


def test_resource_settings_keep_defaults_for_unset_keys() -> None:
    settings = ResourceSettings.from_mapping({"max_wait_seconds": 0})
    assert settings == dataclasses.replace(ResourceSettings(), max_wait_seconds=0.0)


# Conflicts and modes


@pytest.mark.parametrize("via_sequencer", [False, True], ids=["direct-call", "sequencer-step"])
def test_conflict_is_a_hint_not_a_violation(aura_home: Path, via_sequencer: bool) -> None:
    ran: list[str] = []
    step = {
        "id": "write",
        "type": "skill",
        "ref": "fs",
        "config": {"tool": "edit_file", "args": {"path": "src/a.py"}},
    }
    spec = {"steps": [step]} if via_sequencer else None
    with sessions("lab/writer-a", rules=[TURN_RULE]) as (a,):
        assert edit(a) == {"ok": True}
        with agent("lab/writer-b").session(export=False, rules=[TURN_RULE], sequencer=spec) as b:
            if via_sequencer:
                host = SkillwareHost(b._session)
                host.register(MockSkill("fs", {"edit_file": lambda args: ran.append("b")}))
                result = b.run_sequencer(host=host)
            else:
                hint = edit(b, execute=lambda: ran.append("b"))

    assert ran == []
    assert "resource.conflict" in kinds(b)
    assert "constraint.violated" not in kinds(b)
    if via_sequencer:  # the declared step never completed, so the run and conformance fail
        assert result["success"] is False
        assert payloads(b, "sequencer.step.end")[-1]["status"] == "denied"
        assert b.conformance is not None and not b.conformance.passed
        return
    assert isinstance(hint, dict)
    assert {k: hint[k] for k in ("status", "error", "resource", "held_by_agent")} == {
        "status": "denied",
        "error": "RESOURCE_LOCKED",
        "resource": "file:src/a.py",
        "held_by_agent": "lab/writer-a",
    }
    assert hint["held_by_session"] == a.session_id
    assert 0 < hint["expires_in_seconds"] <= 30
    assert "released_resources" not in hint
    assert "tool.result" not in kinds(b)
    assert b.audit_report is not None and b.audit_report["verdict"] != "fail"


@pytest.mark.parametrize(
    ("holder_tool", "requester_tool", "granted"),
    [
        pytest.param("read_file", "read_file", True, id="shared-with-shared"),
        pytest.param("read_file", "edit_file", False, id="shared-blocks-exclusive"),
        pytest.param("edit_file", "read_file", False, id="exclusive-blocks-shared"),
        pytest.param("edit_file", "edit_file", False, id="exclusive-blocks-exclusive"),
    ],
)
def test_lease_mode_matrix(
    aura_home: Path, holder_tool: str, requester_tool: str, granted: bool
) -> None:
    with sessions("holder-a", "peer-b", rules=[READ_RULE, TURN_RULE]) as (a, b):
        assert edit(a, tool=holder_tool) == {"ok": True}
        assert locked(edit(b, tool=requester_tool)) is not granted


@pytest.mark.parametrize(
    "peer_reads",
    [
        pytest.param(False, id="sole-reader-upgrades"),
        pytest.param(True, id="other-reader-blocks-upgrade"),
    ],
)
def test_shared_lease_upgrade(aura_home: Path, peer_reads: bool) -> None:
    with sessions("reader-a", "reader-b", rules=[READ_RULE, TURN_RULE]) as (a, b):
        assert edit(a, tool="read_file") == {"ok": True}
        if peer_reads:
            assert edit(b, tool="read_file") == {"ok": True}
        assert locked(edit(a)) is peer_reads

    last = payloads(a, "resource.acquired")[-1]
    assert (last["mode"], last["reentrant"]) == (
        ("shared", False) if peer_reads else ("exclusive", True)
    )


@pytest.mark.parametrize(
    ("rule", "requester_is_older", "outcome"),
    [
        pytest.param(TURN_RULE, False, "rejected", id="reject-younger"),
        pytest.param(TURN_RULE, True, "rejected", id="reject-older"),
        pytest.param(WAIT_RULE, False, "died", id="wait-die-younger-dies"),
        pytest.param(WAIT_RULE, True, "timed_out", id="wait-die-older-times-out"),
    ],
)
def test_conflict_outcome_by_policy_and_age(
    aura_home: Path, rule: dict[str, object], requester_is_older: bool, outcome: str
) -> None:
    configure(resources={"poll_interval_seconds": 0.01, "max_wait_seconds": 0.05})
    with sessions("old-a", "young-b", rules=[rule]) as (old, young):
        requester, holder = (old, young) if requester_is_older else (young, old)
        assert edit(holder) == {"ok": True}
        assert edit(requester, "src/b.py") == {"ok": True}
        hint = edit(requester)
        # Only a death releases the requester's other leases.
        assert locked(edit(holder, "src/b.py")) is (outcome != "died")

    assert locked(hint)
    assert hint.get("released_resources") == (["file:src/b.py"] if outcome == "died" else None)
    assert payloads(requester, "resource.conflict")[0]["outcome"] == outcome


# Release


@pytest.mark.parametrize(
    ("rules", "execute", "turn_end", "rejected", "reason"),
    [
        pytest.param([CALL_RULE], ok, None, False, "call_end", id="call-scope-after-execute"),
        pytest.param(
            [CALL_RULE], boom, None, False, "call_end", id="call-scope-when-execute-raises"
        ),
        pytest.param([TURN_RULE], ok, {}, False, "turn_end", id="turn-scope-on-turn-end"),
        pytest.param(
            [TURN_RULE, TOKEN_LIMIT],
            ok,
            {"tokens": 500},
            True,
            "turn_end",
            id="turn-scope-on-rejected-turn-end",
        ),
    ],
)
def test_lease_release(
    aura_home: Path,
    rules: list[dict[str, object]],
    execute: Callable[[], object],
    turn_end: dict[str, object] | None,
    rejected: bool,
    reason: str,
) -> None:
    with sessions("holder-a", "peer-b", rules=rules) as (a, b):
        with suppress(RuntimeError):
            edit(a, execute=execute)
        if turn_end is not None:
            assert locked(edit(b))
            with pytest.raises(ConstraintViolation) if rejected else nullcontext():
                a.emit("turn.end", turn_end)
        assert edit(b) == {"ok": True}

    assert [p["reason"] for p in payloads(a, "resource.released")] == [reason]


def test_session_close_releases_everything(aura_home: Path) -> None:
    with sessions("close-b", rules=[TURN_RULE]) as (b,):
        with sessions("close-a", rules=[TURN_RULE]) as (a,):
            edit(a)
            edit(a, "src/b.py")
            assert locked(edit(b))
        assert edit(b) == {"ok": True}
        assert edit(b, "src/b.py") == {"ok": True}

    a_kinds = kinds(a)
    assert a_kinds.index("resource.released") < a_kinds.index("session.close")
    assert {p["reason"] for p in payloads(a, "resource.released")} == {"session_close"}


# In-flight calls keep their lease


@pytest.mark.parametrize(
    ("rule", "setup", "trigger", "reason"),
    [
        pytest.param(
            CALL_RULE,
            lambda a, older: GatedCall(a),
            lambda a, older, first: first.finish(),
            "call_end",
            id="earlier-call-on-key-finishes",
        ),
        pytest.param(
            TURN_RULE,
            lambda a, older: edit(a),
            lambda a, older, _: a.emit("turn.end", {}),
            "turn_end",
            id="turn-end",
        ),
        pytest.param(
            WAIT_RULE,
            lambda a, older: edit(older, "src/k2.py"),
            lambda a, older, _: edit(a, "src/k2.py"),  # a is younger, so it dies
            "died",
            id="wait-die-death",
        ),
    ],
)
def test_in_flight_call_keeps_its_lease(
    fast_waits: None,
    rule: dict[str, object],
    setup: Callable[[SessionRun, SessionRun], object],
    trigger: Callable[[SessionRun, SessionRun, object], object],
    reason: str,
) -> None:
    with sessions("old-o", "holder-a", "peer-p", rules=[rule]) as (older, a, peer):
        prior = setup(a, older)
        call = GatedCall(a)
        trigger(a, older, prior)
        assert locked(edit(peer))  # the gated call still runs on file:src/a.py
        assert call.finish() == {"ok": True}
        assert edit(peer) == {"ok": True}

    released = payloads(a, "resource.released")[0]
    assert (released["resource"], released["reason"]) == ("file:src/a.py", reason)


@pytest.mark.parametrize("backend", ["memory", "file"])
def test_nested_turn_call_promotes_the_outer_call_lease(aura_home: Path, backend: str) -> None:
    configure(resources={"backend": backend})
    rules = [CALL_RULE, lease_rule(tool="claim_file", scope="turn")]
    with sessions("holder-a", "peer-b", rules=rules) as (a, b):
        assert edit(a, execute=lambda: edit(a, tool="claim_file")) == {"ok": True}
        assert locked(edit(b))  # the nested turn call keeps the lease past the outer call
        a.emit("turn.end", {})
        assert edit(b) == {"ok": True}


# Failure paths


def _exit_session(cm: AbstractContextManager[SessionRun], monkeypatch: pytest.MonkeyPatch) -> None:
    cm.__exit__(None, None, None)


def _fail_acquired_event(
    cm: AbstractContextManager[SessionRun], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = EgressLease._emit_acquired
    calls = itertools.count()

    def fail_once(self: EgressLease, decision: Granted) -> None:
        if next(calls) == 0:  # the waiter's grant is the next one
            raise RuntimeError("spine unavailable")
        real(self, decision)

    monkeypatch.setattr(EgressLease, "_emit_acquired", fail_once)


@pytest.mark.parametrize(
    ("interrupt", "error"),
    [
        pytest.param(_exit_session, SessionClosedError, id="session-closed-while-waiting"),
        pytest.param(_fail_acquired_event, RuntimeError, id="acquired-event-fails"),
    ],
)
def test_interrupted_waiter_does_not_leak_a_lease(
    fast_waits: None,
    monkeypatch: pytest.MonkeyPatch,
    interrupt: Callable[[AbstractContextManager[SessionRun], pytest.MonkeyPatch], None],
    error: type[BaseException],
) -> None:
    rule = lease_rule(on_conflict="block_and_wait")  # call scope: nothing outlives the call
    a_cm = agent("old-a").session(export=False, rules=[rule])
    a = a_cm.__enter__()
    errors: list[BaseException] = []

    def wait() -> None:
        try:
            edit(a)
        except BaseException as exc:  # noqa: BLE001 - the test inspects it
            errors.append(exc)

    try:
        with sessions("young-b", "third-c", rules=[rule]) as (b, c):
            holder = GatedCall(b)
            waiter = threading.Thread(target=wait)
            waiter.start()
            wait_for(lambda: "tool.call" in kinds(a))
            time.sleep(0.05)  # a is polling for b's lease
            interrupt(a_cm, monkeypatch)
            assert holder.finish() == {"ok": True}
            waiter.join(5)
            assert [type(exc) for exc in errors] == [error]
            assert edit(c) == {"ok": True}
    finally:
        if a._session.is_open:
            a_cm.__exit__(None, None, None)


def fail_backend(
    monkeypatch: pytest.MonkeyPatch,
    run: SessionRun,
    operation: str,
    times: int | None,
    *,
    delay: float = 0.0,
) -> None:
    """Make one backend operation raise ``times`` times (always when None), after ``delay``."""
    state = resource_state(run._session)
    assert state is not None
    method = {"acquire": "try_acquire", "validate": "validate", "release": "release"}[operation]
    real = getattr(state.arbitrator, method)
    attempts = itertools.count()

    def failing(*args: object) -> object:
        if times is None or next(attempts) < times:
            time.sleep(delay)  # e.g. waiting on a wedged lock file before timing out
            raise TimeoutError("lease lock wedged")
        return real(*args)

    monkeypatch.setattr(state.arbitrator, method, failing)


async def call_while_ticking(run: SessionRun) -> tuple[object, int]:
    """Make an async egress call, counting event-loop ticks while it runs."""
    ticks = 0
    done = asyncio.Event()

    async def tick() -> None:
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.create_task(tick())
    result = await guarded_tool_call_async(
        run._session, tool="edit_file", args={"path": "src/a.py"}, execute=ok
    )
    done.set()
    await ticker
    return result, ticks


@pytest.mark.parametrize(
    ("rule", "operation", "failures", "use_async", "failed_reason", "freed"),
    [
        pytest.param(
            CALL_RULE, "release", 1, False, "call_end", "at_close", id="release-retried-at-close"
        ),
        pytest.param(
            TURN_RULE, "release", None, False, "session_close", "by_ttl", id="release-falls-to-ttl"
        ),
        pytest.param(CALL_RULE, "acquire", None, False, None, "after_call", id="acquire"),
        pytest.param(CALL_RULE, "acquire", None, True, None, "after_call", id="acquire-async"),
        pytest.param(CALL_RULE, "validate", None, False, None, "after_call", id="validate"),
    ],
)
def test_backend_failure_is_recorded_and_bounded(
    aura_home: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    rule: dict[str, object],
    operation: str,
    failures: int | None,
    use_async: bool,
    failed_reason: str | None,
    freed: str,
) -> None:
    configure(resources={"backend": "file"})
    with sessions("peer-b", rules=[rule]) as (b,):
        with sessions("holder-a", rules=[rule]) as (a,):
            fail_backend(monkeypatch, a, operation, failures, delay=0.2 if use_async else 0.0)
            if use_async:
                result, ticks = asyncio.run(call_while_ticking(a))
                assert ticks >= 10  # the 0.2s lock wait ran off the event loop
            else:
                result = edit(a)
            if operation == "release":
                assert result == {"ok": True}  # a failed release never masks the result
            else:
                assert isinstance(result, dict) and result["error"] == "RESOURCE_UNAVAILABLE"
            assert locked(edit(b)) is (freed != "after_call")
        assert not a._session.is_open  # close() completed
        if freed == "by_ttl":
            assert locked(edit(b))
            clock.advance(31)
        assert edit(b) == {"ok": True}

    errors = [(p["operation"], p.get("reason")) for p in payloads(a, "resource.backend_error")]
    assert errors == [(operation, failed_reason)]
    assert "tool.result" in kinds(a) if operation == "release" else "tool.result" not in kinds(a)
    assert a.audit_report is not None
    assert "RESOURCE_BACKEND_ERROR" in [f["code"] for f in a.audit_report["findings"]]


@pytest.mark.parametrize(
    ("sync_tool", "host_skill"),
    [
        pytest.param(True, None, id="sync-tool-thread-keeps-lease"),
        # No aexecute, so the host hands egress the sync call.
        pytest.param(True, "sync-only", id="host-sync-skill-thread-keeps-lease"),
        # MockSkill.aexecute starts its own thread for a sync handler.
        pytest.param(True, "own-aexecute", id="skill-aexecute-thread-keeps-lease"),
        pytest.param(False, None, id="async-tool-cancelled-releases"),
    ],
)
def test_async_timeout_releases_when_the_tool_stops(
    aura_home: Path, sync_tool: bool, host_skill: Literal["sync-only", "own-aexecute"] | None
) -> None:
    gate = threading.Event()

    def sync_execute() -> dict[str, bool]:
        assert gate.wait(5)
        return {"ok": True}

    async def async_execute() -> dict[str, bool]:
        await asyncio.sleep(5)
        return {"ok": True}

    class SyncOnlySkill:
        skill_id = "fs"

        def execute(self, tool: str, args: dict[str, object] | None = None) -> object:
            return sync_execute()

    with sessions("timeout-a", "peer-b", rules=[CALL_RULE]) as (a, b):
        host = SkillwareHost(a._session)
        if host_skill == "sync-only":
            host.register(SyncOnlySkill())
        else:
            host.register(MockSkill("fs", {"edit_file": lambda args: sync_execute()}))

        async def scenario() -> tuple[object, object]:
            with pytest.raises(asyncio.TimeoutError):
                if host_skill is not None:
                    await host.aexecute("fs", "edit_file", {"path": "src/a.py"}, timeout=0.05)
                else:
                    await guarded_tool_call_async(
                        a._session,
                        tool="edit_file",
                        args={"path": "src/a.py"},
                        execute=sync_execute if sync_tool else async_execute,
                        timeout=0.05,
                    )
            during = edit(b)  # the sync tool's thread is still running here
            gate.set()
            wait_for(lambda: "resource.released" in kinds(a))
            return during, edit(b)

        during, after = asyncio.run(scenario())

    assert locked(during) is sync_tool
    assert after == {"ok": True}


def test_worker_does_not_start_the_tool_after_the_call_gave_up(aura_home: Path) -> None:
    ran: list[str] = []
    with sessions("holder-a", rules=[CALL_RULE]) as (a,):
        payload = {"tool": "edit_file", "args": {"path": "src/a.py"}}
        lease = begin_egress_lease(a._session, payload, span_id="span-1", step_id=None)
        assert isinstance(lease, EgressLease) and lease.step() == "granted"
        lease.finish()  # the await timed out before the worker thread started
        assert lease.run_in_worker(lambda: ran.append("tool")) is None

    assert ran == []


# Turn scope when the agent never emits turn.end


@pytest.mark.parametrize(
    ("reuse_at", "probe_at", "expires_in", "free_at"),
    [
        # Rolling TTL lapses 30s after the last use.
        pytest.param([], 29, 1, 31, id="stops-calling"),
        # Reused every 25s, so only the 300s hard cap ends it.
        pytest.param(list(range(25, 300, 25)), 280, 20, 301, id="keeps-reusing"),
    ],
)
def test_turn_lease_without_turn_end_is_taken_over(
    aura_home: Path,
    clock: FakeClock,
    reuse_at: list[int],
    probe_at: int,
    expires_in: int,
    free_at: int,
) -> None:
    with sessions("silent-a", "peer-b", rules=[TURN_RULE]) as (a, b):
        edit(a)
        for offset in reuse_at:
            clock.at(offset)
            assert edit(a) == {"ok": True}
        clock.at(probe_at)
        hint = edit(b)
        assert locked(hint)
        assert hint["expires_in_seconds"] == expires_in
        clock.at(free_at)
        assert edit(b) == {"ok": True}

    takeover = payloads(b, "resource.released")[0]
    assert (takeover["reason"], takeover["held_by_session"]) == ("ttl_expired", a.session_id)


def test_close_after_takeover_releases_only_own_leases(aura_home: Path, clock: FakeClock) -> None:
    with sessions("peer-b", rules=[TURN_RULE]) as (b,):
        with sessions("silent-a", rules=[TURN_RULE]) as (a,):
            edit(a)
            edit(a, "src/b.py")
            clock.advance(31)
            assert edit(b) == {"ok": True}  # takes over src/a.py only

        assert [p["resource"] for p in payloads(a, "resource.released")] == ["file:src/b.py"]
        with sessions("third-c", rules=[TURN_RULE]) as (c,):
            hint = edit(c)
        assert isinstance(hint, dict)
        assert hint["held_by_session"] == b.session_id


# TTL


def test_rolling_refresh_is_capped_by_max_ttl() -> None:
    arbitrator = ResourceArbitrator(MemoryBackend(), max_ttl_seconds=60)
    req = LeaseRequest(
        key="file:a.py",
        mode="exclusive",
        scope="turn",
        ttl_seconds=30,
        session_id="s1",
        agent_ref=None,
        rank=(0, 1.0, "s1"),
    )
    first = arbitrator.try_acquire(req, now=0.0)
    assert isinstance(first, Granted) and not first.reentrant

    for now in (25.0, 50.0):
        again = arbitrator.try_acquire(req, now=now)
        assert isinstance(again, Granted) and again.reentrant
    assert again.lease.expires_in(50.0) == 10.0  # hard cap at 60, not 50 + 30

    peer = dataclasses.replace(req, session_id="s2", rank=(0, 2.0, "s2"))
    taken = arbitrator.try_acquire(peer, now=60.0)
    assert isinstance(taken, Granted)
    assert [(lease.session_id, reason) for lease, reason in taken.stale] == [("s1", "ttl_expired")]


@pytest.mark.parametrize("during_run", [False, True], ids=["before-run", "during-run"])
def test_lost_lease_is_recorded_on_the_holder(
    aura_home: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, during_run: bool
) -> None:
    ran: list[str] = []
    with sessions("slow-a", "peer-b", rules=[CALL_RULE]) as (a, b):

        def lapse() -> None:
            clock.advance(31)  # a's lease expires and b takes it over
            assert edit(b) == {"ok": True}

        def execute() -> dict[str, bool]:
            ran.append("a")
            if during_run:
                lapse()
            return {"ok": True}

        if not during_run:  # the lease lapses while a's secrets resolve
            real_inject = egress._egress_inject

            def slow_inject(session: object, *args: object, **kwargs: object) -> object:
                live = real_inject(session, *args, **kwargs)
                if session is a._session:
                    lapse()
                return live

            monkeypatch.setattr(egress, "_egress_inject", slow_inject)
        result = edit(a, execute=execute)

    assert "resource.lost" in kinds(a)
    if during_run:  # the tool already ran; the spine records that exclusivity lapsed
        assert result == {"ok": True} and ran == ["a"]
        return
    assert ran == []
    assert isinstance(result, dict)
    assert (result["error"], result["lease_lost"]) == ("RESOURCE_LOCKED", True)
    assert "tool.result" not in kinds(a)


# Waiting


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
def test_older_session_waits_then_gets_the_lease(fast_waits: None, use_async: bool) -> None:
    with sessions("old-a", "young-b", rules=[WAIT_RULE]) as (a, b):
        assert edit(b) == {"ok": True}
        threading.Timer(0.1, b.emit, args=("turn.end", {})).start()
        if use_async:
            result, ticks = asyncio.run(call_while_ticking(a))
            assert ticks >= 5  # the wait used asyncio.sleep, so the loop kept running
        else:
            result = edit(a)

    assert result == {"ok": True}
    assert payloads(a, "resource.acquired")[0]["waited_seconds"] > 0
    assert "resource.conflict" not in kinds(a)


# File backend across processes

CHILD = textwrap.dedent("""
    import json, os, sys
    from aura import agent, configure
    from aura.core.resources import FileBackend
    from aura.membrane.egress import guarded_tool_call

    configure(resources={"backend": "file"})
    if sys.argv[2] == "crash-in-lock":
        FileBackend._read = staticmethod(lambda path: os._exit(0))  # die holding the OS lock
    with agent("file-child").session(export=False, rules=[json.loads(sys.argv[1])]) as run:
        guarded_tool_call(
            run._session, tool="edit_file", args={"path": "src/a.py"}, execute=lambda: None
        )
        print(run.session_id, flush=True)
        if sys.argv[2] == "crash":
            os._exit(0)
        sys.stdin.readline()
    """)


def _child_command(mode: str) -> list[str]:
    return [sys.executable, "-c", CHILD, json.dumps(TURN_RULE), mode]


def test_file_backend_shares_leases_across_processes(aura_home: Path) -> None:
    configure(resources={"backend": "file"})
    child = subprocess.Popen(
        _child_command("hold"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None and child.stderr is not None
        child_session = child.stdout.readline().strip()
        assert child_session, child.stderr.read()
        with sessions("file-parent", rules=[TURN_RULE]) as (run,):
            hint = edit(run)
            assert isinstance(hint, dict)
            assert hint["held_by_session"] == child_session
            child.communicate("\n", timeout=30)  # child closes its session
            assert edit(run) == {"ok": True}
    finally:
        if child.poll() is None:
            child.kill()

    assert list(get_config().locks_dir().glob("*.json")) == []


@pytest.mark.parametrize(
    ("child", "body", "junk"),
    [
        pytest.param("crash", None, False, id="dead-holder"),
        pytest.param("crash-in-lock", None, False, id="holder-died-inside-the-lock"),
        pytest.param("crash", None, True, id="dead-holder-beside-junk"),
        pytest.param(None, b"not json{", False, id="bad-json"),
        pytest.param(None, b"", False, id="empty-file"),
        pytest.param(None, b'{"holders": "nope"}', False, id="holders-not-a-list"),
        pytest.param(None, b'{"holders": ["junk"]}', False, id="holder-not-a-dict"),
    ],
)
def test_file_backend_recovers_the_key(
    aura_home: Path, child: str | None, body: bytes | None, junk: bool
) -> None:
    configure(resources={"backend": "file"})
    key = resource_key(LeaseRule.from_dict(TURN_RULE), {"path": "src/a.py"}, Path.cwd())
    assert key is not None
    _, data_path = FileBackend(get_config().locks_dir()).paths(key)
    child_session = None
    if child is not None:
        done = subprocess.run(_child_command(child), capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        child_session = done.stdout.strip() or None
    if junk:
        held = json.loads(data_path.read_text())
        held["holders"].append({"key": "file:src/a.py"})
        data_path.write_text(json.dumps(held))
    if body is not None:
        data_path.write_bytes(body)
    original = data_path.read_bytes() if data_path.exists() else None

    with sessions("file-parent", rules=[TURN_RULE]) as (run,):
        assert edit(run) == {"ok": True}

    taken = [
        (p["reason"], p["held_by_session"])
        for p in payloads(run, "resource.released")
        if p["reason"] != "session_close"
    ]
    assert taken == ([("holder_dead", child_session)] if child == "crash" else [])
    copy = data_path.with_name(f"{data_path.name}.corrupt")
    corrupt = body is not None or junk
    assert (copy.read_bytes() if copy.exists() else None) == (original if corrupt else None)


# Spine payloads and secrets


def test_lease_id_survives_payload_redaction(aura_home: Path) -> None:
    with sessions("redact-a", rules=[TURN_RULE]) as (run,):
        edit(run)

    lease_id = payloads(run, "resource.acquired")[0]["lease_id"]
    assert isinstance(lease_id, str) and lease_id.startswith("lease_")
    assert redact_payload({"lease_id": lease_id}) == {"lease_id": lease_id}
