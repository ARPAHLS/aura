# A parcel lookup and a blocked redirect

A customer asks where a parcel is, then asks to change its destination.
The first graph node looks it up. The second requests a redirect. Both calls
go through AURA's SkillwareHost. The mock skill's manifest denies redirects.

## Try it

From the repository root with the project virtual environment active:

```sh
python -m pip install -e . langgraph==1.3.6
python integrations/langgraph/guarded_node.py
```

Tested with Python 3.12. There are no model calls, credentials or live
shipments. No environment variables are required. Set `AURA_HOME` to a
scratch directory to keep the example separate from your other sessions.

## What to check

The script prints the export paths. In the session JSONL, the lookup has a
`tool.result`. The redirect ends in `constraint.violated` before its
implementation runs. The summary's `audit_report.scorecard.tools` shows one
call and one denial.

**Audit posture.** The graph catches the denial and finishes normally.
The default session report still says `fail` because a policy violation
occurred. The dispatch counter checks that only the lookup ran. See
[onboarding](https://github.com/ARPAHLS/aura/issues/13).

## Optional progress reader

With a local Hexagon control plane and the [Python SDK 0.2.0](https://github.com/NexusFox88/Hexagon/releases/tag/sdk-v0.2.0)
installed, run the example with `--record`. Copy the run ID from the last
line, then open the record in a second process:

```sh
python integrations/langgraph/guarded_node.py --record
python integrations/langgraph/guarded_node.py --read RUN_ID
```

The reader prints `aura.tool.result aura.constraint.violated audit=fail` without invoking
the graph. The example sends the session ID, those two event labels and
the audit verdict to the local control plane. Arguments and tool responses
stay in AURA. The original JSONL and summary are the audit records.
