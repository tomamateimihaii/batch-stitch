"""Choose one disposition per original request and export the recovery files."""

import json
from contextlib import ExitStack
from pathlib import Path
from sqlite3 import Connection

FILES = ("accepted.jsonl", "retry.jsonl", "audit.jsonl", "summary.json")


def decide(history, limit, include_missing):
    """Return state, reason and the attempt that supplies the decision."""
    for row in history:
        if row["conflict_line"] is not None:
            return "review", "conflicting_rows", row["attempt"]
    for row in history:
        if row["state"] == "accepted":
            return "accepted", "completed", row["attempt"]
    for row in history:
        if row["state"] == "review":
            return "review", row["reason"], row["attempt"]
    last = history[-1]
    if last["state"] == "missing" and not include_missing:
        return "missing", "no_result", last["attempt"]
    if len(history) >= limit:
        return "review", "attempt_limit", last["attempt"]
    reason = "missing_opt_in" if last["state"] == "missing" else last["reason"]
    return "retry", reason, last["attempt"]


def _evidence(db, key):
    # Avoid loading previous response bodies when only their dispositions matter.
    return [
        dict(row)
        for row in db.execute(
            """SELECT attempt,input_line,state,reason,file_no,result_line,duplicates,
                  conflict_file,conflict_line
           FROM evidence WHERE cid=? ORDER BY attempt""",
            (key,),
        )
    ]


def export(db: Connection, directory: Path, attempts, *, limit, include_missing):
    counts = dict(accepted=0, retry=0, review=0, missing=0)
    recovered = duplicates = 0
    with ExitStack() as stack:
        accepted, retry, audit = [
            stack.enter_context((directory / f).open("xb")) for f in FILES[:3]
        ]
        for order, key in db.execute("SELECT ordinal,cid FROM requests ORDER BY ordinal"):
            history = _evidence(db, key)
            state, reason, source = decide(history, limit, include_missing)
            counts[state] += 1
            duplicates += sum(item["duplicates"] for item in history)
            if state == "accepted":
                recovered += int(source > 1)
                raw = db.execute(
                    "SELECT raw FROM evidence WHERE cid=? AND attempt=?", (key, source)
                ).fetchone()[0]
                accepted.write(raw + b"\n")
            elif state == "retry":
                raw = db.execute("SELECT raw FROM requests WHERE ordinal=?", (order,)).fetchone()[0]
                retry.write(raw + b"\n")
            record = {
                "custom_id": key,
                "line": order,
                "state": state,
                "reason": reason,
                "selected_attempt": source,
                "attempts": history,
            }
            audit.write(json.dumps(record, separators=(",", ":")).encode("ascii") + b"\n")
    summary = {
        "schema_version": 1,
        "requests": sum(counts.values()),
        "counts": counts,
        "recovered_on_retry": recovered,
        "duplicates": duplicates,
        "attempts": attempts,
        "max_attempts": limit,
        "include_missing": include_missing,
    }
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
