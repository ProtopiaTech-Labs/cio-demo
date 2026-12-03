#!/usr/bin/env python3
"""Outcome of an incident as a span on the incident's trace (workflow incident-outcome.yml).

The relay starts one trace per incident and keeps its id in the issue's state
(<!-- holmes-state {...} -->, `trace_id`, `root_span_id`). What happened after the agent
handed over lives only in GitHub: was the issue closed as fixed, was the agent's fix PR
merged as it was or changed by people, how long until rollback, fix and close, and a
person's verdict on the diagnosis (label rca:trafna / rca:chybiona). This script reads
that and sends one span "incident outcome" (service cio-demo-github) to the public OTLP
endpoint, in a trace of its own linked to the incident's root span, with the incident's
trace id in incident.trace_id. The status dashboard (Inwestygacje) groups spans by that
id, so the outcome joins the incident's row.

Read-only on GitHub (gh api with the workflow's token). Env: REPO, ISSUE, OTLP_URL,
TRIGGER (what started the run), DRY_RUN=1 prints the span instead of sending it.
"""
import datetime
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.request

AGENT = "protopia-sre-agent[bot]"
REPO, ISSUE = os.environ["REPO"], os.environ["ISSUE"]


def gh(path):
    return json.loads(subprocess.check_output(["gh", "api", path], text=True))


def ts(value):
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def seconds(later, earlier):
    return int(later - earlier) if later is not None and earlier is not None else None


def pr_number(value):
    m = re.search(r"(\d+)/?$", str(value or ""))
    return int(m.group(1)) if m else None


def pr_info(number):
    """Merged or not, and whether people changed it: commits by anyone but the agent,
    reviews asking for changes (Copilot's review does not count)."""
    # The state holds a number or, written by the model, the pull request's URL.
    number = pr_number(number)
    if not number:
        return None
    pr = gh(f"repos/{REPO}/pulls/{number}")
    commits = gh(f"repos/{REPO}/pulls/{number}/commits?per_page=100")
    reviews = gh(f"repos/{REPO}/pulls/{number}/reviews?per_page=100")
    human = [c for c in commits if ((c.get("author") or {}).get("login") or c["commit"]["author"]["name"]) != AGENT]
    changes = [r for r in reviews if r["state"] == "CHANGES_REQUESTED"
               and not (r.get("user") or {}).get("login", "").startswith("copilot")]
    return {"merged": pr.get("merged_at") is not None, "merged_at": ts(pr.get("merged_at")),
            "human_commits": len(human), "changes_requested": len(changes)}


