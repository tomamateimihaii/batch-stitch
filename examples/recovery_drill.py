"""Run a two-pass recovery and verify every answer in order. All data is synthetic."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def write(handle, row):
    handle.write(json.dumps(row, separators=(",", ":")) + "\n")


def answer(i):
    return {
        "custom_id": f"task-{i}",
        "response": {
            "status_code": 200,
            "body": {
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": str(i)}}
                ]
            },
        },
        "error": None,
    }


def run(total, root):
    with (
        (root / "input.jsonl").open("w", encoding="utf-8") as requests,
        (root / "out.jsonl").open("w", encoding="utf-8") as results,
        (root / "expired.jsonl").open("w", encoding="utf-8") as errors,
    ):
        for i in range(total):
            write(
                requests,
                {
                    "custom_id": f"task-{i}",
                    "method": "POST",
                    "url": "/v1/chat/completions",
                    "body": {
                        "model": "demo",
                        "messages": [{"role": "user", "content": f"Return the number {i}."}],
                    },
                },
            )
        for i in reversed(range(total)):
            if i % 10 == 0:
                write(
                    errors,
                    {
                        "custom_id": f"task-{i}",
                        "response": None,
                        "error": {"code": "batch_expired"},
                    },
                )
            else:
                write(results, answer(i))

    base = [
        sys.executable,
        "-m",
        "batch_stitch",
        "input.jsonl",
        "--results",
        "out.jsonl",
        "expired.jsonl",
    ]
    subprocess.run([*base, "--out", "first"], cwd=root, check=True)
    # Simulate the second submission directly from the generated retry file.
    with (
        (root / "first/retry.jsonl").open(encoding="utf-8") as retry,
        (root / "second.jsonl").open("w", encoding="utf-8") as results,
    ):
        for expected in range(0, total, 10):
            row = json.loads(next(retry))
            if row["custom_id"] != f"task-{expected}":
                raise RuntimeError("Unexpected retry order")
            write(results, answer(expected))
        if next(retry, None) is not None:
            raise RuntimeError("Extra retry")
    subprocess.run(
        [
            *base,
            "--attempt",
            "first/retry.jsonl",
            "second.jsonl",
            "--out",
            "final",
            "--require-complete",
        ],
        cwd=root,
        check=True,
    )
    with (root / "final/accepted.jsonl").open(encoding="utf-8") as merged:
        for i in range(total):
            if json.loads(next(merged)) != answer(i):
                raise RuntimeError(f"Unexpected result at position {i}")
        if next(merged, None) is not None:
            raise RuntimeError("Extra result")
    print(f"Verified all {total:,} results in original order.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        run(args.rows, Path(tmp))
