"""CLI command implementations (scriptable and interactive)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from aura import __version__, agent, create_agent
from aura.agents.registry import AgentNotFoundError, AgentRegistry, DuplicateAgentError
from aura.core.capabilities import CapabilityConfigError
from aura.core.compare import compare_sessions
from aura.core.spine import AuditSpine, first_broken_event_id, verify_hash_chain
from aura.exporters.otel import export_session_otel
from aura.runtime.python import run_script

from rich import box
from rich.console import Console
from rich.table import Table

from aura.cli.styles import BORDER_STYLE, CATEGORY_STYLE, ID_STYLE, MENU_STYLE, TABLE_STYLE


def cmd_version(*, console: Console | None = None) -> int:
    line = f"machine-aura {__version__}"
    if console is None:
        print(line)
    else:
        console.print(line, style=ID_STYLE)
    return 0


def cmd_agent_create(
    name: str | None,
    *,
    agent_ref: str | None = None,
    aura_id: str | None = None,
    purpose: str | None = None,
    policy_version: str = "1",
    mode: str = "script",
    console: Console | None = None,
) -> int:
    handle = create_agent(
        name=name,
        agent_ref=agent_ref,
        aura_id=aura_id,
        purpose=purpose,
        policy_version=policy_version,
        default_mode=mode,
    )
    payload = json.dumps(handle.profile.to_dict(), indent=2)
    if console is None:
        print(payload)
    else:
        console.print(payload, style="dim")
    return 0


def cmd_agent_list(*, console: Console | None = None, rich_table: bool = False) -> int:
    reg = AgentRegistry()
    agents = reg.list_agents()
    if rich_table and console is not None:
        table = Table(
            box=box.SIMPLE_HEAVY,
            border_style=BORDER_STYLE,
            header_style=TABLE_STYLE,
            expand=True,
        )
        table.add_column("AURA_ID", style=ID_STYLE, no_wrap=True, ratio=2)
        table.add_column("AGENT_REF", style=CATEGORY_STYLE, no_wrap=True, ratio=2)
        table.add_column("NAME", ratio=2)
        for profile in agents:
            table.add_row(
                profile.aura_id,
                profile.agent_ref or "-",
                profile.name or "(unnamed)",
            )
        console.print(table)
        if not agents:
            console.print("No agents registered yet.", style="dim")
        return 0

    for profile in agents:
        ref = profile.agent_ref or "-"
        label = profile.name or "(unnamed)"
        print(f"{profile.aura_id}  {ref}  {label}")
    return 0


def cmd_agent_show(name: str, *, console: Console | None = None) -> int:
    reg = AgentRegistry()
    try:
        profile = reg.resolve(name)
    except AgentNotFoundError:
        message = f"not found: {name}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1
    from aura.api import merged_profile_rules
    from aura.core.capabilities import capabilities_summary, parse_capabilities
    from aura.core.escalations import escalation_summary
    from aura.core.schema_validation import parse_schema_refs, schema_enforcement_enabled
    from aura.core.spectrum_enforcement import effective_spectrum, enforcement_rules
    from aura.core.spectrum_identity import identity_policy_summary

    payload = profile.to_dict()
    spec = effective_spectrum(profile)
    payload["effective_spectrum"] = spec.summary()
    payload["effective_spectrum"].update(identity_policy_summary(profile))
    payload["effective_spectrum"]["enforcement_rules"] = enforcement_rules(profile)
    effective_rules = merged_profile_rules(profile)
    schema_rules = [
        r for r in effective_rules if (r.get("type") or r.get("kind")) == "schema_check"
    ]
    schema_refs = parse_schema_refs(profile.variables)
    if schema_refs or schema_rules:
        payload["effective_spectrum"]["schema"] = {
            "refs": len(schema_refs),
            "active_rules": len(schema_rules),
            "auto_enforced": schema_enforcement_enabled(profile),
        }
    payload["escalations"] = escalation_summary(profile)
    caps = parse_capabilities(profile.capabilities, strict=False)
    payload["capabilities_summary"] = capabilities_summary(caps)
    text = json.dumps(payload, indent=2)
    if console is None:
        print(text)
    else:
        console.print(text, style="dim")
    return 0


def cmd_run(
    target: str,
    script: str | None = None,
    *,
    mode: str | None = None,
    require_identity: bool = False,
    console: Console | None = None,
) -> int:
    script_path: Path | None = None
    agent_name: str | None = None
    if script:
        agent_name = target
        script_path = Path(script)
    elif Path(target).suffix == ".py":
        script_path = Path(target)
    else:
        agent_name = target
        message = "error: provide a .py script path"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1

    handle = agent(agent_name) if agent_name else agent()
    result = run_script(handle, script_path, mode=mode, require_verified=require_identity)
    payload = json.dumps(result, indent=2)
    if console is None:
        print(payload)
    else:
        console.print(payload, style="dim")
    return 0


def cmd_logs(session_id: str, *, console: Console | None = None) -> int:
    from aura.config import get_config

    path = get_config().sessions_dir() / f"{session_id}.jsonl"
    if not path.is_file():
        message = f"not found: {path}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1
    rows = AuditSpine.read_jsonl(path)
    for row in rows:
        line = json.dumps(row)
        if console is None:
            print(line)
        else:
            console.print(line, style="dim")
    return 0


def cmd_export(session_id: str, *, console: Console | None = None) -> int:
    from aura.config import get_config

    path = get_config().sessions_dir() / f"{session_id}.summary.json"
    if not path.is_file():
        message = f"not found: {path}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1
    text = path.read_text(encoding="utf-8")
    if console is None:
        print(text)
    else:
        console.print(text, style="dim")
    return 0


def _format_finops_summary(finops: dict[str, Any]) -> str | None:
    total_tokens = int(finops.get("total_tokens") or 0)
    estimated_cost = float(finops.get("estimated_cost_usd") or 0.0)
    latency = finops.get("latency") if isinstance(finops.get("latency"), dict) else {}
    latency_count = int(latency.get("count") or 0)
    if total_tokens <= 0 and estimated_cost <= 0.0 and latency_count <= 0:
        return None
    parts = [f"tokens={total_tokens}", f"cost=${estimated_cost:.4f}"]
    if latency_count > 0:
        mean_ms = latency.get("mean_ms")
        p95_ms = latency.get("p95_ms")
        if mean_ms is not None and p95_ms is not None:
            parts.append(f"latency={mean_ms:.1f}ms avg / {p95_ms:.1f}ms p95 (n={latency_count})")
        else:
            parts.append(f"latency_count={latency_count}")
    return ", ".join(parts)


def _format_skillware_summary(skillware: dict[str, Any]) -> str | None:
    dispatches = int(skillware.get("dispatches") or 0)
    unguarded = int(skillware.get("unguarded_bypasses") or 0)
    deprecated = int(skillware.get("deprecated_skills") or 0)
    physical = int(skillware.get("physical_targets") or 0)
    manifest_errs = int(skillware.get("manifest_validation_errors") or 0)
    if dispatches <= 0 and unguarded <= 0 and physical <= 0 and deprecated <= 0 and manifest_errs <= 0:
        return None
    parts = [f"dispatches={dispatches}", f"unguarded_bypasses={unguarded}"]
    if deprecated > 0:
        parts.append(f"deprecated_skills={deprecated}")
    if physical > 0:
        parts.append(f"physical_targets={physical}")
    if manifest_errs > 0:
        parts.append(f"manifest_validation_errors={manifest_errs}")
    return ", ".join(parts)


def cmd_report_show(
    session_id: str,
    *,
    json_output: bool = False,
    console: Console | None = None,
) -> int:
    from aura.config import get_config

    path = get_config().sessions_dir() / f"{session_id}.summary.json"
    if not path.is_file():
        message = f"not found: {path}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1

    summary = json.loads(path.read_text(encoding="utf-8"))
    report = summary.get("audit_report")
    if not isinstance(report, dict):
        message = f"audit report missing: {path}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1

    if json_output:
        payload = json.dumps(report, indent=2)
        if console is None:
            print(payload)
        else:
            console.print(payload, style="dim")
        return 0

    verdict = str(report.get("verdict", "unknown")).upper()
    print(f"Verdict: {verdict}")
    print(f"Hash chain valid: {report.get('hash_chain_valid')}")
    print("Scorecard:")
    scorecard = report.get("scorecard") or {}
    for section, values in scorecard.items():
        if section == "finops" and isinstance(values, dict):
            line = _format_finops_summary(values)
            if line:
                print(f"  finops: {line}")
        elif section == "skillware" and isinstance(values, dict):
            line = _format_skillware_summary(values)
            if line:
                print(f"  skillware: {line}")
        elif isinstance(values, dict):
            details = ", ".join(f"{key}={value}" for key, value in values.items())
            print(f"  {section}: {details}")
        else:
            print(f"  {section}: {values}")

    findings = report.get("findings") or []
    print("Findings:")
    if findings:
        for finding in findings:
            severity = str(finding.get("severity", "info")).upper()
            code = finding.get("code", "UNKNOWN")
            message = finding.get("message", "")
            print(f"  [{severity}] {code}: {message}")
    else:
        print("  none")

    recommendations = report.get("recommendations") or []
    print("Recommendations:")
    if recommendations:
        for recommendation in recommendations:
            print(f"  - {recommendation}")
    else:
        print("  none")
    return 0


def cmd_export_otel(session_id: str, *, console: Console | None = None) -> int:
    from aura.config import get_config

    path = export_session_otel(session_id, get_config().sessions_dir())
    text = path.read_text(encoding="utf-8")
    if console is None:
        print(text)
    else:
        console.print(text, style="dim")
    return 0


def cmd_identity_show(*, console: Console | None = None) -> int:
    from aura.config import get_config

    cfg = get_config()
    payload = {
        "identity": cfg.values.get("identity") or {},
        "identity_required": cfg.values.get("identity_required", False),
        "identity_export_pii": cfg.values.get("identity_export_pii", False),
        "identity_redact_fields": cfg.values.get("identity_redact_fields", []),
        "env_hints": {
            "AURA_OIDC_TOKEN": bool(__import__("os").environ.get("AURA_OIDC_TOKEN")),
            "AURA_AUTH0_DOMAIN": bool(__import__("os").environ.get("AURA_AUTH0_DOMAIN")),
            "AURA_MOCK_OPERATOR_SUBJECT": bool(
                __import__("os").environ.get("AURA_MOCK_OPERATOR_SUBJECT")
            ),
        },
    }
    text = json.dumps(payload, indent=2)
    if console is None:
        print(text)
    else:
        console.print(text, style="dim")
    return 0


def cmd_compare(session_a: str, session_b: str, *, console: Console | None = None) -> int:
    from aura.config import get_config

    base = get_config().sessions_dir()
    path_a = base / f"{session_a}.summary.json"
    path_b = base / f"{session_b}.summary.json"
    if not path_a.is_file() or not path_b.is_file():
        missing = []
        if not path_a.is_file():
            missing.append(str(path_a))
        if not path_b.is_file():
            missing.append(str(path_b))
        message = "not found: " + ", ".join(missing)
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1
    result = compare_sessions(path_a, path_b)
    payload = json.dumps(result, indent=2)
    if console is None:
        print(payload)
    else:
        console.print(payload, style="dim")
    return 0


def cmd_verify_chain(
    path: str,
    *,
    skillware_log: str | None = None,
    console: Console | None = None,
) -> int:
    log_path = Path(path)
    if not log_path.is_file():
        message = f"not found: {log_path}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1

    if skillware_log is not None:
        sw_path = Path(skillware_log)
        if not sw_path.is_file():
            message = f"not found: {sw_path}"
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 1
        from aura.hosts.skillware_audit import verify_dual_audit_chain

        dual = verify_dual_audit_chain(log_path, sw_path)
        payload = json.dumps({"hash_chain_valid": dual.valid, "dual_ledger": dual.to_dict()})
        if console is None:
            print(payload)
        else:
            console.print(payload, style="dim")
        return 0 if dual.valid else 1

    spine = AuditSpine.from_jsonl(log_path)
    valid = verify_hash_chain(spine) is True
    result: dict[str, object] = {"hash_chain_valid": valid}
    if not valid:
        event_id = first_broken_event_id(spine)
        if event_id is not None:
            result["event_id"] = event_id

    payload = json.dumps(result)
    if console is None:
        print(payload)
    else:
        console.print(payload, style="dim")
    return 0 if valid else 1


def cmd_verify_pack(
    path: str,
    *,
    key: str | None = None,
    console: Console | None = None,
) -> int:
    pack_path = Path(path)
    if not pack_path.is_file():
        message = f"not found: {pack_path}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1

    from aura.exporters.signed_pack import verify_audit_pack

    result = verify_audit_pack(pack_path, key=key)
    payload = json.dumps(result)
    if console is None:
        print(payload)
    else:
        console.print(payload, style="dim")
    return 0 if result.get("valid") else 1


def cmd_home(*, console: Console | None = None) -> int:
    """Show resolved paths (alias for paths view)."""
    return cmd_paths(console=console)


def _parse_key_value_pairs(
    pairs: list[str] | None, label: str
) -> tuple[dict[str, str] | None, str | None]:
    if not pairs:
        return None, None
    result: dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            return None, f"invalid {label} '{item}' (expected key=value)"
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            return None, f"invalid {label} '{item}' (empty key)"
        result[key] = value.strip()
    return result, None


def _parse_spectrum_json(raw: str) -> dict:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("--spectrum-json must be a JSON object")
    return data


def _spectrum_from_cli(
    *,
    spectrum_level: str | None,
    spectrum_services: list[str] | None,
    spectrum_json: str | None,
) -> dict | None:
    if spectrum_json is not None:
        return _parse_spectrum_json(spectrum_json)
    if spectrum_level is None and not spectrum_services:
        return None
    block: dict = {}
    if spectrum_level is not None:
        block["level"] = spectrum_level.strip().lower()
    if spectrum_services:
        block["services"] = list(spectrum_services)
    return block


def _parse_capabilities_json(raw: str) -> list:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("--capabilities-json must be a JSON array")
    return data


def cmd_agent_set(
    key: str,
    *,
    agent_ref: str | None = None,
    purpose: str | None = None,
    policy_version: str | None = None,
    default_mode: str | None = None,
    skills: list[str] | None = None,
    variables: list[str] | None = None,
    ids: list[str] | None = None,
    rules_file: Path | None = None,
    rules_json: str | None = None,
    spectrum_level: str | None = None,
    spectrum_services: list[str] | None = None,
    spectrum_json: str | None = None,
    capabilities_file: Path | None = None,
    capabilities_json: str | None = None,
    console: Console | None = None,
) -> int:
    reg = AgentRegistry()
    try:
        profile = reg.resolve(key)
    except AgentNotFoundError:
        message = f"not found: {key}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1

    var_map, err = _parse_key_value_pairs(variables, "variable")
    if err:
        if console is None:
            print(err, file=sys.stderr)
        else:
            console.print(err, style="bold #FF9AA2")
        return 2
    id_map, err = _parse_key_value_pairs(ids, "id")
    if err:
        if console is None:
            print(err, file=sys.stderr)
        else:
            console.print(err, style="bold #FF9AA2")
        return 2

    rules: list[dict] | None = None
    if rules_file is not None:
        if not rules_file.is_file():
            message = f"not found: {rules_file}"
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 1
        rules = json.loads(rules_file.read_text(encoding="utf-8"))
        if not isinstance(rules, list):
            message = "rules file must contain a JSON array"
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 2
    elif rules_json is not None:
        rules = json.loads(rules_json)
        if not isinstance(rules, list):
            message = "--rules-json must be a JSON array"
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 2

    capabilities: list[dict] | None = None
    if capabilities_file is not None:
        if not capabilities_file.is_file():
            message = f"not found: {capabilities_file}"
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 1
        loaded = json.loads(capabilities_file.read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            message = "capabilities file must contain a JSON array"
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 2
        capabilities = loaded
    elif capabilities_json is not None:
        try:
            capabilities = _parse_capabilities_json(capabilities_json)
        except ValueError as exc:
            message = str(exc)
            if console is None:
                print(message, file=sys.stderr)
            else:
                console.print(message, style="bold #FF9AA2")
            return 2

    updates: dict = {}
    if agent_ref is not None:
        updates["agent_ref"] = agent_ref or None
    if purpose is not None:
        updates["purpose"] = purpose
    if policy_version is not None:
        updates["policy_version"] = policy_version
    if default_mode is not None:
        updates["default_mode"] = default_mode
    if skills is not None:
        updates["skills"] = skills
    if var_map is not None:
        updates["variables"] = var_map
    if id_map is not None:
        updates["ids"] = id_map
    if rules is not None:
        updates["rules"] = rules
    if capabilities is not None:
        updates["capabilities"] = capabilities

    try:
        spectrum_block = _spectrum_from_cli(
            spectrum_level=spectrum_level,
            spectrum_services=spectrum_services,
            spectrum_json=spectrum_json,
        )
    except ValueError as exc:
        message = str(exc)
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 2
    if spectrum_block is not None:
        from aura.core.spectrum_services import merge_spectrum_update

        existing = profile.spectrum if profile and isinstance(profile.spectrum, dict) else None
        updates["spectrum"] = merge_spectrum_update(existing, spectrum_block)

    if not updates:
        message = "no fields to update (pass --ref, --purpose, --skill, --capabilities-json, etc.)"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 2

    try:
        profile = reg.update_profile(key, **updates)
    except (ValueError, DuplicateAgentError, CapabilityConfigError) as exc:
        message = str(exc)
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 2

    payload = json.dumps(profile.to_dict(), indent=2)
    if console is None:
        print(payload)
    else:
        console.print(payload, style="dim")
        console.print(f"  saved: {reg.profile_path(profile.aura_id)}", style="dim")
    return 0


def cmd_config_show(*, console: Console | None = None) -> int:
    from aura.config import config_sources, get_config

    cfg = get_config()
    payload = {
        "home": str(cfg.home),
        "project_dir": str(cfg.project_dir) if cfg.project_dir else None,
        "values": cfg.values,
        "registry": str(cfg.registry_dir()),
        "sessions": str(cfg.sessions_dir()),
        "state_file": str(cfg.state_file()),
        "config_files": [
            {"layer": label, "path": str(path), "loaded": loaded}
            for label, path, loaded in config_sources(cfg)
        ],
        "spectrum_note": (
            "Spectrum bind is per agent profile — use `aura agent show <id>` "
            "for effective_spectrum and enforcement_rules."
        ),
        "spectrum_levels": {
            "low": {
                "coat": "loose",
                "enforcement": "audit only — explicit profile rules still apply",
            },
            "mid": {"coat": "tight", "enforcement": "explicit profile rules only (default)"},
            "high": {
                "coat": "tight",
                "enforcement": "auto allow_tools from declared skills",
                "verified_identity_default": True,
            },
            "full": {
                "coat": "tailored",
                "enforcement": "high bind + tool.call requires step_id",
                "verified_identity_default": True,
            },
        },
        "verified_identity_note": (
            "Lite aura_id / agent_ref always exist. verified_identity_required applies to "
            "third-party IdP adapters only. high/full default to required when a profile "
            "has a spectrum block; opt out with spectrum.identity_required: false or "
            "aura run --require-identity for session override."
        ),
        "capabilities_note": (
            "Profile capabilities[] declare named intents and secret refs only. "
            "Egress injects credentials after capability_scope passes. "
            "spectrum low records misses (audit_only); mid+ blocks. "
            "Use aura agent set --capabilities-json or --capabilities-file."
        ),
    }
    text = json.dumps(payload, indent=2)
    if console is None:
        print(text)
    else:
        console.print("AURA config", style=f"bold {TABLE_STYLE}")
        for label, path, loaded in config_sources(cfg):
            status = "loaded" if loaded else "missing"
            console.print(f"  {label}: {path} ({status})", style=MENU_STYLE if loaded else "dim")
        console.print()
        console.print(f"  storage: {cfg.values.get('storage', 'global')}", style=ID_STYLE)
        console.print(f"  registry: {cfg.registry_dir()}", style=CATEGORY_STYLE)
        console.print(f"  sessions: {cfg.sessions_dir()}", style=CATEGORY_STYLE)
        if cfg.project_dir:
            console.print(f"  project: {cfg.project_dir}", style="dim")
    return 0


def cmd_paths(*, console: Console | None = None) -> int:
    from aura.config import config_sources, get_config

    cfg = get_config()
    if console is None:
        print(f"AURA_HOME: {cfg.home}")
        print(f"storage: {cfg.values.get('storage', 'global')}")
        print(f"registry: {cfg.registry_dir()}")
        print(f"sessions: {cfg.sessions_dir()}")
        if cfg.project_dir:
            print(f"project: {cfg.project_dir}")
        for label, path, loaded in config_sources(cfg):
            print(f"config_{label}: {path} ({'loaded' if loaded else 'missing'})")
        return 0

    console.print("Path resolution", style=f"bold {TABLE_STYLE}")
    console.print(f"  AURA_HOME: {cfg.home}", style=ID_STYLE)
    console.print(f"  storage mode: {cfg.values.get('storage', 'global')}", style=MENU_STYLE)
    console.print(f"  registry: {cfg.registry_dir()}", style=CATEGORY_STYLE)
    console.print(f"  sessions: {cfg.sessions_dir()}", style=CATEGORY_STYLE)
    if cfg.project_dir:
        console.print(f"  project: {cfg.project_dir}", style="dim")
    console.print()
    console.print("Config files", style=f"bold {TABLE_STYLE}")
    for label, path, loaded in config_sources(cfg):
        status = "ok" if loaded else "missing"
        console.print(f"  {label}: {path} [{status}]", style="dim" if not loaded else MENU_STYLE)
    console.print(
        "  Tip: aura paths set-project <dir> · aura paths set-storage global|project",
        style="dim",
    )
    return 0


def cmd_paths_set_project(directory: str, *, console: Console | None = None) -> int:
    from aura.config import get_config, reload_config, save_global_config

    candidate = Path(directory).expanduser()
    if not candidate.is_dir():
        message = f"not a directory: {candidate}"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 1
    resolved = str(candidate.resolve())
    path = save_global_config({"project_dir": resolved}, home=get_config().home)
    reload_config(project_dir=resolved)
    message = f"project_dir saved to {path}"
    if console is None:
        print(message)
    else:
        console.print(message, style=ID_STYLE)
    return 0


def cmd_paths_set_storage(mode: str, *, console: Console | None = None) -> int:
    from aura.config import get_config, reload_config, save_global_config, save_project_config

    if mode not in ("global", "project"):
        message = "storage must be 'global' or 'project'"
        if console is None:
            print(message, file=sys.stderr)
        else:
            console.print(message, style="bold #FF9AA2")
        return 2

    cfg = get_config()
    if cfg.project_dir and mode == "project":
        path = save_project_config({"storage": mode}, cfg.project_dir)
    else:
        path = save_global_config({"storage": mode}, home=cfg.home)
    reload_config(project_dir=cfg.project_dir)
    message = f"storage={mode} saved to {path}"
    if console is None:
        print(message)
    else:
        console.print(message, style=ID_STYLE)
    return 0
