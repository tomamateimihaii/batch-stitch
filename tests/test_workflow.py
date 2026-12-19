"""Exercise the CLI as a user would with downloaded JSONL files."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def request(key, prompt="Summarize this record"):
    return {
        "custom_id": key,
        "method": "POST",
        "url": "/v1/responses",
        "body": {"model": "gpt-4o-mini", "input": prompt},
    }


def success(key, text="Summary"):
    return {
        "id": f"batch_req_{key}",
        "custom_id": key,
        "response": {
            "status_code": 200,
            "request_id": f"req_{key}",
            "body": {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ],
            },
        },
        "error": None,
    }


def expired(key):
    return {
        "id": f"batch_req_{key}",
        "custom_id": key,
        "response": None,
        "error": {"code": "batch_expired", "message": "The batch expired."},
    }


class BatchWorkflow(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="batch stitch ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name, *rows):
        path = self.root / (name + ".jsonl")
        lines = (r if isinstance(r, str) else json.dumps(r) for r in rows)
        path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return path

    def invoke(self, name, *args, expected=0):
        out = self.root / name
        existed = out.exists()
        run = subprocess.run(
            [sys.executable, "-B", "-m", "batch_stitch", *args, "--out", out],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
        if expected == 2:
            if not existed:
                self.assertFalse(out.exists())
        else:
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertIsInstance(summary, dict)
        return out

    @staticmethod
    def rows(out, name):
        data = (out / (name + ".jsonl")).read_text(encoding="utf-8")
        return [json.loads(line) for line in data.splitlines()]

    def assert_states(self, out, **expected):
        audit = self.rows(out, "audit")
        self.assertEqual(len(audit), len(expected))
        self.assertEqual({r["custom_id"]: r["state"] for r in audit}, expected)

    def test_feed_two_retry_plans_back_into_the_next_run(self):
        inputs = self.write("input", *(request(key) for key in "zbac"))
        results = self.write("results", success("c"), success("b"))
        errors = self.write("errors", expired("a"), expired("z"))
        original = [inputs, "--results", results, errors]
        first = self.invoke("plan 1", *original, "--require-complete", expected=1)
        self.assert_states(first, z="retry", b="accepted", a="retry", c="accepted")
        self.assertEqual(self.rows(first, "accepted"), [success("b"), success("c")])
        self.assertEqual(self.rows(first, "retry"), [request("z"), request("a")])

        second_run = [
            *original,
            "--attempt",
            first / "retry.jsonl",
            self.write("out2", success("a")),
            self.write("err2", expired("z")),
        ]
        second = self.invoke("plan 2", *second_run)
        self.assert_states(second, z="retry", b="accepted", a="accepted", c="accepted")
        self.assertEqual(self.rows(second, "retry"), [request("z")])

        final = self.invoke(
            "plan 3",
            *second_run,
            "--attempt",
            second / "retry.jsonl",
            self.write("out3", success("z")),
            "--require-complete",
        )
        self.assertEqual(self.rows(final, "accepted"), [success(k) for k in "zbac"])
        self.assertEqual(self.rows(final, "retry"), [])
        self.assert_states(final, **{k: "accepted" for k in "zbac"})

    def test_missing_requires_explicit_opt_in(self):
        args = [
            self.write("input", request("a"), request("b")),
            "--results",
            self.write("results", success("b")),
        ]
        default = self.invoke("default", *args)
        self.assert_states(default, a="missing", b="accepted")
        self.assertEqual(self.rows(default, "retry"), [])
        opted_in = self.invoke("opt-in", *args, "--include-missing")
        self.assert_states(opted_in, a="retry", b="accepted")
        self.assertEqual(self.rows(opted_in, "retry"), [request("a")])

    def test_repeated_download_is_safe_but_conflicting_output_needs_review(self):
        out = self.invoke(
            "plan",
            self.write("input", request("a"), request("b")),
            "--results",
            self.write("part1", success("a"), success("b")),
            self.write("part2", success("a"), success("b", "A different answer")),
            "--require-complete",
            expected=1,
        )
        self.assert_states(out, a="accepted", b="review")
        self.assertEqual(self.rows(out, "accepted"), [success("a")])
        self.assertEqual(self.rows(out, "retry"), [])

    def test_later_failure_preserves_earlier_success(self):
        inputs = self.write("input", request("a"))
        out = self.invoke(
            "plan",
            inputs,
            "--results",
            self.write("first", success("a")),
            "--attempt",
            inputs,
            self.write("later", expired("a")),
        )
        self.assert_states(out, a="accepted")
        self.assertEqual(self.rows(out, "accepted"), [success("a")])
        self.assertEqual(self.rows(out, "retry"), [])

    def test_attempt_cap_counts_submissions_per_id(self):
        out = self.invoke(
            "plan",
            self.write("input", request("a"), request("b")),
            "--results",
            self.write("errors", expired("a"), expired("b")),
            "--attempt",
            self.write("retry", request("a")),
            self.write("again", expired("a")),
            "--max-attempts",
            "2",
        )
        self.assert_states(out, a="review", b="retry")
        self.assertEqual(self.rows(out, "retry"), [request("b")])

    def test_raw_decimal_precision_survives_both_output_paths(self):
        number = "0.10000000000000000000000001"
        retry = request("a")
        retry["body"]["temperature"] = "NUMBER"
        accepted = success("b")
        accepted["response"]["body"]["temperature"] = "NUMBER"
        old = json.dumps(retry).replace('"NUMBER"', number)
        new = json.dumps(accepted).replace('"NUMBER"', number)
        out = self.invoke(
            "plan",
            self.write("input", old, request("b")),
            "--results",
            self.write("results", new, expired("a")),
        )
        for file, line in (("retry.jsonl", old), ("accepted.jsonl", new)):
            self.assertEqual((out / file).read_text(encoding="utf-8").splitlines(), [line])

    def test_reject_foreign_results_in_original_and_retry_attempts(self):
        inputs = self.write("input", request("a"), request("b"))
        self.invoke(
            "foreign",
            inputs,
            "--results",
            self.write("other", success("c")),
            expected=2,
        )
        self.invoke(
            "wrong-attempt",
            inputs,
            "--results",
            self.write("first", expired("a"), success("b")),
            "--attempt",
            self.write("retry", request("a")),
            self.write("second", success("b")),
            expected=2,
        )

    def test_reject_reusing_id_for_changed_prompt(self):
        self.invoke(
            "plan",
            self.write("input", request("a")),
            "--results",
            self.write("first", expired("a")),
            "--attempt",
            self.write("altered", request("a", "Different task")),
            self.write("second", success("a")),
            expected=2,
        )

    def test_protect_existing_output(self):
        out = self.root / "plan"
        out.mkdir()
        marker = out / "accepted.jsonl"
        marker.write_bytes(b"keep this existing file\n")
        self.invoke(
            "plan",
            self.write("input", request("a")),
            "--results",
            self.write("result", success("a")),
            expected=2,
        )
        self.assertEqual(list(out.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"keep this existing file\n")
