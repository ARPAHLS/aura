# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x | Yes |

## Reporting a vulnerability

**Do not open a public GitHub issue for security vulnerabilities.**

Email **systems@arpacorp.net** with:

- Description of the issue
- Steps to reproduce
- Impact assessment (if known)
- Affected version

We aim to acknowledge within 72 hours and provide a timeline for a fix when applicable.

## Scope

In scope:

- AURA core (session, spine, registry, constraints, CLI)
- Example code shipped in this repository

Out of scope:

- Third-party models, tools, or adapters you attach to AURA
- User agent code running under the harness

## Dependency auditing

The pull request and main-branch CI workflow runs `pip-audit` against the installed Python dependencies. It is configured as a warn-only check with `continue-on-error: true` for one release cycle while the project establishes a clean baseline. A dependency finding therefore does not block CI yet; maintainers may make the check required once the baseline is clean.

A green audit does not guarantee that every dependency is free of vulnerabilities. Keep dependencies updated and report vulnerabilities in AURA itself using the private reporting process above.

## Audit logs

Session exports may contain sensitive data from your agent runs. Store `.aura/sessions/` and export files with appropriate access controls. AURA does not encrypt logs by default in v0.1.

**Credentials:** do not put live API keys, tokens, or card numbers on agent profiles. Use `capabilities[].secret.ref` (for example `env:AURA_CAP_…`) and a SecretBroker; egress injects the value after policy and redacts it from the spine. See [docs/capabilities.md](docs/capabilities.md).

## Signed Audit Pack Key Management

Exported session bundles (`{session_id}.pack.json`) can be signed with `hmac-sha256` or `ed25519` (see [docs/outputs.md](docs/outputs.md)):

- **Key generation & custody:** Generate high-entropy `hmac-sha256` secrets (`python -c "import secrets; print(secrets.token_hex(32))"`) or `ed25519` keypairs (`cryptography` extra). Keep `AURA_SIGNING_KEY` and private PEMs out of source control, `.aura/sessions/`, and spine logs.
- **Rotation & `key_id` lifecycle:** Each `.pack.json` embeds `key_id`. Retain historical verification secrets or public keys mapped by `key_id` so archived bundles remain verifiable after rotating `AURA_SIGNING_KEY`.
- **Offline verification:** Run `aura verify pack <path> --key <key>` (or `--keyring <keyring.json>`) in air-gapped environments to detect missing artifacts, hash-chain breaks, or signature mismatches.
