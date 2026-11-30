"""CLI integration tests."""

from __future__ import annotations

import json
from pathlib import Path

from aura import agent
from aura.core.spine import AuditSpine


def test_cli_version(run_aura):
    result = run_aura("version")
    assert result.returncode == 0
    assert "machine-aura" in result.stdout
    assert "0.3." in result.stdout


def test_cli_agent_create_list_show(run_aura):
    create = run_aura(
        "agent",
        "create",
        "demo-bot",
        "--ref",
        "acme/demo",
        "--policy-version",
        "2",
    )
    assert create.returncode == 0
    data = json.loads(create.stdout)
    assert data["agent_ref"] == "acme/demo"
    assert data["policy_version"] == "2"

    listing = run_aura("agent", "list")
    assert listing.returncode == 0
    assert "acme/demo" in listing.stdout
    assert "demo-bot" in listing.stdout

    show = run_aura("agent", "show", "acme/demo")
    assert show.returncode == 0
    profile = json.loads(show.stdout)
    assert profile["name"] == "demo-bot"

    missing = run_aura("agent", "show", "no-such-agent")
    assert missing.returncode == 1
    assert "not found" in missing.stderr


def test_cli_run_script(run_aura, tmp_path: Path):
    script = tmp_path / "hello.py"
    script.write_text("# run under aura session\n", encoding="utf-8")
    result = run_aura("run", "cli-runner", str(script))
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["session_id"].startswith("aura_sess_")
    assert "summary" in payload["exports"]


def test_cli_logs_export_compare_otel(run_aura, aura_home: Path):
    ag = agent("cli-export", agent_ref="test/cli")
    with ag.session() as run:
        run.emit("turn.start", {})
        run.emit("turn.end", {"tokens": 1})
    session_id = run.session_id

    logs = run_aura("logs", session_id)
    assert logs.returncode == 0
    rows = [json.loads(line) for line in logs.stdout.splitlines() if line.strip()]
    assert any(r["kind"] == "turn.start" for r in rows)

    export = run_aura("export", session_id)
    assert export.returncode == 0
    summary = json.loads(export.stdout)
    assert summary["agent_ref"] == "test/cli"
    assert summary["audit_report"]["verdict"] == "pass"

    report = run_aura("report", "show", session_id)
    assert report.returncode == 0
    assert "Verdict: PASS" in report.stdout
    assert "Hash chain valid: True" in report.stdout

    report_json = run_aura("report", "show", session_id, "--json")
    assert report_json.returncode == 0
    assert json.loads(report_json.stdout) == summary["audit_report"]

    summary_path = aura_home / "sessions" / f"{session_id}.summary.json"
    summary["audit_report"] = None
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    missing_audit_report = run_aura("report", "show", session_id)
    assert missing_audit_report.returncode == 1
    assert "audit report missing" in missing_audit_report.stderr

    missing = run_aura("export", "missing-session")
    assert missing.returncode == 1

    missing_report = run_aura("report", "show", "missing-session")
    assert missing_report.returncode == 1

    with ag.session() as run2:
        run2.emit("turn.start", {})
    otel = run_aura("export-otel", run2.session_id)
    assert otel.returncode == 0
    assert "turn.start" in otel.stdout
    otel_path = aura_home / "sessions" / f"{run2.session_id}.otel.jsonl"
    assert otel_path.is_file()

    compare = run_aura("compare", session_id, run2.session_id)
    assert compare.returncode == 0
    diff = json.loads(compare.stdout)
    assert diff["session_a"] == session_id
    assert diff["event_count"]["b"] < diff["event_count"]["a"]


def test_cli_verify_chain(run_aura, tmp_path: Path):
    path = tmp_path / "session.jsonl"
    spine = AuditSpine("session", "aura-id", path)
    spine.append("turn.start", {"input": "hello"})
    spine.append("turn.end", {"output": "world"})

    valid = run_aura("verify", "chain", str(path))
    assert valid.returncode == 0
    assert json.loads(valid.stdout) == {"hash_chain_valid": True}

    rows = AuditSpine.read_jsonl(path)
    rows[1]["content_hash"] = "0" * 64
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    broken = run_aura("verify", "chain", str(path))
    assert broken.returncode == 1
    payload = json.loads(broken.stdout)
    assert payload["hash_chain_valid"] is False
    assert payload["event_id"] == rows[1]["event_id"]


def test_cli_verify_chain_with_skillware_log(run_aura, tmp_path: Path):
    from aura.hosts.skillware_audit import _canonical_skillware_json, SKILLWARE_GENESIS_HASH
    import hashlib

    aura_path = tmp_path / "aura.jsonl"
    sw_path = tmp_path / "skillware.jsonl"

    sw_body = {
        "timestamp": "2026-11-21T12:00:00+00:00",
        "trace_id": "t1",
        "span_id": "s1",
        "skill_id": "optimization/prompt_rewriter",
        "action": "execute",
        "status": "ok",
        "duration_ms": 1.2,
        "context_mode": "brief",
        "args": {"raw_text": "hi"},
        "prev_hash": SKILLWARE_GENESIS_HASH,
    }
    sw_hash = hashlib.sha256(_canonical_skillware_json(sw_body).encode("utf-8")).hexdigest()
    sw_rec = {**sw_body, "event_hash": sw_hash}
    sw_path.write_text(json.dumps(sw_rec) + "\n", encoding="utf-8")

    spine = AuditSpine("session", "aura-id", aura_path)
    spine.append(
        "skill.dispatch",
        {
            "skill_id": "optimization/prompt_rewriter",
            "skillware_event_hash": sw_hash,
            "skillware_prev_hash": SKILLWARE_GENESIS_HASH,
        },
    )

    res = run_aura("verify", "chain", str(aura_path), "--skillware-log", str(sw_path))
    assert res.returncode == 0
    out = json.loads(res.stdout)
    assert out["hash_chain_valid"] is True
    assert out["dual_ledger"]["anchored_count"] == 1


