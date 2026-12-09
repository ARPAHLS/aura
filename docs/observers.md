# Observers

> **Tier 2 — Build.** Parallel subscribers on the audit spine. They **observe and signal** — they do not replace egress enforcement. See [using-aura.md](using-aura.md) (membrane model) and [field-services.md](field-services.md) (twelve-service vocabulary).

---

## Model

```
Ingress → [ Body / host ] → Egress (enforce) → Audit spine
                ↑
           Observers (parallel — every spine event)
```

| Rule | Meaning |
|---|---|
| **Non-blocking** | Presets emit `observer.note` or `observer.alert`; they do not deny `tool.call` |
| **Egress enforces** | Constitution, allowlists, gates, approvals — [sequencer.md](sequencer.md), [aura-levels.md](aura-levels.md) |
| **Spine is truth** | All observer output is append-only events on the same JSONL trail |

Custom handlers: `CallableObserver` or profile entries with an `id` + handler — see [using-aura.md](using-aura.md#observers).

---

## Packaged presets

| Preset | Spine output | Purpose |
|---|---|---|
| **monitor** | `observer.note` | Tool counts, step timing, soft repeat warnings |
| **break** | `observer.alert` | Circuit-breaker on repeated identical `tool.intent` |
| **limit** | `observer.note` then `observer.alert` | Rate / token budget warnings and breach alerts |
| **goal_drift** | `conformance.drift` | Tool payloads vs declared goal / forbidden topics |
| **schedule_slo** | `slo.missed` | Required work incomplete by schedule + grace |

Runnable tours: [example 07](../examples/07-observer-presets/) (monitor, break, limit), [example 11](../examples/11-scheduled-agent-slo/) (goal_drift, schedule_slo), [example 12](../examples/12-escalation-playbooks/) (escalation playbooks), [example 10](../examples/10-observer-metrics-snapshot/) (custom metrics note).

---

## Wiring paths

### 1. Explicit — `profile.observers[]`

Always wins when the same preset would also come from `spectrum.services[]`.

```yaml
observers:
  - preset: monitor
    id: loop-monitor
    config:
      max_identical_intents: 5
  - preset: break
    id: loop-break
    config:
      max_identical_intents: 3
  - preset: limit
    id: budget-guard
    config:
      max_tool_calls_per_minute: 30
      max_tokens_per_step: 8000
      warn_ratio: 0.8
```

### 2. Declarative — `spectrum.services[]`

When the profile has an **`spectrum` block**, listed services wire presets at session open ([#77](https://github.com/ARPAHLS/aura/issues/77)). `audit` in the list is metadata only — the spine is always on.

```yaml
spectrum:
  level: high
  services: [monitor, limit]
  service_config:
    limit:
      max_tool_calls_per_minute: 30
  strict_services: false
```

| When `services` omitted | Level default wiring |
|---|---|
| `low` / `mid` | none |
| `high` | `monitor` |
| `full` | `monitor`, `break` |

No `spectrum` block on the profile → backward compatible; nothing auto-wires.

**Verified identity ([#73](https://github.com/ARPAHLS/aura/issues/73)):** `high` / `full` default to requiring a verified operator at session open when a `spectrum` block is present. Observers and services wiring are independent — identity is enforced at bind, before presets attach.

### 3. Escalation playbooks — `profile.escalations[]` ([#47](https://github.com/ARPAHLS/aura/issues/47))

**Profile, not manifest:** declare `escalations[]` on the **agent profile** (registry JSON / `agent(..., escalations=...)`), alongside `rules`, `observers`, and `spectrum`. Session **manifest bindings** describe brain/tool types for birth — playbooks are durable agent policy and belong on the profile. Runnable tour: [example 12](../examples/12-escalation-playbooks/).

When observers emit trigger events, configured playbooks run on the **escalate** plane (alert-only observers unchanged):

| Trigger | Typical source |
|---|---|
| `slo.missed` | `schedule_slo` preset |
| `conformance.drift` | `goal_drift` preset |
| `observer.alert` | `break` / `limit` presets |
| `constraint.violated` | egress policy (`allow_tools`, `capability_scope`, …) |
| `resource.conflict` | `resource_lease` refusal at egress; only the threshold conflict in the window escalates |

```yaml
escalations:
  - on: slo.missed
    after_minutes: 15          # metadata for external schedulers; in-session fires immediately
    actions: [log, email:ops@company.com]
  - on: conformance.drift
    actions: [pause, nudge:"Re-align to declared goal"]
```

| Action | Spine event | Notes |
|---|---|---|
| `log` | `escalation.fired` | default conservative action |
| `alert` / `alert:msg` | `observer.note` (`type: escalation_alert`) | lightweight in-session signal |
| `nudge` / `nudge:msg` | `membrane.nudge` | host/brain may consume message |
| `pause` | `escalation.fired` + `escalation_pause` rule | requires spectrum ≥ mid; unblock via `approve()` |
| `email:addr` | `escalation.email` | delivers via `coat_ops` (webhook/SMTP/callable) or records `delivery: "stub"` ([#49](https://github.com/ARPAHLS/aura/issues/49)) |
| `wake` | `escalation.wake` | delivers via `coat_ops` (webhook/callable) or records `delivery: "stub"` ([#49](https://github.com/ARPA/aura/issues/49)) |
| `custom` | via `session(escalation_handler=...)` | programmatic hook |

`session.open` includes `spectrum.escalations` (rule summary) and `spectrum.services_activation` (`activated`, `skipped_explicit`, `unknown`) when configured. Audit report finding `ESCALATION_FIRED` when `escalation.fired` is on the spine. See [outputs.md](outputs.md), [aura-levels.md](aura-levels.md).

#### Coat ops delivery & membrane scan ([#49](https://github.com/ARPAHLS/aura/issues/49))

By default, `email` and `wake` emit `delivery: "stub"`. Configure live delivery per session (`ag.session(coat_ops=...)`), on `profile.variables.coat_ops`, or via `AURA_COAT_WEBHOOK_URL` (+ optional `AURA_COAT_WEBHOOK_SECRET` for HMAC-SHA256 `X-AURA-Signature`):

```python
from aura import CoatOpRunner, WebhookCoatOp, agent

with ag.session(
    coat_ops={"webhook": WebhookCoatOp("https://hooks.example.com/aura", hmac_secret="whsec-...")}
) as run:
    # Optional membrane-level pre-egress scan on any body (plain Python, LangGraph, Skillware)
    scan = CoatOpRunner(run._session).scan_input(user_text)
```

Delivery failures record `delivery: "failed"` and `delivery_error` on the spine without crashing the session. See [example 17](../examples/17-coat-ops-delivery/).

CLI merge (does not drop existing `services` / `service_config`):

```bash
aura agent set my-bot --spectrum-level full --spectrum-service limit
```

---

## Preset config reference

### monitor

```yaml
config:
  max_identical_intents: 0   # 0 = disabled; emit note when threshold reached
  log_path: .aura/monitor.log   # optional side log
```

### break

Detects runaway loops, multi-step action cycles, and cognitive deadlocks within a sliding window.

```yaml
config:
  window_size: 8                     # rolling trajectory window (default 8)
  max_identical_actions: 3           # 1-cycle: consecutive identical tool + normalized args
  max_oscillation_cycles: 2          # 2-cycle: alternating oscillation (A <-> B <-> A <-> B)
  max_choreography_cycles: 2         # 3-cycle: execution choreography (A -> B -> C -> A -> B -> C)
  max_error_churn: 3                 # consecutive identical error code / fingerprint churn
  thought_similarity_threshold: 0.85 # reasoning text similarity threshold across turns
  max_thought_inertia: 3             # consecutive turns with high thought similarity
  burn_velocity_guard: true          # FinOps guard: track token churn during cycles
  max_cycle_token_waste: 2000        # token threshold tripping burn rate alert
  max_identical_intents: 5           # legacy global threshold (0 = disabled)
  action: alert_only                 # alert_only (default) | pause | circuit_break
  mode: default                      # default | watchdog (Tier 2 model/heuristic hook)
```

**Spine output:** `observer.alert` (`type: loop_cycle_detected` or `repeated_tool_intent`), enriched with:
- `pattern`: `ACTION_FIXATION`, `OSCILLATION_CYCLE`, `CHOREOGRAPHY_CYCLE`, `ERROR_STATUS_CHURN`, `REASONING_INERTIA`
- `remedial_directive`: Actionable prompt-steering recommendation to break the deadlock
- `cycle_entry_hash` & `cycle_recurrence_hash`: Immutable SHA-256 spine hashes providing non-repudiable audit proofs of algorithmic deadlock (EU AI Act Art. 14)
- `churn_tokens_estimate` & `burn_rate_spike`: FinOps cost indicators


### limit

```yaml
config:
  max_tool_calls_per_minute: 30   # 0 = disabled
  max_tokens_per_step: 8000
  max_cost_usd: 0.25              # 0 = disabled; tracks cumulative session USD spend
  warn_ratio: 0.8                 # emit note from this fraction of token or cost threshold
```

Tracks cumulative session USD spend from `estimated_cost_usd` (or `model` + `prompt_tokens` + `completion_tokens`) across `tool.result`, `tool.error`, `skill.dispatch`, `model.call`, and `turn.end` (deduplicated by `span_id`), emitting `cost_budget_warning` (`observer.note`) and `cost_budget_exceeded` (`observer.alert`).

### goal_drift / schedule_slo

See [example 11](../examples/11-scheduled-agent-slo/README.md) for `variables.goal`, `forbidden_topics`, `schedule`, and grace config.

---

## vs field services vs sequencer

| Layer | Doc | Role |
|---|---|---|
| **Observers** | this file | Parallel analytics / alerts on the spine |
| **Field services** | [field-services.md](field-services.md) | Twelve-service design vocabulary + roadmap |
| **Sequencer** | [sequencer.md](sequencer.md) | Declared step pipelines and gates |
| **Egress** | [guides/reference-tool-host-capstone.md](guides/reference-tool-host-capstone.md) | ToolHost bind and guarded execution |

Code: `aura/observers/presets/` · `aura/core/spectrum_services.py`