def main():
    issue = gh(f"repos/{REPO}/issues/{ISSUE}")
    m = re.search(r"<!-- holmes-state (\{.*?\}) -->", issue.get("body") or "", re.S)
    if issue["user"]["login"] != AGENT or not m:
        print(f"#{ISSUE} is not an incident issue of the agent: no outcome")
        return
    state = json.loads(m.group(1))
    trace_id = state.get("trace_id") or ""
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
        print(f"#{ISSUE} has no trace id in its state: no outcome")
        return
    labels = {label["name"] for label in issue["labels"]}
    alert = state.get("alert") or {}
    first, alert_at = ts(state.get("first_error_at")), ts(alert.get("started_at"))
    opened, closed = ts(issue["created_at"]), ts(issue.get("closed_at"))
    rollback = state.get("rollback") or {}
    mitigated = ts(rollback.get("done_at")) if rollback.get("status") == "done" else None
    fix, obs = pr_info(state.get("fix_pr")), pr_info(state.get("obs_pr"))
    verdict = "trafna" if "rca:trafna" in labels else "chybiona" if "rca:chybiona" in labels else None

    if issue["state"] != "closed":
        outcome = "open"
    elif issue.get("state_reason") == "not_planned":
        # CIO Demo Reset closes what is still open as not planned, label rehearsal.
        outcome = "reset" if "rehearsal" in labels else "dismissed"
    elif state.get("phase") == "escalated" or "needs-human" in labels:
        outcome = "escalated"
    elif fix and fix["merged"]:
        outcome = "fixed"
    elif mitigated:
        outcome = "mitigated"
    else:
        outcome = "closed"
    # Diagnosis: a person's label wins; without one, a fix PR merged as the agent wrote it
    # counts as accepted, one people had to change as corrected.
    if verdict:
        diagnosis = {"trafna": "correct", "chybiona": "wrong"}[verdict]
    elif fix and fix["merged"]:
        diagnosis = "accepted" if fix["human_commits"] == 0 and fix["changes_requested"] == 0 else "corrected"
    else:
        diagnosis = "unconfirmed"
    checklist = state.get("checklist") or {}

    attrs = {
        "incident.trace_id": trace_id, "issue.number": int(ISSUE), "alert.name": alert.get("name"), "alert.rule_uid": alert.get("rule_uid"),
        "incident.phase": state.get("phase"), "incident.outcome": outcome, "incident.diagnosis": diagnosis,
        "incident.success": outcome == "fixed" and diagnosis in ("correct", "accepted"),
        "incident.verdict": verdict, "incident.rehearsal": "rehearsal" in labels,
        "incident.time_to_alert_s": seconds(alert_at, first), "incident.time_to_issue_s": seconds(opened, alert_at),
        "incident.time_to_mitigate_s": seconds(mitigated, first),
        "incident.time_to_fix_s": seconds(fix and fix["merged_at"], first),
        "incident.time_to_close_s": seconds(closed, first),
        "rollback.status": rollback.get("status"),
        "fix_pr.number": pr_number(state.get("fix_pr")), "fix_pr.merged": fix and fix["merged"],
        "fix_pr.human_commits": fix and fix["human_commits"], "fix_pr.changes_requested": fix and fix["changes_requested"],
        "obs_pr.number": pr_number(state.get("obs_pr")), "obs_pr.merged": obs and obs["merged"],
        "checklist.pass": sum(v == "pass" for v in checklist.values()) if checklist else None,
        "checklist.fail": sum(v == "fail" for v in checklist.values()) if checklist else None,
        "outcome.trigger": os.environ.get("TRIGGER"),
    }

    def attr(key, value):
        if isinstance(value, bool):
            return {"key": key, "value": {"boolValue": value}}
        if isinstance(value, int):
            return {"key": key, "value": {"intValue": str(value)}}
        return {"key": key, "value": {"stringValue": str(value)}}

    # Its own trace, linked to the incident's root span: Tempo's search returns one span set
    # per trace, and a span added to an old trace hours later sits in another block, so a
    # search would show either the incident's spans or this one. The dashboard joins the
    # two by incident.trace_id.
    now = time.time_ns()
    span = {"traceId": secrets.token_hex(16), "spanId": secrets.token_hex(8), "name": "incident outcome", "kind": 1,
            "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 1_000_000),
            "attributes": [attr(k, v) for k, v in attrs.items() if v is not None]}
    if re.fullmatch(r"[0-9a-f]{16}", state.get("root_span_id") or ""):
        span["links"] = [{"traceId": trace_id, "spanId": state["root_span_id"]}]
    body = {"resourceSpans": [{"resource": {"attributes": [attr("service.name", "cio-demo-github")]},
                               "scopeSpans": [{"scope": {"name": "incident-outcome"}, "spans": [span]}]}]}
    print(json.dumps({k: v for k, v in attrs.items() if v is not None}, ensure_ascii=False))
    if os.environ.get("DRY_RUN") == "1":
        return
    req = urllib.request.Request(os.environ["OTLP_URL"].rstrip("/") + "/v1/traces", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        print(f"outcome of trace {trace_id} sent: HTTP {resp.status}")


if __name__ == "__main__":
    sys.exit(main())
