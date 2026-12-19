"""Index submitted requests and the corresponding result lines in a scratch database."""

import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from sqlite3 import Connection, Row

from .classify import classify

ENDPOINTS = {"/v1/responses", "/v1/chat/completions"}


class InputError(Exception):
    """The evidence cannot be assigned to requests unambiguously."""


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _invalid_constant(_):
    raise ValueError("invalid number")


def rows(path: Path, label: str):
    """Keep the original bytes for output. Never interpolate payloads into errors."""
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            where = f"{label} line {line}"
            raw = raw.removesuffix(b"\n").removesuffix(b"\r")
            try:
                item = json.loads(
                    raw.decode("utf-8"),
                    object_pairs_hook=_unique,
                    parse_constant=_invalid_constant,
                    parse_float=Decimal,
                )
            except (ValueError, RecursionError, InvalidOperation):
                raise InputError(f"{where} needs valid UTF-8 JSON with unique keys") from None
            if not isinstance(item, dict):
                raise InputError(f"{where} must be a JSON object")
            key = item.get("custom_id")
            if not isinstance(key, str) or not key.strip():
                raise InputError(f"{where} needs a nonempty string custom_id")
            try:
                key.encode("utf-8")
            except UnicodeEncodeError:
                raise InputError(f"{where} has an invalid custom_id") from None
            yield line, where, key, item, raw


def initialize(db: Connection):
    # All payloads stay in the temporary directory until output is complete.
    db.row_factory = Row
    db.executescript("""
        CREATE TABLE requests (
            ordinal INTEGER PRIMARY KEY,
            cid TEXT UNIQUE NOT NULL,
            raw BLOB NOT NULL,
            choices INTEGER NOT NULL
        );
        CREATE TABLE evidence (
            cid TEXT NOT NULL, attempt INTEGER NOT NULL, input_line INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'missing', reason TEXT NOT NULL DEFAULT 'no_result',
            file_no INTEGER, result_line INTEGER, raw BLOB,
            duplicates INTEGER NOT NULL DEFAULT 0,
            conflict_file INTEGER, conflict_line INTEGER,
            PRIMARY KEY(cid, attempt)
        );
    """)


def _requests(db, attempt, path):
    endpoint = model = None
    size = 0
    for line, where, key, item, raw in rows(path, f"attempt {attempt} input"):
        if attempt == 1:
            body, url = item.get("body"), item.get("url")
            if item.get("method") != "POST" or not isinstance(url, str) or url not in ENDPOINTS:
                raise InputError(f"{where} needs POST to /v1/responses or /v1/chat/completions")
            if (
                not isinstance(body, dict)
                or not isinstance(body.get("model"), str)
                or not body["model"]
            ):
                raise InputError(f"{where} needs a body with a model")
            if endpoint is None:
                endpoint, model = url, body["model"]
            elif (url, body["model"]) != (endpoint, model):
                raise InputError(f"{where} changes the model or endpoint")
            existing = db.execute("SELECT ordinal FROM requests WHERE cid=?", (key,)).fetchone()
            if existing:
                raise InputError(f"{where} repeats custom_id from line {existing[0]}")
            choices = body.get("n", 1) if url == "/v1/chat/completions" else 1
            if type(choices) is not int or not 1 <= choices < 2**63:
                raise InputError(f"{where} needs a positive integer choice count")
            db.execute("INSERT INTO requests VALUES (?, ?, ?, ?)", (line, key, raw, choices))
        else:
            match = db.execute("SELECT raw=? FROM requests WHERE cid=?", (raw, key)).fetchone()
            if match is None:
                raise InputError(f"{where} contains an unknown custom_id")
            if not match[0]:
                raise InputError(f"{where} differs from the original request for this custom_id")
            if db.execute(
                "SELECT 1 FROM evidence WHERE cid=? AND attempt=?", (key, attempt)
            ).fetchone():
                raise InputError(f"{where} repeats a custom_id within the attempt")
            if endpoint is None:
                endpoint = item["url"]
        db.execute(
            "INSERT INTO evidence(cid,attempt,input_line) VALUES (?,?,?)", (key, attempt, line)
        )
        size += 1
    if not size:
        raise InputError(f"attempt {attempt} input is empty")
    return endpoint, size


def ingest(db: Connection, attempt: int, inputs: Path, results: list[Path]):
    """All output and error files in one attempt share the same submitted IDs."""
    endpoint, size = _requests(db, attempt, inputs)
    count = 0
    for file_no, path in enumerate(results, 1):
        for line, where, key, item, raw in rows(path, f"attempt {attempt} result {file_no}"):
            count += 1
            prev = db.execute(
                "SELECT raw IS NULL, raw=? FROM evidence WHERE cid=? AND attempt=?",
                (raw, key, attempt),
            ).fetchone()
            if prev is None:
                raise InputError(f"{where} has no matching input in this attempt")
            if prev[0]:
                state, reason = classify(item, endpoint)
                if state == "accepted" and endpoint == "/v1/chat/completions":
                    expected = db.execute(
                        "SELECT choices FROM requests WHERE cid=?", (key,)
                    ).fetchone()[0]
                    choices = item["response"]["body"]["choices"]
                    indices = [c.get("index", 0) for c in choices]
                    if (
                        len(choices) != expected
                        or any(type(i) is not int for i in indices)
                        or sorted(indices) != list(range(expected))
                    ):
                        state, reason = "review", "choice_mismatch"
                db.execute(
                    """UPDATE evidence SET state=?, reason=?, file_no=?, result_line=?, raw=?
                       WHERE cid=? AND attempt=?""",
                    (state, reason, file_no, line, raw, key, attempt),
                )
            elif prev[1]:
                db.execute(
                    "UPDATE evidence SET duplicates=duplicates+1 WHERE cid=? AND attempt=?",
                    (key, attempt),
                )
            else:
                db.execute(
                    """UPDATE evidence SET state='review', reason='conflicting_rows',
                       conflict_file=coalesce(conflict_file, ?),
                       conflict_line=coalesce(conflict_line, ?) WHERE cid=? AND attempt=?""",
                    (file_no, line, key, attempt),
                )
    return {"attempt": attempt, "submitted": size, "result_files": len(results), "rows": count}