def test_cli_run_requires_script(run_aura):
    result = run_aura("run", "agent-only")
    assert result.returncode == 1
    assert "script" in result.stderr.lower()


def test_cli_help_grouped(run_aura):
    result = run_aura("--help")
    assert result.returncode == 0
    assert "agents" in result.stdout.lower()
    assert "aura agent list" in result.stdout
    assert "aura verify chain path/to/session.jsonl" in result.stdout
    assert "interactive" in result.stdout.lower()
    assert "onboarding.md" in result.stdout


def test_cli_help_groups_link_onboarding():
    from aura.cli.help_text import HELP_GROUPS, _DOCS_ONBOARDING

    doc_links = {group[2] for group in HELP_GROUPS}
    assert _DOCS_ONBOARDING in doc_links


def test_cli_interactive_splash_and_exit(run_aura):
    result = run_aura(input_text="0\n")
    assert result.returncode == 0
    combined = result.stdout + result.stderr
    assert combined.startswith("\n") or combined.startswith("\r\n")
    assert "AURA" in combined
    from aura.cli.splash import splash_contains_aura

    assert splash_contains_aura(combined)
    assert "Bye." in combined


def test_cli_agent_set(run_aura):
    run_aura("agent", "create", "setter-bot")
    result = run_aura(
        "agent",
        "set",
        "setter-bot",
        "--ref",
        "acme/setter",
        "--purpose",
        "testing",
        "--skill",
        "research",
        "--variable",
        "model=llama3.2",
    )
    assert result.returncode == 0
    profile = json.loads(result.stdout)
    assert profile["agent_ref"] == "acme/setter"
    assert profile["purpose"] == "testing"
    assert profile["skills"] == ["research"]
    assert profile["variables"]["model"] == "llama3.2"


def test_cli_config_show_and_paths(run_aura, aura_home: Path, project_dir: Path):
    import yaml

    (aura_home / "config.yaml").write_text(
        yaml.dump({"default_session_mode": "task"}),
        encoding="utf-8",
    )
    config = run_aura("config", "show")
    assert config.returncode == 0
    data = json.loads(config.stdout)
    assert data["values"]["default_session_mode"] == "task"
    assert str(aura_home) in data["home"]

    paths = run_aura("paths")
    assert paths.returncode == 0
    assert "registry:" in paths.stdout

    set_proj = run_aura("paths", "set-project", str(project_dir))
    assert set_proj.returncode == 0
    assert "project_dir saved" in set_proj.stdout

    set_storage = run_aura("paths", "set-storage", "global")
    assert set_storage.returncode == 0
    assert "storage=global saved" in set_storage.stdout


def test_cli_identity_show(run_aura):
    result = run_aura("identity", "show")
    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert "identity" in data
    assert "identity_required" in data
    assert "env_hints" in data


def test_aura_console_script_entry_point():
    import importlib.metadata

    scripts = {ep.name: ep.value for ep in importlib.metadata.entry_points(group="console_scripts")}
    assert scripts.get("aura") == "aura.cli.main:main"


def test_report_show_renders_finops_and_skillware_summaries(tmp_path: Path, monkeypatch, capsys) -> None:
    from aura.cli.commands import cmd_report_show

    monkeypatch.setenv("AURA_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    session_id = "sess-finops-sw"
    summary_payload = {
        "session_id": session_id,
        "audit_report": {
            "verdict": "pass",
            "hash_chain_valid": True,
            "scorecard": {
                "policy": {"allows": 2, "denies": 0},
                "finops": {
                    "total_tokens": 1500,
                    "estimated_cost_usd": 0.0125,
                    "latency": {"count": 2, "mean_ms": 120.5, "p95_ms": 200.0},
                },
                "skillware": {
                    "dispatches": 3,
                    "unguarded_bypasses": 1,
                    "deprecated_skills": 0,
                    "physical_targets": 2,
                    "manifest_validation_errors": 0,
                },
            },
            "findings": [],
            "recommendations": [],
        },
    }
    (sessions / f"{session_id}.summary.json").write_text(json.dumps(summary_payload), encoding="utf-8")

    rc = cmd_report_show(session_id)
    assert rc == 0
    out = capsys.readouterr().out
    assert "finops: tokens=1500, cost=$0.0125, latency=120.5ms avg / 200.0ms p95 (n=2)" in out
    assert "skillware: dispatches=3, unguarded_bypasses=1, physical_targets=2" in out

    # Empty finops and skillware sections stay omitted from human output
    empty_id = "sess-empty-finops-sw"
    summary_payload["audit_report"]["scorecard"]["finops"] = {
        "total_tokens": 0,
        "estimated_cost_usd": 0.0,
        "latency": {"count": 0},
    }
    summary_payload["audit_report"]["scorecard"]["skillware"] = {
        "dispatches": 0,
        "unguarded_bypasses": 0,
        "deprecated_skills": 0,
        "physical_targets": 0,
        "manifest_validation_errors": 0,
    }
    (sessions / f"{empty_id}.summary.json").write_text(json.dumps(summary_payload), encoding="utf-8")

    rc_empty = cmd_report_show(empty_id)
    assert rc_empty == 0
    out_empty = capsys.readouterr().out
    assert "finops:" not in out_empty
    assert "skillware:" not in out_empty
