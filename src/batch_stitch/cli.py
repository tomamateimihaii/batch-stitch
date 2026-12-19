"""Reconcile local OpenAI Batch files across attempts. Never submits requests."""

import argparse
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from .demo import demo
from .ledger import InputError, ingest, initialize
from .plan import FILES, export


def recover(args):
    out = args.out
    if out.exists() or out.is_symlink():
        raise InputError("choose a new output directory")
    if args.max_attempts < 1:
        raise InputError("--max-attempts must be positive")
    if args.demo:
        if args.input or args.results or args.attempt:
            raise InputError("--demo cannot be combined with your files")
    elif not args.input or not args.results:
        raise InputError("provide INPUT --results OUTPUT [ERRORS ...] or --demo")
    if any(len(group) < 2 for group in args.attempt):
        raise InputError("each --attempt needs a submitted input and at least one result file")

    with tempfile.TemporaryDirectory(prefix=".batch-stitch-", dir=out.parent) as temp:
        work = Path(temp)
        if args.demo:
            batches = demo(work)
        else:
            batches = [(args.input, args.results)]
            batches.extend((group[0], group[1:]) for group in args.attempt)
        with closing(sqlite3.connect(work / "index.sqlite")) as db:
            initialize(db)
            attempts = [
                ingest(db, i, inputs, results) for i, (inputs, results) in enumerate(batches, 1)
            ]
            summary = export(
                db, work, attempts, limit=args.max_attempts, include_missing=args.include_missing
            )
        # Reserve the destination only after all inputs and outputs validated.
        # Move the summary last so consumers can detect an interrupted export.
        out.mkdir(mode=0o700)
        for name in FILES:
            (work / name).rename(out / name)
        return summary


def main(argv=None):
    parser = argparse.ArgumentParser(prog="batch-stitch", description=__doc__, allow_abbrev=False)
    parser.add_argument("input", nargs="?", type=Path, help="first submitted JSONL request file")
    parser.add_argument(
        "--results",
        nargs="+",
        type=Path,
        metavar="FILE",
        help="first batch's output and error files",
    )
    parser.add_argument(
        "--attempt",
        action="append",
        nargs="+",
        type=Path,
        default=[],
        metavar="FILE",
        help="later submitted input followed by its result files, repeat in order",
    )
    parser.add_argument("--out", type=Path, required=True, help="new directory for the four files")
    parser.add_argument(
        "--max-attempts", type=int, default=3, help="per-ID submission cap (default 3)"
    )
    parser.add_argument(
        "--include-missing",
        action="store_true",
        help="allow retrying missing IDs only after checking all downloads",
    )
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="exit 1 after export if any request is unresolved",
    )
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    parser.add_argument("--demo", action="store_true", help="run a built-in two-attempt example")
    args = parser.parse_args(argv)
    try:
        summary = recover(args)
    except InputError as error:
        print(f"batch-stitch: {error}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as error:
        print(f"batch-stitch: {error}", file=sys.stderr)
        return 2
    counts = summary["counts"]
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        n = len(summary["attempts"])
        print(f"Requests {summary['requests']} | Submissions {n}")
        print(" | ".join(f"{n} {state}" for state, n in counts.items()))
        print(f"Recovered on retry {summary['recovered_on_retry']}")
        print("See audit.jsonl for decisions. No requests sent.")
    return int(args.require_complete and counts["accepted"] != summary["requests"])
