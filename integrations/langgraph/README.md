# A parcel lookup and a blocked redirect

A customer asks where a parcel is, then asks to change its destination.
The first graph node looks it up. The second requests a redirect. Both calls
go through AURA's SkillwareHost. The mock skill's manifest denies redirects.

## Try it

From the repository root with the project virtual environment active:

```sh
python -m pip install -e . langgraph
python integrations/langgraph/guarded_node.py
```

Tested with Python 3.12. There are no model calls, credentials or live
shipments. No environment variables are required.

## Verify the receipt

Copy the session ID and JSONL path from the same run into the two commands
below. Use the session JSONL, not the OpenTelemetry export.

```sh
aura report show "SESSION_ID"
aura verify chain "SESSION_JSONL_PATH"
```

The report should show a failed audit. The chain check should pass. The
record is intact even though the customer asked for a forbidden change.

## What to check

The script prints the session ID and JSONL path. In the session JSONL, the lookup has a
`tool.result`. The redirect ends in `constraint.violated` before its
implementation runs. The summary's `audit_report.scorecard.tools` shows one
call and one denial.

**Audit posture.** The graph catches the denial and finishes normally.
The default session report still says `fail` because a policy violation
occurred. The dispatch counter checks that only the lookup ran. See
[onboarding](../../docs/onboarding.md).
