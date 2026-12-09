"""Structured audit report with findings and recommendations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aura.core.conformance import ConformanceReport
from aura.core.finops import summarize_session_finops
from aura.core.spine import AuditSpine, verify_hash_chain


@dataclass(frozen=True)
class _EventFinding:
    """A finding raised once per matching spine event."""

    severity: str
    code: str
    message: str  # str.format template over ``fields``
    fields: tuple[str, ...]
    recommendation: str | None = None


_EVENT_FINDINGS: dict[str, _EventFinding] = {
    "resource.skipped": _EventFinding(
        severity="warn",
        code="RESOURCE_LEASE_SKIPPED",
        message="{tool} ran without a resource lease: no {key_arg} argument",
        fields=("tool", "key_arg"),
        recommendation="Check that each resource_lease key_arg matches the tool's argument name.",
    ),
    "resource.backend_error": _EventFinding(
        severity="medium",
        code="RESOURCE_BACKEND_ERROR",
        message="Lock backend failed to {operation} {resource}: {error}",
        fields=("resource", "operation", "error"),
    ),
}


@dataclass
class AuditReport:
    verdict: str  # pass | fail | warn
    scorecard: dict[str, Any] = field(default_factory=dict)
    findings: list[dict[str, Any]] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    hash_chain_valid: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "scorecard": self.scorecard,
            "findings": self.findings,
            "recommendations": self.recommendations,
            "hash_chain_valid": self.hash_chain_valid,
        }


class AuditReportBuilder:
    """Rule-based narrative report from spine + conformance."""

    @classmethod
    def build(
        cls,
        spine: AuditSpine,
        conformance: ConformanceReport | None = None,
        *,
        agent_ref: str | None = None,
        policy_version: str | None = None,
    ) -> AuditReport:
        events = spine.stream()
        if conformance is None:
            conformance = ConformanceReport(passed=True, event_count=len(events))
        tool_calls = [e for e in events if e.kind == "tool.call"]
        tool_denied = [e for e in events if e.kind == "constraint.violated"]
        approvals = [e for e in events if e.kind == "constraint.approved"]
        pending = [e for e in events if e.kind == "constraint.approval_required"]
        seq_starts = [e for e in events if e.kind == "sequencer.step.start"]
        seq_errors = [
            e
            for e in events
            if e.kind == "sequencer.step.end" and e.payload.get("status") == "error"
        ]

        scorecard = {
            "policy": {
                "declared_rules": len(conformance.declared_rules),
                "violations": len(tool_denied),
                "pending_approvals": len(pending),
                "approvals_granted": len(approvals),
            },
            "tools": {
                "calls": len(tool_calls),
                "denied": sum(
                    1
                    for e in tool_denied
                    if (e.payload.get("rule") or {}).get("type")
                    in ("deny_tools", "allow_tools", "capability_scope", "schema_check")
                    and not e.payload.get("audit_only")
                ),
                "schema_violations": sum(
                    1
                    for e in tool_denied
                    if (e.payload.get("rule") or {}).get("type") == "schema_check"
                    and not e.payload.get("audit_only")
                ),
                "capability_audit": sum(
                    1
                    for e in tool_denied
                    if (e.payload.get("rule") or {}).get("type") == "capability_scope"
                    and e.payload.get("audit_only")
                ),
            },
            "sequencer": {
                "steps_started": len(seq_starts),
                "step_errors": len(seq_errors),
            },
            "middleware": {
                "applied": sum(1 for e in events if e.kind == "middleware.applied"),
                "pii_redactions": sum(
                    int((e.payload or {}).get("redacted_count", 0))
                    for e in events
                    if e.kind == "middleware.applied"
                    and (e.payload or {}).get("middleware") in ("middleware.pii_mask", "pii_mask")
                ),
            },
            "goal_slo": {
                "goal_drifts": sum(1 for e in events if e.kind == "conformance.drift"),
                "schedule_misses": sum(1 for e in events if e.kind == "slo.missed"),
            },
            "observers": {
                "alerts": sum(1 for e in events if e.kind == "observer.alert"),
                "loop_cycles": sum(
                    1
                    for e in events
                    if e.kind == "observer.alert" and (e.payload or {}).get("pattern")
                ),
            },
            "finops": summarize_session_finops(events),
            "skillware": {
                "dispatches": sum(1 for e in events if e.kind == "skill.dispatch"),
                "unguarded_bypasses": sum(1 for e in events if e.kind == "skill.egress_bypass"),
                "deprecated_skills": sum(
                    1
                    for e in events
                    if e.kind == "skill.registered" and (e.payload or {}).get("deprecated")
                ),
                "physical_targets": sum(
                    1
                    for e in events
                    if e.kind == "skill.registered" and (e.payload or {}).get("physical_target")
                ),
                "manifest_validation_errors": sum(
                    len(((e.payload or {}).get("manifest_validation") or {}).get("errors") or [])
                    for e in events
                    if e.kind in {"skill.registered", "skill.manifest_invalid"}
                ),
            },
            "events": conformance.event_count,
        }

        findings: list[dict[str, Any]] = []
        recommendations: list[str] = []

        for event in tool_denied:
            rule = event.payload.get("rule") or {}
            rtype = rule.get("type", "unknown")
            audit_only = bool(event.payload.get("audit_only"))
            if rtype == "capability_scope":
                findings.append(
                    {
                        "severity": "medium" if audit_only else "high",
                        "code": "CAPABILITY_AUDIT" if audit_only else "CAPABILITY_DENIED",
                        "message": event.payload.get("message", "Capability scope violation"),
                        "rule_type": rtype,
                        "audit_only": audit_only,
                        "event_id": event.event_id,
                    }
                )
                if audit_only:
                    recommendations.append(
                        "Capability miss recorded in audit-only mode (spectrum low) — "
                        "raise spectrum.level to mid or higher to block off-scope calls."
                    )
                else:
                    recommendations.append(
                        "Capability scope denied the tool call — use a declared capability_id "
                        "whose allowed fields match the request, or update profile.capabilities."
                    )
                continue
            if rtype == "schema_check":
                findings.append(
                    {
                        "severity": "high",
                        "code": "SCHEMA_VIOLATION",
                        "message": event.payload.get("message", "Schema validation failed"),
                        "rule_type": rtype,
                        "rule_ref": (rule.get("ref")),
                        "event_id": event.event_id,
                    }
                )
                recommendations.append(
                    "Tool args or result did not match the declared JSON Schema — "
                    "fix the payload or update variables.schema_refs / schema_check rules."
                )
                continue
            findings.append(
                {
                    "severity": "high",
                    "code": "POLICY_VIOLATION",
                    "message": event.payload.get("message", "Policy violation"),
                    "rule_type": rtype,
                    "event_id": event.event_id,
                }
            )
            if rtype == "deny_tools":
                tool = (event.payload.get("event") or {}).get("tool", "unknown")
                recommendations.append(
                    f"Tool '{tool}' was denied — remove it from the pipeline or "
                    "update constitution allow/deny rules."
                )
            elif rtype == "max_tokens_per_step":
                recommendations.append(
                    "Token budget exceeded — raise the limit or emit fewer tokens per step."
                )

        if pending and not approvals:
            findings.append(
                {
                    "severity": "high",
                    "code": "APPROVAL_PENDING",
                    "message": "Session closed with unapproved actions",
                    "count": len(pending),
                }
            )
            recommendations.append(
                "Call approve(request_id, principal=...) before retrying blocked actions."
            )

        seq_check = next((c for c in conformance.checks if c.get("type") == "sequencer"), None)
        if seq_check and not seq_check.get("passed", True):
            missing = (seq_check.get("violations") or [{}])[0].get("missing", [])
            findings.append(
                {
                    "severity": "high",
                    "code": "SEQUENCER_INCOMPLETE",
                    "message": "Declared sequencer steps were not all completed",
                    "missing_steps": missing,
                }
            )
            recommendations.append(
                "Re-run with run.run_sequencer() until all declared steps complete, "
                "or simplify the sequencer spec."
            )

        for event in events:
            if event.kind == "tool.error" and (event.payload or {}).get("error") == (
                "secret_broker_unresolved"
            ):
                findings.append(
                    {
                        "severity": "high",
                        "code": "SECRET_BROKER_ERROR",
                        "message": (
                            "Capability allowed but the secret broker could not resolve the ref"
                        ),
                        "secret_ref": (event.payload or {}).get("secret_ref"),
                        "capability_id": (event.payload or {}).get("capability_id"),
                        "event_id": event.event_id,
                    }
                )
                recommendations.append(
                    "Bind the capability secret ref in the environment or pass "
                    "session(secret_broker=...) so egress can inject the credential."
                )
            if event.kind == "conformance.drift":
                payload = event.payload or {}
                findings.append(
                    {
                        "severity": "high",
                        "code": "GOAL_DRIFT",
                        "message": payload.get(
                            "reason", "Observed behavior drifted from declared goal"
                        ),
                        "tool": payload.get("tool"),
                        "goal": payload.get("goal"),
                        "event_id": event.event_id,
                    }
                )
                recommendations.append(
                    "Align tool intents with profile goal variables or tighten egress allowlists."
                )
            elif event.kind == "slo.missed":
                payload = event.payload or {}
                findings.append(
                    {
                        "severity": "high",
                        "code": "SCHEDULE_SLO_MISS",
                        "message": payload.get("reason", "Schedule SLO was not met"),
                        "required_tool": payload.get("required_tool"),
                        "deadline": payload.get("deadline"),
                        "event_id": event.event_id,
                    }
                )
                recommendations.append(
                    "Complete required work within the schedule window or adjust "
                    "profile schedule/grace."
                )

        for event in seq_errors:
            findings.append(
                {
                    "severity": "medium",
                    "code": "STEP_FAILED",
                    "message": event.payload.get("error", "Step failed"),
                    "step_id": event.step_id,
                    "event_id": event.event_id,
                }
            )

        for event in events:
            if event.kind == "escalation.fired":
                payload = event.payload or {}
                findings.append(
                    {
                        "severity": "medium",
                        "code": "ESCALATION_FIRED",
                        "message": (
                            f"Escalation playbook fired for {payload.get('trigger_kind', 'event')}"
                        ),
                        "actions": payload.get("actions"),
                        "event_id": event.event_id,
                    }
                )
            if event.kind == "observer.alert":
                payload = event.payload or {}
                pattern = payload.get("pattern")
                if pattern:
                    findings.append(
                        {
                            "severity": "warn",
                            "code": "COGNITIVE_CYCLE_DETECTED",
                            "message": payload.get("remedial_directive")
                            or f"Observer loop cycle detected: {pattern}",
                            "tool": payload.get("tool"),
                            "pattern": pattern,
                            "signature": payload.get("signature"),
                            "cycle_entry_hash": payload.get("cycle_entry_hash"),
                            "cycle_recurrence_hash": payload.get("cycle_recurrence_hash"),
                            "event_id": event.event_id,
                        }
                    )
                    directive = payload.get("remedial_directive")
                    if directive and directive not in recommendations:
                        recommendations.append(directive)
            spec = _EVENT_FINDINGS.get(event.kind)
            if spec is not None:
                values = {name: (event.payload or {}).get(name) for name in spec.fields}
                findings.append(
                    {
                        "severity": spec.severity,
                        "code": spec.code,
                        "message": spec.message.format(**values),
                        **values,
                        "event_id": event.event_id,
                    }
                )
                if spec.recommendation:
                    recommendations.append(spec.recommendation)

        open_evt = next((e for e in events if e.kind == "session.open"), None)
        spectrum = (open_evt.payload or {}).get("spectrum") if open_evt else None
        if isinstance(spectrum, dict) and spectrum.get("verified_identity_required"):
            bound = [e for e in events if e.kind == "identity.bound"]
            source = spectrum.get("verified_identity_required_source", "unknown")
            if not bound:
                findings.append(
                    {
                        "severity": "high",
                        "code": "VERIFIED_IDENTITY_REQUIRED",
                        "message": (
                            "Session policy required verified operator identity but "
                            "identity.bound was never emitted"
                        ),
                        "policy_source": source,
                    }
                )
                recommendations.append(
                    "Configure an identity adapter (OIDC, Auth0, mock) or pass a verified "
                    "operator at session open when spectrum.identity_required is true."
                )
            else:
                for evt in bound:
                    payload = evt.payload or {}
                    operator = payload.get("operator") or {}
                    if not operator.get("verified", False):
                        findings.append(
                            {
                                "severity": "high",
                                "code": "VERIFIED_IDENTITY_REQUIRED",
                                "message": (
                                    "Session policy required verified operator identity but "
                                    f"bound operator via {operator.get('method', 'unknown')} "
                                    "is not verified"
                                ),
                                "policy_source": source,
                                "method": operator.get("method"),
                                "event_id": evt.event_id,
                            }
                        )
                        recommendations.append(
                            "Use a third-party IdP adapter that sets verified=true, or "
                            "opt out with spectrum.identity_required: false when manual "
                            "labels are acceptable."
                        )

        pii_events = [
            e
            for e in events
            if e.kind == "middleware.applied"
            and (e.payload or {}).get("middleware") in ("middleware.pii_mask", "pii_mask")
        ]
        total_pii_redactions = sum(
            int((e.payload or {}).get("redacted_count", 0)) for e in pii_events
        )
        if total_pii_redactions > 0:
            findings.append(
                {
                    "severity": "info",
                    "code": "PII_MASKED",
                    "message": (
                        f"Sanitized {total_pii_redactions} PII occurrence(s) across sequencer steps"
                    ),
                    "redactions": total_pii_redactions,
                    "applied_count": len(pii_events),
                }
            )
            recommendations.append(
                "Sequencer sanitized sensitive data via middleware.pii_mask. "
                "Verify upstream data sources to avoid transmitting unmasked PII."
            )

        for event in events:
            payload = event.payload or {}
            if event.kind == "skill.egress_bypass":
                findings.append(
                    {
                        "severity": "high",
                        "code": "UNGUARDED_SKILL_DISPATCH",
                        "message": payload.get(
                            "reason",
                            "Skillware SkillContext dispatch fired outside AURA membrane egress",
                        ),
                        "skill_id": payload.get("skill_id"),
                        "action": payload.get("action"),
                        "skillware_event_hash": payload.get("skillware_event_hash"),
                        "event_id": event.event_id,
                    }
                )
                rec = (
                    "Route all Skillware calls through SkillwareHost.execute() or aexecute() "
                    "instead of invoking SkillContext.execute() directly."
                )
                if rec not in recommendations:
                    recommendations.append(rec)
            elif event.kind == "skill.registered":
                mv = payload.get("manifest_validation")
                if isinstance(mv, dict) and mv.get("valid") is False and mv.get("errors"):
                    findings.append(
                        {
                            "severity": "medium",
                            "code": "MANIFEST_SCHEMA_INVALID",
                            "message": (
                                f"Bound skill '{payload.get('skill_id')}' failed Manifest v2 "
                                f"validation ({len(mv['errors'])} error(s))"
                            ),
                            "skill_id": payload.get("skill_id"),
                            "errors": list(mv["errors"]),
                            "event_id": event.event_id,
                        }
                    )
                    rec = (
                        "Fix invalid Manifest v2 fields (shape, tier, target, tags, required "
                        "keys) or enable strict manifest validation on SkillwareHost."
                    )
                    if rec not in recommendations:
                        recommendations.append(rec)
                if payload.get("deprecated"):
                    findings.append(
                        {
                            "severity": "info",
                            "code": "SKILL_DEPRECATED",
                            "message": payload.get("deprecation_notice")
                            or f"Skill '{payload.get('skill_id')}' is marked deprecated",
                            "skill_id": payload.get("skill_id"),
                            "event_id": event.event_id,
                        }
                    )
                if payload.get("physical_target"):
                    acknowledged = bool(payload.get("hardware_execution_acknowledged"))
                    findings.append(
                        {
                            "severity": "info",
                            "code": "PHYSICAL_TARGET_REGISTERED",
                            "message": (
                                f"Skill '{payload.get('skill_id')}' targets physical substrate "
                                f"{(payload.get('taxonomy') or {}).get('target')} "
                                f"({'operator acknowledged' if acknowledged else 'approval-gated'})"
                            ),
                            "skill_id": payload.get("skill_id"),
                            "hardware_execution_acknowledged": acknowledged,
                            "event_id": event.event_id,
                        }
                    )
            elif event.kind == "skill.manifest_invalid":
                findings.append(
                    {
                        "severity": "high",
                        "code": "MANIFEST_SCHEMA_INVALID",
                        "message": (
                            f"Rejected skill '{payload.get('skill_id')}' due to Manifest v2 "
                            "schema errors"
                        ),
                        "skill_id": payload.get("skill_id"),
                        "errors": list(payload.get("errors") or []),
                        "event_id": event.event_id,
                    }
                )

        chain_ok = verify_hash_chain(spine)
        if chain_ok is False:
            findings.append(
                {
                    "severity": "critical",
                    "code": "HASH_CHAIN_BROKEN",
                    "message": "Audit log hash chain verification failed",
                }
            )
            recommendations.append(
                "Treat this session log as tampered or corrupted; re-run the session."
            )

        non_info_findings = [f for f in findings if f.get("severity") != "info"]
        if conformance.passed and not non_info_findings:
            verdict = "pass"
        elif conformance.passed and non_info_findings:
            verdict = "warn"
        else:
            verdict = "fail"

        if verdict == "pass" and agent_ref and policy_version:
            recommendations.append(
                f"Agent '{agent_ref}' at policy v{policy_version} passed — "
                "archive the session export for compliance records."
            )

        return AuditReport(
            verdict=verdict,
            scorecard=scorecard,
            findings=findings,
            recommendations=list(dict.fromkeys(recommendations)),
            hash_chain_valid=chain_ok,
        )
