# Using AURA

How to attach AURA to your agent loop — from lightweight audit logging to prescriptive pipelines.

→ New here? [onboarding.md](onboarding.md) walks install through session receipt.

---

## Choose a posture

| Posture | Goal | Typical setup |
|---|---|---|
| **Audit (loose coat)** | Wrap any custom loop and review what happened | `agent().session()`, `emit()`, rules optional |
| **Prescriptive (tight coat)** | Require declared steps, gates, and conformance | Sequencer spec, a tool host, gates, session export in CI |

See [comparison.md](comparison.md) for loose / tight / tailored framing and competitor positioning.

### Spectrum

Optional profile block selects autonomy posture — maps to the loose / tight / tailored coat metaphor ([#27](https://github.com/ARPAHLS/aura/issues/27)):

```yaml
spectrum:
  level: mid   # low = audit-only | mid = explicit rules | high = skill allowlist | full = + sequencer step_id
  services: [monitor, audit]   # wires presets when spectrum block present; audit is spine-only metadata
```

When the profile has a `spectrum` block but omits `services`, level defaults wire observers: `high` → monitor, `full` → monitor + break ([#77](https://github.com/ARPAHLS/aura/issues/77)). No `spectrum` block → backward-compatible, no auto wiring.

**Verified identity ([#73](https://github.com/ARPAHLS/aura/issues/73)):** `high` / `full` also default to requiring a **verified** operator from your IdP adapter at session open. Lite `aura_id` / `agent_ref` always exist; this gate applies to third-party verification only. Opt out with `spectrum.identity_required: false` or enforce a one-off run with `aura run --require-identity`.

`aura agent show` includes `effective_spectrum` and injected `enforcement_rules`. `aura agent set --spectrum-level high` merges into the existing spectrum block. `aura config show` includes a `spectrum_levels` reference table.

**Capabilities ([#48](https://github.com/ARPAHLS/aura/issues/48)):** `profile.capabilities[]` names intents and **secret refs** (not values). Egress `capability_scope` checks `capability_id` + allowed fields; a SecretBroker injects the live token only after allow. Spectrum `low` records misses without blocking; `mid`+ blocks. See [capabilities.md](capabilities.md).

**Schema at egress ([#78](https://github.com/ARPAHLS/aura/issues/78)):** `variables.schema_refs` holds named JSON Schema specs per tool (`on`: `call`, `result`, or `both`). At spectrum **high** / **full**, refs auto-wire as `schema_check` rules unless `spectrum.schema_enforcement: false`. **Mid** profiles need explicit `schema_check` rules in `profile.rules`. Violations block egress and emit audit finding `SCHEMA_VIOLATION`. Requires `jsonschema` (core dependency).

See [aura-levels.md](aura-levels.md) for the level table. Debug a full session receipt: `python scripts/aura_coat_flow_report.py --json`.

AURA is the **harness (coat)**, not the runtime. Your **body** owns the loop; AURA wraps it with **membrane** boundaries and an **audit trail**.

---

## Membrane model

```
Ingress → [ Body / host cavity ] → Egress → Audit sink
              ↑
         Observers (parallel subscribers)
```

| Boundary | Role |
|---|---|
| **Ingress** | Normalize agent context at session open (`membrane.ingress` event) |
| **Body** | Your loop — script, Skillware host, LangGraph, device |
| **Egress** | Policy + audit before tools/skills execute (`tool.intent` → `tool.call` → `tool.result`) |
| **Observers** | Parallel handlers on every spine event — monitoring, alerts, custom analytics |
| **Audit sink** | Append-only JSONL + session export on close |

Ingress and egress are **conceptual boundaries** implemented in `aura/membrane/`. Observers never block the host.

## Resource leases

When several agent sessions share one workspace, a `resource_lease` rule makes egress take a lock before the tool runs. The lock key comes from one tool argument.

```yaml
rules:
  - type: resource_lease
    tools: [edit_file, write_file]
    key_arg: path                  # args["path"] becomes the key
    prefix: "file:"                # file: keys are normalized against the project root
    mode: exclusive                # exclusive | shared
    scope: call                    # call: release after the tool runs | turn: hold until turn.end
    ttl_seconds: 30                # rolling; refreshed each time the session reuses the lease
    on_conflict: reject_with_hint  # reject_with_hint | block_and_wait
```

`tools` names tools, or skill ids for calls that go through a Skillware host; a rule naming the tool wins over one naming its skill. Each tool may appear in only one rule (a call takes one lease), and unknown rule keys are rejected, so a typo like `on_confilct` fails when the session opens instead of being ignored.

A conflicting call returns a `RESOURCE_LOCKED` dict with `resource`, `held_by_agent`, `held_by_session`, `expires_in_seconds` and a `remedial_directive`. It does not raise, and the tool does not run. Inside a sequencer, a denied skill step ends with `status: denied`, is retried per the step's `retry` policy, and otherwise fails the run, so conformance does not count it as completed. With `block_and_wait`, sessions are ordered by Wait-Die: an older session waits up to `max_wait_seconds`, and a younger one gets the hint at once and has its other leases released, so waits can never form a cycle.

The `key_arg` value must be one non-empty string or integer. If it is absent or `null` (an optional argument), the tool runs without a lease, the spine records `resource.skipped` and the verdict becomes `warn`. Any other value, such as a list, a dict or an empty string, returns an `INVALID_RESOURCE_KEY` hint and the tool does not run. A `file:` key names the file by its absolute path, Unicode-normalized and case-folded, so `SRC/A.py` and `src/a.py` share one lock, the same file shares one lock whichever project root a session uses, and the same relative path in two projects never collides. Events and hints show the path relative to the session's project (`file:src/a.py`). When `key_arg` is credential-like (`api_key`, `*_token`, `password` and so on), the lock is on a SHA-256 digest of the value, so the credential never reaches events, hints or lock files.

Turn-scoped leases are released on `turn.end` (even when another rule rejects that event) or session close. A lease that a running call still uses, including one shared by parallel calls from the same session, is released when the last of those calls returns. That includes a sync tool whose async `timeout=` fired: its worker thread keeps the lease until the tool actually returns. A skill's own `aexecute` that hands sync work to a thread should use `async_to_thread_with_lease` (from `aura.membrane`) instead of `asyncio.to_thread`, so that thread keeps the lease too. `MockSkill` and the Skillware wrappers do; a thread started with plain `asyncio.to_thread` can outlive the lease.

`close()` always completes. If the backend can't release a lease (for example a lock-file error), the spine records `resource.backend_error`, close retries it once more, and otherwise the lease expires by TTL. If an agent never emits `turn.end`, the lease lapses `ttl_seconds` after its last use, and never outlives `max_ttl_seconds`.

Settings go under `resources` in `config.yaml` or `aura.project.yaml`. Keys you leave out keep these defaults, and every number (here and a rule's `ttl_seconds`) must be finite:

```yaml
resources:
  backend: memory                  # memory: one process | file: lock files shared across processes
  max_ttl_seconds: 300
  max_wait_seconds: 10
  poll_interval_seconds: 0.1
  escalation_threshold: 5          # this many conflicts on one key in the window sets escalate: true
  escalation_window_seconds: 60
```

The `file` backend keeps leases in `.aura/locks/` (project storage) or `$AURA_HOME/locks/`. Each key's holders are read and written under an OS lock on a `.lock` file (`flock` on POSIX, `msvcrt.locking` on Windows), which the OS drops when its holder exits, so a crash can't wedge a key. A lease whose holder process has exited on the same host is taken over without waiting for its TTL. An unreadable lease file is moved aside as `<name>.corrupt` and the key carries on without it. If the backend fails (for example a lock wait times out), the call returns a `RESOURCE_UNAVAILABLE` hint instead of raising. Async tool calls do this backend work off the event loop; the releases at turn end and session close run on the thread that emits `turn.end` or closes the session.

## Session close and export

When a session closes with export enabled (the default), AURA writes three files under the configured sessions directory:

| File | Use |
|---|---|
| `{session_id}.jsonl` | Append-only event trail, including the hash chain |
| `{session_id}.summary.json` | Identity, conformance, and the `AuditReport` receipt |
| `{session_id}.otel.jsonl` | Span-shaped export for telemetry tools; written on close by default, refreshed by `aura export-otel` |

The summary's `audit_report` contains the verdict (`pass`, `warn`, or `fail`), a scorecard, findings, recommendations, and `hash_chain_valid`. A passing conformance check can still produce a `warn` verdict when the report finds advisory issues; inspect the findings before treating a run as complete. When a gated call is approved, its `principal` is recorded in the audit trail and appears in the summary and OTel export as `aura.principal`.

```json
{
  "audit_report": {
    "verdict": "pass",
    "scorecard": {"policy": {}, "tools": {}, "sequencer": {}, "events": 12},
    "findings": [],
    "recommendations": [],
    "hash_chain_valid": true
  }
}
```

Use the CLI to review the receipt or feed structured output to CI:

```bash
aura report show aura_sess_xxxxxxxxxxxx
aura report show aura_sess_xxxxxxxxxxxx --json
aura export aura_sess_xxxxxxxxxxxx
aura export-otel aura_sess_xxxxxxxxxxxx
aura verify chain ~/.aura/sessions/aura_sess_xxxxxxxxxxxx.jsonl
```

See [outputs.md](outputs.md) for the complete artifact schema and [comparison.md](comparison.md) for comparing two summary files. If the JSONL hash chain is broken, `aura verify chain` reports the first affected event and exits with status 1.

With `export=False`, no files are written, but `run.summary` and `run.audit_report` are still populated when the context exits — use them for tests and programmatic gates. After close, further `emit` or `approve` calls raise `SessionClosedError`.

---

## Python SDK (primary)

```python
from aura import agent, configure
from aura.hosts import SkillwareHost, MockSkill

configure()

ag = agent(
    "pipeline-bot",
    skills=["research", "gmail"],
    sequencer={"steps": [...]},
    rules=[{"type": "confirm_before", "tools": ["send"]}],
)

with ag.session(mode="task") as run:
    host = SkillwareHost(run._session)
    host.register(MockSkill("research", {"search": lambda a: {"hits": 1}}))
    run.run_sequencer(host=host)
```

| API | Purpose |
|---|---|
| `configure()` | Merge global + project config |
| `agent(name)` | Get/create agent profile |
| `agent.session()` | Open session, auto-export on close |
| `run.summary` / `run.audit_report` | In-memory receipt (always built; disk write optional via `export=`) |
| `session(identity_adapter=...)` / `operator=` | Optional verified operator trailer ([#55](https://github.com/ARPAHLS/aura/issues/55)) |
| `run.emit(kind, payload)` | Append audited event |
| `run.approve(request_id, principal="operator@corp")` | Satisfy confirm/gate and record the approver |
| `run.run_sequencer(host=...)` | Run declared step pipeline |
| `current_session()` | Active handle inside context |

Submodules: `aura.sequencer`, `aura.hosts`, `aura.observers`, `aura.membrane`.

---

## Sequencer vs emergent tool loop

| | **Sequencer** | **Emergent agent loop** |
|---|---|---|
| Control | You declare step order upfront | Model chooses tools step-by-step |
| Conformance | Declared steps vs spine on close | Rule checks per event only |
| Use case | Compliance pipelines, SOPs | Open-ended research, chat |

Both can coexist: run a sequencer inside a session, or emit events manually in a free-form loop.

Step types: `skill`, `op`, `prompt`, `gate`, `subflow`. Gates: `human_confirm`, `constitution`, `budget`.

→ [sequencer.md](sequencer.md) · [skillware-integration.md](skillware-integration.md)

---

## Observers

Register global or per-session subscribers:

```python
from aura.observers import CallableObserver, get_registry

get_registry().register(CallableObserver("metrics", lambda e: print(e["kind"])))
```

Profile observers (by id) attach at session open. Handlers must be non-blocking.

Packaged presets: `preset: monitor`, `preset: break`, `preset: limit`, `preset: goal_drift`, `preset: schedule_slo` — canonical config and wiring in [observers.md](observers.md). Quick start: [examples/07-observer-presets](../examples/07-observer-presets/), [examples/11-scheduled-agent-slo](../examples/11-scheduled-agent-slo/).

**Escalation playbooks ([#47](https://github.com/ARPAHLS/aura/issues/47)):** add `escalations[]` on the **agent profile** (not manifest bindings) to run log / alert / nudge / pause / email / wake / custom actions when the spine emits `slo.missed`, `conformance.drift`, `observer.alert`, or `constraint.violated`. Tour: [example 12](../examples/12-escalation-playbooks/). See [observers.md — Escalation playbooks](observers.md#3-escalation-playbooks--profileescalations-47).

When a profile includes a `spectrum` block, `spectrum.services[]` wires packaged presets at session open ([#77](https://github.com/ARPAHLS/aura/issues/77)). Explicit `profile.observers[]` wins over duplicate service presets.

---

## CLI

Mirrors the SDK for agent management and script runs:

```bash
aura                    # interactive splash + menu (after pip install)
aura --help             # grouped command reference
aura config show        # merged config + resolved paths
aura paths              # view paths; set-project / set-storage persist YAML
aura agent create my-bot --purpose "compliance"
aura agent set my-bot --ref acme/my-bot --skill research --variable model=llama3.2
aura run my-bot examples/04-sequencer-pipeline/main.py
aura logs aura_sess_xxxxxxxxxxxx
aura export aura_sess_xxxxxxxxxxxx
aura report show aura_sess_xxxxxxxxxxxx
aura report show aura_sess_xxxxxxxxxxxx --json
aura verify chain ~/.aura/sessions/aura_sess_xxxxxxxxxxxx.jsonl
```

Profiles live as JSON under `{AURA_HOME}/agents/`. Global defaults: `~/.aura/config.yaml`. Project overrides: `{project}/aura.project.yaml`. Store **secret refs** on `capabilities[].secret.ref` (or env vars for body APIs); never put live keys in profile JSON. See [capabilities.md](capabilities.md).

Interactive menu: **agents** (list/show/create/edit), **sessions**, **run**, **paths**, help, version.

---

## YAML agent profiles

Agent fields (JSON on disk under `~/.aura/agents/`):

```yaml
name: compliance-bot
purpose: Research → draft → approve → notify
skills: [research, gmail]
sequencer:
  steps:
    - id: research
      type: skill
      ref: research
      config: { tool: search, args: { query: "..." } }
    - id: notify
      type: skill
      ref: gmail
      gates: [human_confirm]
      config: { tool: send, args: { to: "team@example.com" } }
rules:
  - type: confirm_before
    tools: [send]
capabilities:
  - id: shop-x-milk
    tool: payment
    allowed: { merchant: shop-x, item: milk, card: Y }
    secret: { ref: env:AURA_CAP_SHOP_X_CARD_Y }
observers:
  - id: slack-alerts
```

Schema: [sequencer.schema.json](../spec/sequencer.schema.json)

---

## Optional Skillware

```bash
pip install "machine-aura[skillware]"
```

Skillware >= 0.6.2 (see [skillware-integration.md](skillware-integration.md#version-compatibility)) runs inside the body; AURA wraps `execute()` / `aexecute()` at egress and bridges `SkillContext` audit hooks into the spine.

---

## What AURA does not own

- Model inference or tool implementation (body / Skillware)
- Full batch eval (RAGAS) — export feeds eval pipelines later
- HTTP fleet API — deferred

→ [comparison.md](comparison.md) · [ROADMAP.md](ROADMAP.md)
