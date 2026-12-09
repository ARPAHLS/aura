# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Resource leases at egress** — `resource_lease` rules lock a tool argument (for example a `file:` path) across agent sessions before secrets are injected. A conflicting call returns a `RESOURCE_LOCKED` hint instead of raising; `on_conflict: block_and_wait` orders sessions with Wait-Die so waits never deadlock. Leases are scoped to the call or the turn, expire by rolling `ttl_seconds` capped at `max_ttl_seconds`, and can be shared across processes with `resources.backend: file`. An absent or `null` `key_arg` runs the tool unlocked and records `resource.skipped` (finding `RESOURCE_LEASE_SKIPPED`); any other unusable value is denied with `INVALID_RESOURCE_KEY`. `file:` keys are absolute, case-folded paths (shown project-relative in events); credential-like `key_arg` values are locked by digest; `ttl_seconds` and `resources` settings must be finite. Rules may name a skill id, unknown rule keys and a tool covered by two rules are rejected, and a sequencer step denied a lease ends `denied` and fails the run. A sync tool or skill whose async `timeout=` fires keeps its lease until its thread returns; skills that offload sync work themselves use the new `async_to_thread_with_lease`. New spine events `resource.acquired`, `resource.conflict`, `resource.released`, `resource.lost`, `resource.skipped`, `resource.invalid_key` and `resource.backend_error` (finding `RESOURCE_BACKEND_ERROR`; the call gets a `RESOURCE_UNAVAILABLE` hint); `resource.conflict` is an escalation trigger ([GH #94](https://github.com/ARPAHLS/aura/issues/94)).

### Changed

- *(none yet)*

### Fixed

- *(none yet)*

## [0.3.7] - 2026-11-21

### Added

- *(none yet)*

### Changed

- *(none yet)*

### Fixed

- *(none yet)*

## [0.3.7] - 2026-11-21

### Added

