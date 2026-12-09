"""Session lifecycle — open, run, close with modes."""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
from pathlib import Path
from typing import Any

from aura.agents.profile import AgentProfile
from aura.core.errors import (
    SessionAlreadyOpenError,
    SessionClosedError,
    SessionNotOpenError,
)
from aura.core.constraints import (
    ApprovalRequired,
    ConstraintContext,
    ConstraintEngine,
    ConstraintViolation,
)
from aura.core.resources import attach_resource_state, release_session
from aura.core.spine import AuditSpine
from aura.identity.bind import IdentityOptions, bind_operator_identity
from aura.identity.models import OperatorIdentity
from aura.membrane.ingress import ingress_event_payload
from aura.observers.base import Observer, get_registry


class SessionMode(str, Enum):
    SCRIPT = "script"
    TASK = "task"
    CONTINUOUS = "continuous"


_IMMUTABLE_AFTER_OPEN = frozenset(
    {"session_id", "spine", "profile", "mode", "_declared_rules", "_open_snapshot_hash"}
)


@dataclass
class Session:
    """One runtime activation of an agent."""

    profile: AgentProfile
    mode: SessionMode = SessionMode.SCRIPT
    session_id: str = field(default_factory=lambda: f"aura_sess_{uuid.uuid4().hex[:12]}")
    task_id: str | None = None
    state: dict[str, Any] = field(default_factory=dict)
    snapshot_hash: str | None = None
    rules: list[dict[str, Any]] = field(default_factory=list)
    sequencer_spec: dict[str, Any] | None = None
    spine: AuditSpine | None = None
    _engine: ConstraintEngine = field(default_factory=ConstraintEngine)
    _approved: set[str] = field(default_factory=set)
    _observers: list[Observer] = field(default_factory=list)
    _open: bool = False
    _closed: bool = False
    _log_path: Path | None = None
    _goal_reached: bool = False
    _declared_rules: list[dict[str, Any]] = field(default_factory=list)
    _open_snapshot_hash: str | None = None
    _operator_identity: OperatorIdentity | None = None
    _identity_ids_overlay: dict[str, Any] = field(default_factory=dict)
    _escalation_engine: Any = None
    _secret_broker: Any = None

    def __setattr__(self, name: str, value: Any) -> None:
        if (
            name
            not in {
                "_open",
                "_closed",
                "_goal_reached",
                "state",
                "_approved",
                "_observers",
                "rules",
                "snapshot_hash",
            }
            and getattr(self, "_open", False)
            and name in _IMMUTABLE_AFTER_OPEN
        ):
            raise AttributeError(f"{name} is immutable after session open")
        object.__setattr__(self, name, value)

    def _ensure_active(self) -> None:
        if self._closed:
            raise SessionClosedError(self.session_id)
        if not self._open or not self.spine:
            raise SessionNotOpenError(self.session_id)

    def open(
        self,
        sessions_dir: Path,
        *,
        identity_options: IdentityOptions | None = None,
        escalation_handler: Any | None = None,
        secret_broker: Any | None = None,
        coat_ops: Any | None = None,
    ) -> None:
        if self._closed:
            raise SessionClosedError(self.session_id)
        if self._open:
            raise SessionAlreadyOpenError(self.session_id)
        self.snapshot_hash = _snapshot_hash(self.profile, self.rules)
        self._open_snapshot_hash = self.snapshot_hash
        self._declared_rules = copy.deepcopy(self.rules)

        bind_operator_identity(self, identity_options)

        self._log_path = sessions_dir / f"{self.session_id}.jsonl"
        self.spine = AuditSpine(
            session_id=self.session_id,
            aura_id=self.profile.aura_id,
            log_path=self._log_path,
        )
        self._open = True
        self._attach_profile_observers()
        from aura.core.capabilities import attach_capability_state
        from aura.core.schema_validation import attach_schema_state
        from aura.core.escalations import attach_escalation_engine, escalation_summary
        from aura.core.spectrum_enforcement import effective_spectrum, enforcement_rules
        from aura.core.spectrum_identity import resolve_verified_identity_required
        from aura.core.spectrum_services import attach_spectrum_services

        services_activation = attach_spectrum_services(self)
        attach_schema_state(self)
        spectrum = effective_spectrum(self.profile)
        spectrum_meta = spectrum.summary()
        spectrum_meta["enforcement_rule_count"] = len(enforcement_rules(self.profile))
        spectrum_meta["services_activation"] = services_activation
        policy = getattr(
            self, "_verified_identity_policy", None
        ) or resolve_verified_identity_required(self.profile, identity_options=identity_options)
        spectrum_meta["verified_identity_required"] = policy.required
        spectrum_meta["verified_identity_required_source"] = policy.source
        escalation_meta = escalation_summary(self.profile)
        attach_escalation_engine(self, custom_handler=escalation_handler, coat_ops=coat_ops)
        if escalation_meta.get("rule_count"):
            spectrum_meta["escalations"] = escalation_meta
        capability_meta = attach_capability_state(self, secret_broker)
        if capability_meta.get("count"):
            spectrum_meta["capabilities"] = capability_meta
        resource_state = attach_resource_state(self)
        if resource_state is not None:
            spectrum_meta["resources"] = resource_state.summary()
        from aura.core.schema_validation import parse_schema_refs, schema_enforcement_enabled

        schema_refs = parse_schema_refs(self.profile.variables)
        schema_rules = sum(
            1 for rule in self.rules if (rule.get("type") or rule.get("kind")) == "schema_check"
        )
        if schema_refs or schema_rules:
            spectrum_meta["schema"] = {
                "refs": len(schema_refs),
                "active_rules": schema_rules,
                "auto_enforced": schema_enforcement_enabled(self.profile),
            }
        self.emit(
            "membrane.ingress",
            ingress_event_payload(self.profile, self.mode.value, self.snapshot_hash),
        )
        self.emit(
            "session.open",
            {
                "mode": self.mode.value,
                "snapshot_hash": self.snapshot_hash,
                "purpose": self.profile.purpose,
                "policy_version": self.profile.policy_version,
                "agent_ref": self.profile.agent_ref,
                "spectrum": spectrum_meta,
            },
        )
        if self._operator_identity:
            self.emit("identity.bound", self._operator_identity.bind_payload())

    def agent_ids_trailer(self) -> dict[str, Any]:
        """Profile trailer merged with session-scoped operator identity."""
        base = self.profile.id_trailer()
        if not self._identity_ids_overlay:
            return base
        ids = dict(base.get("ids") or {})
        for key, value in self._identity_ids_overlay.items():
            if isinstance(ids.get(key), dict) and isinstance(value, dict):
                ids[key] = {**ids[key], **value}
            else:
                ids[key] = value
        base["ids"] = ids
        return base

    @property
    def operator_identity(self) -> OperatorIdentity | None:
        return self._operator_identity

    def _attach_profile_observers(self) -> None:
        for entry in self.profile.observers:
            if not isinstance(entry, dict):
                continue
            preset = entry.get("preset")
            if preset == "monitor":
                from aura.observers.presets.monitor import create_monitor_observer

                self._observers.append(create_monitor_observer(self, entry))
                continue
            if preset == "break":
                from aura.observers.presets.break_observer import create_break_observer

                self._observers.append(create_break_observer(self, entry))
                continue
            if preset == "goal_drift":
                from aura.observers.presets.goal_drift import create_goal_drift_observer

                self._observers.append(create_goal_drift_observer(self, entry))
                continue
            if preset == "schedule_slo":
                from aura.observers.presets.schedule_slo import create_schedule_slo_observer

                self._observers.append(create_schedule_slo_observer(self, entry))
                continue
            if preset == "limit":
                from aura.observers.presets.limit import create_limit_observer

                self._observers.append(create_limit_observer(self, entry))
                continue
            obs_id = entry.get("id")
            if not obs_id:
                continue
            handler = entry.get("handler")
            if callable(handler):
                from aura.observers.base import CallableObserver

                self._observers.append(CallableObserver(obs_id, handler))
            else:
                reg = get_registry()
                obs = reg.get(obs_id)
                if obs:
                    self._observers.append(obs)

    def close(self, reason: str = "normal") -> dict[str, Any]:
        if self._closed:
            raise SessionClosedError(self.session_id)
        if not self._open:
            raise SessionNotOpenError(self.session_id)
        if self.spine:
            release_session(self, reason="session_close")
            self.emit("session.close", {"reason": reason, "goal_reached": self._goal_reached})
        self._closed = True
        self._open = False
        return {
            "session_id": self.session_id,
            "log_path": str(self._log_path) if self._log_path else None,
            "trace_id": self.trace_id,
            "snapshot_hash": self.snapshot_hash,
            "open_snapshot_hash": self.open_snapshot_hash,
        }

    def emit(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        step_id: str | None = None,
        span_id: str | None = None,
        telemetry: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._ensure_active()
        raw_payload = dict(payload or {})
        from aura.core.capabilities import injected_secret_values
        from aura.core.payload_redaction import redact_payload

        secrets = injected_secret_values(self)
        safe_payload = redact_payload(raw_payload, secret_values=secrets)
        safe_telemetry = (
            redact_payload(dict(telemetry), secret_values=secrets) if telemetry else None
        )
        ctx = ConstraintContext(
            event_kind=kind,
            payload=raw_payload,
            rules=self.rules,
            session_state=self.state,
            approved_requests=self._approved,
        )
        constraint_results: list[dict[str, Any]] = []
        try:
            results = self._engine.check_emit(ctx)
            self.state["_last_constraint_results"] = results
            constraint_results = [
                {
                    "passed": r.passed,
                    "message": r.message,
                    "rule": r.rule,
                    "audit_only": r.audit_only,
                }
                for r in results
            ]
        except ApprovalRequired as exc:
            self.spine.append(
                "constraint.approval_required",
                {
                    "request_id": exc.request_id,
                    "message": str(exc),
                    "rule": exc.rule,
                    "pending_event": {
                        "kind": kind,
                        "payload": redact_payload(payload or {}, secret_values=secrets),
                    },
                },
                agent_ids=self.agent_ids_trailer(),
            )
            raise
        except ConstraintViolation as exc:
            self.spine.append(
                "constraint.violated",
                {
                    "message": str(exc),
                    "rule": exc.rule,
                    "event": redact_payload(exc.event, secret_values=secrets),
                    "audit_only": False,
                },
                agent_ids=self.agent_ids_trailer(),
            )
            if kind == "turn.end":
                # The turn is over even if a rule rejected its event.
                release_session(self, scope="turn", reason="turn_end")
            raise

        for result in self.state.get("_last_constraint_results") or []:
            if result.audit_only and result.blocked and not result.passed:
                self.spine.append(
                    "constraint.violated",
                    {
                        "message": result.message,
                        "rule": result.rule,
                        "event": safe_payload,
                        "audit_only": True,
                    },
                    agent_ids=self.agent_ids_trailer(),
                )

        event = self.spine.append(
            kind,
            safe_payload,
            agent_ids=self.agent_ids_trailer(),
            task_id=self.task_id,
            step_id=step_id,
            span_id=span_id,
            telemetry=safe_telemetry,
        )
        if constraint_results:
            passed_only = [item for item in constraint_results if item.get("passed")]
            if passed_only:
                self.spine.append(
                    "constraint.passed",
                    {"results": passed_only, "for_event": event.event_id},
                    agent_ids=self.agent_ids_trailer(),
                )
        self._dispatch_observers(event.to_dict())
        if kind == "turn.end":
            release_session(self, scope="turn", reason="turn_end")
        return event.to_dict()

    def require_approval(
        self,
        request_id: str,
        message: str,
        rule: dict[str, Any],
        *,
        step_id: str | None = None,
    ) -> None:
        """Gate helper — log approval requirement and raise."""
        if request_id in self._approved:
            return
        self._ensure_active()
        if self.spine:
            self.spine.append(
                "constraint.approval_required",
                {
                    "request_id": request_id,
                    "message": message,
                    "rule": rule,
                },
                agent_ids=self.agent_ids_trailer(),
                step_id=step_id,
            )
        raise ApprovalRequired(request_id, message, rule)

    def approve(self, request_id: str, *, principal: str | None = None) -> None:
        self._ensure_active()
        self._approved.add(request_id)
        if self.spine:
            payload: dict[str, Any] = {"request_id": request_id}
            effective_principal = principal
            if effective_principal is None and self._operator_identity:
                effective_principal = self._operator_identity.subject
            if effective_principal:
                payload["principal"] = effective_principal
            self.spine.append(
                "constraint.approved",
                payload,
                agent_ids=self.agent_ids_trailer(),
            )

    def _dispatch_observers(self, event: dict[str, Any]) -> None:
        for obs in self._observers:
            try:
                obs.on_event(event)
            except Exception:
                continue
        get_registry().dispatch(event)

    def register_observer(self, observer: Observer) -> None:
        self._observers.append(observer)

    def complete_goal(self, result: dict[str, Any] | None = None) -> None:
        """Signal task completion (task mode)."""
        self._goal_reached = True
        self.emit("task.complete", result or {})

    def get_events(self) -> list[Any]:
        return self.spine.stream() if self.spine else []

    @property
    def log_path(self) -> Path | None:
        return self._log_path

    @property
    def is_open(self) -> bool:
        return self._open and not self._closed

    @property
    def trace_id(self) -> str | None:
        return self.spine.trace_id if self.spine else None

    @property
    def declared_rules(self) -> list[dict[str, Any]]:
        if self._declared_rules:
            return self._declared_rules
        return self.rules

    @property
    def open_snapshot_hash(self) -> str | None:
        return self._open_snapshot_hash or self.snapshot_hash


def _snapshot_hash(profile: AgentProfile, rules: list[dict[str, Any]]) -> str:
    blob = json.dumps(
        {
            "aura_id": profile.aura_id,
            "agent_ref": profile.agent_ref,
            "name": profile.name,
            "purpose": profile.purpose,
            "policy_version": profile.policy_version,
            "variables": profile.variables,
            "rules": rules,
            "skills": profile.skills,
            "sequencer": profile.sequencer,
            "capabilities": getattr(profile, "capabilities", None) or [],
        },
        sort_keys=True,
    )
    return sha256(blob.encode()).hexdigest()[:16]
