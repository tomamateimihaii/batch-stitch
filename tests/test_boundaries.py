"""Check validation, data boundaries and opt-in behavior."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from batch_stitch.cli import main


def request(cid="identifier", model="demo"):
    return {
        "custom_id": cid,
        "method": "POST",
        "url": "/v1/chat/completions",
        "body": {"model": model, "messages": [{"role": "user", "content": "private-prompt"}]},
    }


def result(*indices):
    return {
        "custom_id": "identifier",
        "response": {
            "status_code": 200,
            "body": {
                "choices": [
                    {
                        "index": n,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "private-answer"},
                    }
                    for n in indices
                ]
            },
        },
    }


class Boundaries(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = self.root / "plan"
        self.inputs = self.write("in", request())
        self.results = self.write("out", result(0))

    def write(self, name, *rows):
        path = self.root / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def run_case(self, *args, code=0):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            status = main([str(a) for a in (*args, "--out", self.out)])
        self.assertEqual(status, code, stream.getvalue())
        self.assertNotIn("private-", stream.getvalue())
        if code == 2:
            self.assertFalse(self.out.exists())
            self.assertNotIn("identifier", stream.getvalue())
            return
        audit = (self.out / "audit.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("private-", audit)
        return [json.loads(row) for row in audit.splitlines()]

    def test_strict_input_and_cleanup(self):
        for raw in (
            b"",
            b"\n",
            b'{"a":1,"a":2}',
            b"\xff",
            b'{"custom_id":NaN}',
            b'{"custom_id":1}',
            b'{"custom_id":"\\ud800"}',
            b'{"x":"private-prompt"',
        ):
            with self.subTest(raw=raw):
                self.inputs.write_bytes(raw)
                self.run_case(self.inputs, "--results", self.results, code=2)
                self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["in", "out"])

    def test_refuse_duplicate_ids_or_changed_model(self):
        for second in (request(), request("other", "different")):
            source = self.write("in", request(), second)
            self.run_case(source, "--results", self.results, code=2)

    def test_no_success_from_partial_or_duplicated_choices(self):
        for i, sequence in enumerate([(0,), (0, 0), (False, 1), (0, 1)]):
            row = request()
            row["body"]["n"] = 2
            self.out = self.root / str(i)
            (decision,) = self.run_case(
                self.write("in", row), "--results", self.write("out", result(*sequence))
            )
            self.assertEqual(decision["state"], "accepted" if i == 3 else "review")

    def test_quota_block_survives_missing_retry(self):
        quota = {
            "custom_id": "identifier",
            "response": {
                "status_code": 429,
                "body": {"error": {"code": "insufficient_quota", "message": "private-message"}},
            },
        }
        (decision,) = self.run_case(
            self.inputs,
            "--results",
            self.write("out", quota),
            "--attempt",
            self.inputs,
            self.write("empty"),
            "--include-missing",
        )
        self.assertEqual(decision["reason"], "quota_exceeded")
        self.assertEqual((self.out / "retry.jsonl").read_bytes(), b"")

    def test_flag_and_attempt_checks(self):
        self.run_case(self.inputs, "--results", self.results, "--max-attempts", "0", code=2)
        self.run_case(self.inputs, "--results", self.results, "--attempt", self.inputs, code=2)
        self.run_case(self.inputs, "--results", self.results, "--demo", code=2)

    def test_error_after_many_successes_does_not_publish(self):
        self.results.write_bytes(self.results.read_bytes() + b'{"bad":"private-data"\n')
        self.run_case(self.inputs, "--results", self.results, code=2)

    def test_demo_is_reproducible(self):
        rows = self.run_case("--demo", "--json")
        self.assertEqual(
            [r["state"] for r in rows],
            [
                "accepted",
                "accepted",
                "retry",
                "review",
                "missing",
                "accepted",
            ],
        )
        self.assertEqual(rows[1]["selected_attempt"], 2)
        self.assertEqual(rows[2]["attempts"][0]["file_no"], 2)

    def test_id_can_contain_unicode_and_delimiters(self):
        cid = "雪\n|🪴"
        (decision,) = self.run_case(
            self.write("in", request(cid)),
            "--results",
            self.write("out", {**result(0), "custom_id": cid}),
        )
        self.assertEqual(decision["custom_id"], cid)
        self.assertEqual(decision["state"], "accepted")