- **Signed audit pack export ([#50](https://github.com/ARPAHLS/aura/issues/50))** — opt-in `signed_pack=True` on `ag.session()` / `export_session()` emits `export.signed_pack` on the spine and writes `{session_id}.pack.json` atomically with `chain_root`, artifact SHA-256 digests, and detached `hmac-sha256` (zero-dependency default) or `ed25519` (when `cryptography` is installed) signature; offline verification via `verify_audit_pack()` and `aura verify pack <path> [--key ...]`.
- **AURA-native coat ops ([#49](https://github.com/ARPAHLS/aura/issues/49))** — `aura/core/coat_ops.py` (`WebhookCoatOp` with SSRF URL validation and HMAC-SHA256 `X-AURA-Signature` signing, `SmtpCoatOp` via stdlib `smtplib`, `CallableCoatOp`, `CoatOpDispatcher`, and `CoatOpRunner` for membrane-level Skillware/mock scans through `SkillwareHost` egress); `EscalationEngine` and `ag.session(coat_ops=...)` dispatch `escalation.email` and `escalation.wake` with `delivery: "sent" | "failed" | "stub"` on the spine; `examples/17-coat-ops-delivery/`, `scripts/aura_coat_ops_stress_sim.py`, and `tests/test_coat_ops.py`.
- **Skillware 0.6.2+ dispatch audit bridge & dual-ledger verification** — `SkillwareHost.create_context()`, `SkillwareHost.from_skill_context()`, and `create_dispatch_audit_hook()` bridge Skillware `SkillContext` `on_dispatch` events into AURA's `AuditSpine` (`skill.dispatch`) with correlated `trace_id`/`span_id` and deduplicated FinOps telemetry (single-ledger default); optional `audit_log_path` + `verify_dual_audit_chain(aura_jsonl, skillware_jsonl)` + `aura verify chain <path> --skillware-log <sw_jsonl>` cross-verify dual SHA-256 hash chains and detect tampering, truncation, or unanchored shadow executions; out-of-band `SkillContext` dispatches bypassing AURA egress emit `skill.egress_bypass` and surface audit finding `UNGUARDED_SKILL_DISPATCH` (`severity: high`).
- **Egress FinOps telemetry, provenance promotion, OTel GenAI conventions & USD cost circuit breaker** — `aura/core/finops.py` (`estimate_cost_usd`, `get_model_pricing_table`, `summarize_session_finops`) aligned with Skillware's `MODEL_PRICING_PER_1M`; `guarded_tool_call` and `guarded_tool_call_async` share unified `_egress_preflight`/`_egress_emit_*` helpers and record `latency_ms`, `model`, token counts, `estimated_cost_usd`, `error_type`, and Skillware `provenance.report_hash` (`provenance_hash`) in spine `telemetry` and OTel spans (`aura.*` + OpenTelemetry GenAI semantic attributes `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.tool.name`, `error.type`, numeric `start_time_unix_nano`, and `ERROR` span status on failures); `AuditReportBuilder` adds `scorecard.finops` and `scorecard.skillware`; `LimitObserver` adds optional `max_cost_usd` budget warnings (`cost_budget_warning`), breach alerts (`cost_budget_exceeded`), and `model_pricing` overrides.
- **Manifest v2 validation, physical substrate safety gate & credential isolation** — `validate_skill_manifest()`, `normalize_skill_manifest()`, `extract_manifest_taxonomy()`, `has_physical_target()`, `requires_physical_approval_gate()`, and `ManifestValidationError` in `aura/hosts/manifest.py` (delegating to `skillware.core.manifest_schema` with zero-dependency fallback); `SkillwareHost` supports `manifest_validation="warn" | "strict" | "off"` and `hardware_gate="auto" | "confirm" | "off"` (auto-gating exclusively physical `hardware`/`bioware` skills or any physical skill at `high`/`full` spectrum while keeping dual-domain `[software, hardware]` math tools unblocked at default/low/mid spectrum), records taxonomy/deprecation/validation on `skill.registered`, auto-wires manifest `parameters` JSON Schemas into egress `schema_check` rules at spectrum `high`/`full`, and bridges AURA's `SecretBroker` to Skillware 0.6 `credential_fn` / `secret_provider` without mutating `os.environ`.
- **Async egress execution & thread-safe audit spine** — `guarded_tool_call_async`, `AsyncToolHost`, `AsyncSkillExecutor`, `SkillwareHost.aexecute()` (with `max_concurrency` semaphore and per-call `timeout` auditing), `SkillwareRegistrySkill.aexecute()`, and `MockSkill.aexecute()`; `AuditSpine` now guards hash-chain appends with a `threading.RLock` for concurrent async/thread-pool safety.
- **Skillware runtime introspection & demo/stress coverage** — `skillware_version()` and `skillware_capabilities()` in `aura.hosts`; new runnable example `examples/16-skillware-audit-bridge/`; dedicated stress simulation `scripts/aura_skillware_06_stress_sim.py` (12 scenarios) and test suites `tests/test_skillware_06_integration.py` and `tests/test_skillware_06_stress_sim.py`.

### Changed

- **PyPI package rename (`aura-harness` -> `machine-aura`)** — renamed the distribution package from `aura-harness` to `machine-aura` (`pip install machine-aura`); the importable Python package (`import aura`) and CLI (`aura`) remain unchanged, and existing `aura-harness<=0.3.6` releases remain available on PyPI.
- **Skillware compatibility** — bumped optional `[skillware]` and `[integrations]` extras from `skillware>=0.5.4,<0.6` to `skillware>=0.6.2,<0.7` in `pyproject.toml`; updated `docs/skillware-integration.md`, `docs/guides/aura-on-skillware.md`, `docs/outputs.md`, `docs/observers.md`, `docs/using-aura.md`, `docs/sequencer.md`, `docs/TESTING.md`, `integrations/skillware/README.md`, and `spec/aura-event.schema.json`.
- **Unified secret pattern redaction** — `aura/core/payload_redaction.py` (`redact_secret_patterns`) now scrubs raw credential patterns (`sk-...`, `gh[pousr]_...`, `AIza...`, `AKIA...`, `glpat-...`, `xox[bp]-...`, `Bearer ...`, PEM private keys) across all free-form string fields and error messages, adds `access_key`/`secret_key` key detection, preserves FinOps token counters (`prompt_tokens`, `completion_tokens`, `tokens_saved`, `new_tokens`), and adds a 32-level recursion depth guard; `aura/sequencer/pii_mask.py` aligned with `AIza`, `gh[usr]_`, and PEM patterns.

### Fixed

- *(none yet)*

## [0.3.6] - 2026-10-16

### Fixed

- **Stale agent name aliases** — renaming or archiving an agent now removes previous name aliases from the registry.

### Added

- **Break observer trajectory cycle detection and loop governance ([#93](https://github.com/ARPAHLS/aura/issues/93))** — enhanced `BreakObserver` (`preset: break`) with sliding-window trajectory cycle detection: 1-cycle action fixation (A -> A -> A), 2-cycle alternating state oscillation (A <-> B <-> A <-> B), 3-cycle execution choreography (A -> B -> C -> A -> B -> C), error status fingerprint churn (consecutive identical error codes/messages), and reasoning inertia text similarity sensor (>85% SequenceMatcher ratio across consecutive turn thoughts); FinOps loop burn-velocity guard (`burn_velocity_guard`, `max_cycle_token_waste`) tracking wasted token churn during runaway cycles; non-repudiable cryptographic proof hashes (`cycle_entry_hash`, `cycle_recurrence_hash`) captured from the immutable SHA-256 audit spine conforming to EU AI Act Article 14 human oversight standards; actionable `remedial_directive` steering strings in `observer.alert` payloads; full integration with `profile.escalations[]` (`on: observer.alert`); audit report scorecard `scorecard.observers = {alerts, loop_cycles}` and finding `COGNITIVE_CYCLE_DETECTED` (`severity: warn`); optional Tier 2 `mode: "watchdog"` with pluggable callback; dedicated stress simulation `scripts/aura_break_loop_stress_sim.py` and test suite `tests/test_observer_break_loop.py`.
- **Sequencer middleware and PII masking ([#58](https://github.com/ARPAHLS/aura/issues/58))** — two-tier PII sanitization engine: Tier 1 zero-dependency regex with algorithmic Luhn validation for credit cards, RFC emails, E.164/NANP phones, SSNs, IPv4/IPv6, API keys/JWTs/UUIDs, and IBAN; Tier 2 pluggable `PiiMaskerProvider` protocol for contextual NER models (Presidio, Skillware, ARPA `micro-f1-mask` 270M); masking strategies (`redact`, `mask`, `pseudonymize` / `tokenize`) with deterministic session-scoped pseudonym tokens preserving entity equivalence across multi-step agent reasoning; integration via `MiddlewarePolicy` / `MiddlewareStack` at step boundaries (`scope: per_step`, inbound/outbound) and explicit pipeline step op (`type: op, ref: middleware.pii_mask`); `strict: true` raises `ConstraintViolation` on detection; spine event `middleware.applied` captures detection metrics with zero raw PII written to spine; audit report scorecard `scorecard.middleware = {applied, pii_redactions}` and `PII_MASKED` finding (`severity: info`); dedicated stress simulation `scripts/aura_pii_stress_sim.py` and test suite `tests/test_sequencer_pii_mask.py`.
- **Capability inject for multiple secrets and HTTP headers ([#86](https://github.com/ARPAHLS/aura/issues/86))** — capability declarations support multi-target secret injection via `inject: [{ref, as, prefix}]` alongside single-secret `secret: {ref, as}` backward compatibility; supports nested dot-paths into `args` (e.g. `aws_access_key_id`) and `headers` (e.g. `headers.Authorization`); optional value `prefix` (e.g. `"Bearer "`); `ToolHost.execute` protocol and `SkillwareHost.execute` forward `headers` to executor callables; agent spoofed header keys stripped at egress; all injected secret values registered for leak scrubbing on `tool.result`; `strict_args` reserves all injected target paths; `InjectTarget` exported from `aura` and `aura.core.capabilities`; CLI parity; stress sim scenarios `capability_multi_secret_dual` and `capability_header_authorization` (18 scenarios total).
- **Egress schema and constitution checks ([#78](https://github.com/ARPAHLS/aura/issues/78))** — profile `variables.schema_refs` (named JSON Schema specs per tool) and explicit `schema_check` constraint rules validate `tool.call` args and/or `tool.result` payloads at egress; spectrum `high` / `full` auto-wires refs when `schema_enforcement` is not false; audit finding `SCHEMA_VIOLATION`; conformance `schema` check on close; `session.open` and `aura agent show` spectrum summary include `schema` block; `merged_profile_rules()` helper for session/CLI parity; stress sim `schema_high_bind` scenario; depends on `jsonschema`.
- **Capability broker ([#48](https://github.com/ARPAHLS/aura/issues/48))** — profile `capabilities[]` declares named intents and secret **refs** only; constraint `capability_scope` on `tool.call`; SecretBroker (`EnvSecretBroker`, `MapSecretBroker`, `CallableSecretBroker`, `ChainSecretBroker`) injects the live token after allow; spine/summary/OTel redact secret-like keys and injected values; spectrum `low` records misses (`audit_only`, finding `CAPABILITY_AUDIT`) while `mid`+ blocks (`CAPABILITY_DENIED`); unresolved refs emit `tool.error` / `SECRET_BROKER_ERROR`; `capability.injected` records ref not value; CLI `aura agent set --capabilities-json` / `--capabilities-file`; `session(secret_broker=...)`; example `examples/14-capability-broker/`; stress sims `scripts/aura_capability_stress_sim.py` (16 scenarios) and six host-sim coats (33 host scenarios total).
- **Escalation playbooks ([#47](https://github.com/ARPAHLS/aura/issues/47))** — profile `escalations[]` (agent registry / SDK — not manifest bindings) maps trigger events (`slo.missed`, `conformance.drift`, `observer.alert`, `constraint.violated`) to actions (`log`, `alert`, `nudge`, `pause`, `email`, `wake`, `custom`); spine events `escalation.fired`, `membrane.nudge`, `escalation.email`; destructive `pause` requires spectrum ≥ mid and uses `escalation_pause` + `approve()`; session-only `escalation_handler` callback; audit finding `ESCALATION_FIRED`; example `examples/12-escalation-playbooks/` (six scenarios); stress sim `escalation_slo_playbook` scenario (27 total).
- **Verified identity via spectrum ([#73](https://github.com/ARPAHLS/aura/issues/73))** — `spectrum.identity_required` and level defaults (`high` / `full` → verified operator mandatory when a profile has a `spectrum` block); session open fails with `IdentityRequiredError` when policy requires verified IdP identity and none resolves; lite `aura_id` / `agent_ref` unchanged; `session.open` spectrum summary includes `verified_identity_required` + source; audit finding `VERIFIED_IDENTITY_REQUIRED`; `aura run --require-identity` session override; `aura agent show` / `aura config show` document policy.
- **Spectrum services runtime activation ([#77](https://github.com/ARPAHLS/aura/issues/77))** — `spectrum.services[]` wires packaged observer presets at session open when a profile has an explicit `spectrum` block; level-aware defaults (`high` → monitor, `full` → monitor + break); `audit` stays spine-only; **`preset: limit`** for rate/token budget notes and alerts; `goal_drift` and `schedule_slo` in the service map; `spectrum.service_config.{service}` overrides; optional `strict_services` for unknown service names; `session.open` includes `services_activation` summary; `aura agent set` merges spectrum patches without dropping level or services; stress sim + coat flow report scenarios.
- **Observers guide** — [docs/observers.md](docs/observers.md): canonical preset catalog, config reference, and `observers[]` vs `spectrum.services[]` wiring.

### Changed

- **Spine payload redaction** — `session.emit` always redacts secret-like keys (`token`, `api_key`, `password`, `authorization`, `*_secret`, …) and injected secret values on JSONL / summary / OTel. Usage counters (`tokens`, `token_count`) are kept. Applies even when `capabilities[]` is empty.
- **Examples layout** — all runnable demos live in numbered folders `examples/01-*` … `examples/14-*` with `main.py` + `README.md` (moved former flat scripts into `01-minimal-loop`, `02-guarded-tools`, `03-task-mode`, `04-sequencer-pipeline`, `09-audit-pipeline`; operator identity → `13-operator-identity`; capability broker → `14-capability-broker`).
- **Documentation** — removed internal backlog [docs/guides/skillware-follow-ups.md](docs/guides/skillware-follow-ups.md) from public docs; deferred work stays in [ROADMAP.md](docs/ROADMAP.md) and local `AURA_PLAN.md` / `issues/`; preset YAML consolidated under `observers.md` (trimmed duplicate sections in [skillware-integration.md](docs/skillware-integration.md)).

## [0.3.5] - 2026-09-06

### Added

- **Goal drift and schedule SLO observers ([#46](https://github.com/ARPAHLS/aura/issues/46))** — `preset: goal_drift` emits `conformance.drift` when tool payloads diverge from profile `variables.goal` / forbidden topics; `preset: schedule_slo` emits `slo.missed` when required work is incomplete by deadline + grace; `aura/core/goal_slo.py` resolver; audit report findings `GOAL_DRIFT` / `SCHEDULE_SLO_MISS`; conformance `goal_slo` check; example `examples/11-scheduled-agent-slo/`.
- **Ollama integration ([#20](https://github.com/ARPAHLS/aura/issues/20))** — `integrations/ollama/llama_loop.py` stdlib HTTP body loop; README; mocked HTTP test; docs index distinguishes Ollama-only vs Ollama+Skillware paths.
- **Integrations layout ([#19](https://github.com/ARPAHLS/aura/issues/19))** — top-level `integrations/README.md` stack index; Skillware `mock_tools.py` / `live_tools.py` entrypoints; LangGraph stub; doc links from getting-started and provider READMEs.
- **Audit pipeline example ([#23](https://github.com/ARPAHLS/aura/issues/23))** — `examples/audit_pipeline.py`: two sessions, audit report receipt, programmatic compare, hash-chain verify, OTel export assert, CLI follow-ups (mock ToolHost; no Skillware required).
- **Tailored metrics snapshot example** — `examples/10-observer-metrics-snapshot/`: AURA-native Monitor preset + `metrics_snapshot` observer note; documents export hook for playbooks without third-party KPI skills.
- **Host stress simulation** — `scripts/aura_host_stress_sim.py` + `tests/test_host_stress_sim.py`: twenty-six scenarios (loose/tight/tailored coats, spectrum bind, verified-identity gate, Skillware paths, sequencer, observers, export).
- **Coat flow report** — `scripts/aura_coat_flow_report.py`: structured session breakdown per spectrum level (agent, skills, timeline, audit receipt).
- **Audit pipeline CI assert** — `tests/test_audit_pipeline_otel.py` verifies OTel export bytes from `examples/audit_pipeline.py`.

### Changed

- **Spectrum enforcement ([#27](https://github.com/ARPAHLS/aura/issues/27))** — `spectrum.level` on profiles injects egress rules at session open (`low` audit-only, `high` skill allowlist, `full` sequencer `step_id` required); `sequencer_required` constraint; `aura agent set --spectrum-level`; `aura agent show` includes `effective_spectrum`; `aura config show` includes `spectrum_levels` reference; `session.open` carries spectrum summary.
- **Skillware compatibility** — optional extra `skillware>=0.5.4,<0.6` (auto patch within 0.5.x; conscious bump at 0.6); docs for `SkillContext`, named chains vs AURA sequencer, version policy in [skillware-integration.md](docs/skillware-integration.md).
- **`docs/comparison.md` ([#39](https://github.com/ARPAHLS/aura/issues/39))** — refresh for shipped egress, audit report, and hash chain; loose / tight / tailored coat section; host-agnostic ToolHost framing (Skillware as reference adapter); trim stale v0.1 / intercept-roadmap voice; fix Gatekeeper roadmap link ([#56](https://github.com/ARPAHLS/aura/issues/56)); INDEX and getting-started link blurbs.
- **Verified operator identity ([#55](https://github.com/ARPAHLS/aura/issues/55))** — optional identity adapters (manual, mock, OIDC, Auth0); `identity.bound` spine event; `ids.operator` on all event trailers; export redaction; `aura identity show`; profile `types` with `role: identity`.
- **Session lifecycle invariants ([#15](https://github.com/ARPAHLS/aura/issues/15))** — strict closed-session errors (`SessionClosedError`, `SessionAlreadyOpenError`); `export=False` builds in-memory `summary` and `audit_report` on `SessionRun`; atomic summary + OTel commit on export; frozen `declared_rules` / `open_snapshot_hash` at open (runtime rule merges via skill bind still apply to constraints); `trace_id` on summary export.
- **Documentation sweep ([#14](https://github.com/ARPAHLS/aura/issues/14))** — `docs/INDEX.md` three-tier entry (Start / Build / Decide + Optional vision); demoted narrative, three-rings, aura-levels, field-services; refreshed architecture, concepts, stack-position, field-services shipped vs planned; fixed stale v0.2 voice in getting-started and concepts.

## [0.3.4] - 2026-08-26

### Added

- **Onboarding guide** — [docs/onboarding.md](docs/onboarding.md) step-by-step flow: posture, identity, body wiring, receipt review ([#13](https://github.com/ARPAHLS/aura/issues/13)).
- **`aura report show`** — print a human-readable audit report, or use `--json` for CI output ([#25](https://github.com/ARPAHLS/aura/issues/25)).
- **Session close and export guide** — `using-aura.md` now covers audit reports, export commands, and receipt review ([#37](https://github.com/ARPAHLS/aura/issues/37)).
- **Break observer preset** — `observer.alert` on repeated tool intents ([#34](https://github.com/ARPAHLS/aura/issues/34)).
- **Sequencer `when`** — conditional step skip with `sequencer.step.skipped` on the spine.
- **Ingress bind enrichment** — `host.bind`, `bound_skill_ids`, `session_snapshot_hash` on `skill.registered` ([#33](https://github.com/ARPAHLS/aura/issues/33)).
- **OTel promoted attributes** — `aura.agent_ref`, `aura.policy_version`, `aura.principal`, `aura.skill_id` on spans ([#35](https://github.com/ARPAHLS/aura/issues/35)).
- **Capstone guide** — [docs/guides/reference-tool-host-capstone.md](docs/guides/reference-tool-host-capstone.md) ([#40](https://github.com/ARPAHLS/aura/issues/40)).
- **Examples 07–08** — observer presets demo, emit-only loose coat ([#41](https://github.com/ARPAHLS/aura/issues/41)).
- **`aura verify chain <path>`** — validate an exported JSONL hash chain for CI and archive checks, reporting the first broken `event_id`.
- **Python 3.13** package classifier — matches the CI matrix and `requires-python = ">=3.10"` ([GH #10](https://github.com/ARPAHLS/aura/issues/10)).
- **Core test coverage (GH #4)** — config layers, legacy + ULID coexistence, tampered JSONL → audit report `HASH_CHAIN_BROKEN`, constraint allow/deny/token matrix, session mode + project storage paths, compare `agent_ref` / `hash_chain_valid` diffs.
- **`AuditSpine.from_jsonl()`** — reload spine from disk for verify/tamper checks.
- **Compare sessions** — `agent_ref.same` and `hash_chain_valid` fields in diff output.
- **`aura agent set`** — update `agent_ref`, purpose, skills, variables, ids, and rules on existing profiles.
- **`aura config show`** — merged global/project config and resolved registry/sessions paths.
- **`aura paths`** — view paths; **`set-project`** and **`set-storage`** persist settings to YAML.
- **Interactive paths submenu** — replaces read-only home; agents menu adds **edit** wizard.
- **Splash polish** — blank line above ASCII logo; smoother Rich truecolor gradient on Windows Terminal.
- **`ToolHost` protocol** — host-agnostic contract in `aura.hosts`; `SkillwareHost` as reference adapter ([#22](https://github.com/ARPAHLS/aura/issues/22), [#12](https://github.com/ARPAHLS/aura/issues/12)).
- **Skill manifest merge at bind** — `MockSkill.manifest` / skill manifest merged into session rules; `skill.registered` spine event ([#32](https://github.com/ARPAHLS/aura/issues/32)).
- **Monitor observer preset** — profile `{ preset: monitor }` for after-call analytics; `observer.note` on spine ([#31](https://github.com/ARPAHLS/aura/issues/31)).
- **`integrations/skillware/`** — reference adapter index ([#19](https://github.com/ARPAHLS/aura/issues/19)).
- **Skillware registry loader** — `load_registry_skill`, `SkillwareHost.register_registry_skill`, `from_registry` ([#12](https://github.com/ARPAHLS/aura/issues/12)).
- **Integration scripts** — `reference_tool_host.py` (mock/live), `ollama_skill_loop.py` (Ollama + real skills).
- **Cloud body loops** — OpenAI, Anthropic, Gemini scripts under `integrations/` with provider READMEs.
- **Examples 05–06** — skill-type tour and sequencer skill chain (`SKILLWARE_LIVE=1` for registry skills).
- **Guide** — [docs/guides/aura-on-skillware.md](docs/guides/aura-on-skillware.md), follow-ups in [skillware-follow-ups.md](docs/guides/skillware-follow-ups.md).
- **`[integrations]` extra** — `skillware`, `ollama`, `openai`, `anthropic`, `google-generativeai` optional deps.

### Changed

- **Reusable CI workflow** — `.github/workflows/reusable-test.yml` shared by PR CI and PyPI publish; fixes publish drift (flake8 scope, `--ignore=tests/integration`) ([#17](https://github.com/ARPAHLS/aura/issues/17)).
- **Docs sync (post–#12)** — INDEX, ROADMAP, integration guides, follow-ups backlog, OTel/observer sections aligned with PR #43 closure ([#41](https://github.com/ARPAHLS/aura/issues/41), [#22](https://github.com/ARPAHLS/aura/issues/22)).
- **Examples layout** — examples use a flat top-level script layout ([#21](https://github.com/ARPAHLS/aura/issues/21)).
- **Example 06** — compress step skips when scan `is_safe` is false (sequencer `when`).
- **PR CI** — `lint-test` now covers Python 3.10–3.13 on Ubuntu (`fail-fast`); publish remains a 3.12 release gate ([GH #10](https://github.com/ARPAHLS/aura/issues/10)).
- **`AgentRegistry.update_profile`** — registry ref/alias maps stay consistent when `agent_ref` changes.
- **Global config** — optional persisted `project_dir` in `~/.aura/config.yaml`.

## [0.3.3] - 2026-08-21

### Added

- **PR CI workflow** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) — `lint-test` job on pull requests and pushes to `main` (black, flake8, pytest).
- **Test suite** — shared `tests/conftest.py`; new `test_cli.py`, `test_core_gaps.py`, and `test_examples_smoke.py` (49 tests; example script smoke runs).
- **CI coverage report** — `pytest --cov=aura --cov-report=term-missing` in PR and publish workflows (report only, no gate).

### Changed

- **`docs/comparison.md`** — membrane vs prompt-harness positioning, session receipt language, shipped scope through v0.3.4.
- **`docs/TESTING.md`**, **`CONTRIBUTING.md`**, **`docs/PUBLISHING.md`** — CI parity, coverage expectations, publish trigger docs.

### Fixed

- **Publish workflow** — removed duplicate `v*` tag trigger (tag + GitHub Release no longer double-publishes); `skip-existing: true` for safe manual re-runs.

## [0.3.2] - 2026-08-20

### Changed

- **Publish workflow** — GitHub `pypi` environment with PyPI project URL so Deployments appear in the repo sidebar.

### Fixed

- **README badges** — single row: Version, DOI, License, Powered by (PyPI project page refresh).

## [0.3.1] - 2026-08-20

### Fixed

- **README on PyPI** — splash image uses raw GitHub URL (`main`; relative paths do not render on PyPI).
- **README badges** — Version badge pastel color; two-row layout with DOI badge.

## [0.3.0] - 2026-08-20

### Added

- **Layered identity** — `agent_ref` (tenant/slug), ULID internal `aura_id`, optional user-supplied `aura_id`, `ids.tenant`, `policy_version` on profile and spine trailer.
- **Audit report** (`aura/core/audit_report.py`) — verdict, scorecard, findings, recommendations on session export.
- **Hash chain** — `prev_hash` / `content_hash` on every spine event; verification on report build.
- **Approver principal** — `approve(request_id, principal=...)` recorded on spine.
- **OTel export** — `aura export-otel`, `.otel.jsonl` on session close.
- **Compare runs** — `aura compare <session_a> <session_b>`.
- **Lint tooling** — `black` + `flake8` in `[dev]`; [docs/TESTING.md](docs/TESTING.md), PR template.
- **Zenodo concept DOI** — [10.5281/zenodo.22031863](https://doi.org/10.5281/zenodo.22031863) in [CITATION.cff](CITATION.cff) and package metadata.

### Changed

- **Registry** — ULID default ids; `resolve()` by ref, name, or id; legacy `AURA-000n` profiles still load.
- **README** — minimal narrative layout; architecture clarifies Body ↔ Aura egress gate (not “Aura = egress”).
- **Version** — `0.3.0` across package and docs.

## [0.2.0] - 2026-08-20

### Added

- **Membrane** (`aura/membrane/`) — ingress context at session open; egress `guarded_tool_call` (`tool.intent` → `tool.call` → `tool.result`).
  - *Rationale:* Official membrane terminology with a concrete Skillware egress path.
- **Sequencer** (`aura/sequencer/runner.py`, `engine.py`) — linear steps (`skill`, `op`, `prompt`, `gate`, `subflow`), retries, gates (`human_confirm`, `constitution`, `budget`), per-step `step_id` on spine.
  - *Rationale:* Prescriptive pipelines distinct from emergent agent loops; conformance on declared order.
- **Skillware host** (`aura/hosts/skillware.py`) — wrap skill `execute()` through egress; `MockSkill` for tests/examples.
  - *Rationale:* Reference host for enterprise compliance flows; optional `pip install "aura-harness[skillware]"` (≥ 0.5.1).
- **Observers** (`aura/observers/`) — registry + parallel dispatch on every spine event.
- **Agent profile fields** — `skills`, `sequencer`, `observers` persisted in registry JSON.
- **SDK** — `SessionRun.run_sequencer(host=...)`, `session(sequencer=...)`, `emit(..., step_id=...)`, `session.require_approval()`.
- **Conformance** — sequencer declared vs completed step order in summary.
- **Example 04** — `examples/04-sequencer-pipeline/` (research → draft → approve → notify).
- **Tests** — `tests/test_v02.py` (7 tests).
- **Docs** — [using-aura.md](docs/using-aura.md), [skillware-integration.md](docs/skillware-integration.md); updated architecture, concepts, glossary, sequencer, ROADMAP, comparison.

### Changed

- **Version** — `0.2.0` in `pyproject.toml` and `aura.__version__`.
- **Session open** — emits `membrane.ingress` before `session.open`.
- **README** — v0.2 component table, membrane diagram with observers.

## [0.1.0] - 2026-08-18

### Added

- **Agent registry** (`aura/agents/`) — local store with monotonic `AURA-000n` IDs, optional user `name`, ID trailer (`ids.external`), alias uniqueness, soft archive; counter never decreases.
  - *Rationale:* Lite audit anchor without an identity service; user-supplied IDs nest under `ids`.
- **Config merge** (`aura/config.py`) — global `~/.aura/` + project `.aura/` paths; merge order defaults → global → project → agent → session.
  - *Rationale:* Enterprise-friendly layering without forcing a stack.
- **Session lifecycle** (`aura/core/session.py`) — modes `script`, `task`, `continuous`; open/run/close; snapshot hash of declared rules at session open.
  - *Rationale:* One API covers one-shot scripts, goal-bound tasks, and long-running loops.
- **Audit spine** (`aura/core/spine.py`) — append-only JSONL per session, causal fields (`event_id`, `parent_id`, `trace_id`), `aura_id` on every event.
  - *Rationale:* Lightweight, grep-friendly, ingestible by third-party tools later (OTel mapping documented in roadmap).
- **Constraint engine** (`aura/core/constraints.py`) — built-in rules: `max_tokens_per_step`, `confirm_before`, `allow_tools`, `deny_tools`; plugin hook for custom rules.
  - *Rationale:* Modular guardrails without hardcoding twelve field services.
- **Conformance summary** (`aura/core/conformance.py`) — compares declared rules vs observed events on session close; emits summary JSON.
  - *Rationale:* Job A (conformance) as flexible comparator, not fixed checklist.
- **Public SDK** (`aura/api.py`) — `configure()`, `agent()`, `Agent.session()` context manager, `emit()`, `approve()`, auto-export on close.
  - *Rationale:* Library-first; CLI mirrors SDK.
- **Python runtime helper** (`aura/runtime/python.py`) — `run_script()` wrapper and `@aura_wrapped` decorator pattern.
  - *Rationale:* First attach target; headless `emit()` works without runtime adapter.
- **JSONL exporter** (`aura/exporters/jsonl.py`) — session `.jsonl` + `.summary.json`.
- **CLI** — `aura version`, `agent create|list|show`, `run`, `logs`, `export`.
- **Examples** — `examples/01-minimal-loop`, `02-guarded-tools`, `03-task-mode` with READMEs.
- **Tests** — registry, spine, constraints, session, conformance, API integration.
- **Repo hygiene** — `LICENSE` (MIT), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, this changelog.
- **Docs** — `docs/concepts.md`, `docs/getting-started.md`, `docs/ROADMAP.md`; refreshed README overview.

### Changed

- **Identity model** — removed requirement for Live ID / SoulSig in runtime path; optional IDs live in agent `ids` trailer only.
  - *Affected:* `docs/trust-paths.md` reframed as optional adapter enrichment (see docs note).
- **Architecture narrative** — docs emphasize attach → record → enforce → export; stack diagram kept as optional ARPA ecosystem context.
- **`pyproject.toml`** — MIT license, description updated, `pyyaml` dependency for agent YAML profiles.
- **`.gitignore`** — ignore `.aura/` local state (except committed examples config).

### Deferred (see docs/ROADMAP.md)

- Sequencer DSL (possible separate product).
- Twelve field services as named observer presets, not core modules.
- Live ID, Legacy, Rooms bridges.
- OTel exporter (JSONL + mapping notes only).
- Auto-discovery for LangGraph, MCP, etc.
- Skillware wired adapter (documented; stub in roadmap).

### Notes

- v0.1 is a **runnable kernel**, not the full manifesto stack.
- Type plugin registry (`aura/core/registry.py`) retained for future adapters; not required to run basic sessions.

[Unreleased]: https://github.com/ARPAHLS/aura/compare/v0.3.6...HEAD
[0.3.6]: https://github.com/ARPAHLS/aura/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/ARPAHLS/aura/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/ARPAHLS/aura/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/ARPAHLS/aura/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/ARPAHLS/aura/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/ARPAHLS/aura/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/ARPAHLS/aura/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/ARPAHLS/aura/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/ARPAHLS/aura/releases/tag/v0.1.0
