"""Exercise classifications without depending on transport or the CLI."""

import unittest

from batch_stitch.classify import classify

RESPONSES = "/v1/responses"
CHAT = "/v1/chat/completions"
TEXT = {"type": "output_text", "text": "Blue"}
MESSAGE = {"type": "message", "role": "assistant", "content": [TEXT]}
FUNCTION = {"name": "lookup", "arguments": '{"region":"west"}'}
CHOICE = {"finish_reason": "stop", "message": {"role": "assistant", "content": "Blue"}}


def http(body, status=200):
    return {"response": {"status_code": status, "body": body}, "error": None}


def result(*items, **fields):
    return http({"status": "completed", "output": list(items), **fields})


class ResponsesTests(unittest.TestCase):
    def test_completed_message_can_follow_reasoning(self):
        row = result({"type": "reasoning", "summary": []}, MESSAGE)
        self.assertEqual(classify(row, RESPONSES), ("accepted", "completed"))
        self.assertEqual(classify(row, CHAT)[0], "review")

    def test_explicit_completion_and_output_required(self):
        for row in [
            http({"output": [MESSAGE]}),
            result(),
            result({"type": "reasoning"}),
            result(MESSAGE, status="incomplete"),
            result(MESSAGE, status="failed"),
            result(MESSAGE, incomplete_details={"reason": "max_output_tokens"}),
            result(MESSAGE, error={"code": "server_error"}),
            result({**MESSAGE, "status": "in_progress"}),
            result({**MESSAGE, "content": [{**TEXT, "text": "  "}]}),
            result(MESSAGE, {"type": "unknown"}),
        ]:
            with self.subTest(row=row):
                self.assertEqual(classify(row, RESPONSES)[0], "review")

    def test_later_refusal_overrides_text(self):
        refusal = {"type": "refusal", "refusal": "Declined"}
        row = result(MESSAGE, {**MESSAGE, "content": [TEXT, refusal]})
        self.assertEqual(classify(row, RESPONSES), ("review", "refusal"))

    def test_function_call_requires_name_and_object_arguments(self):
        call = {"type": "function_call", "call_id": "step1", **FUNCTION}
        self.assertEqual(classify(result(call), RESPONSES)[0], "accepted")
        for invalid in [
            {"name": " "},
            {"arguments": "{"},
            {"arguments": "[]"},
            {"arguments": '{"bad":NaN}'},
            {"arguments": None},
        ]:
            with self.subTest(invalid=invalid):
                self.assertEqual(classify(result({**call, **invalid}), RESPONSES)[0], "review")


class ChatTests(unittest.TestCase):
    def test_all_choices_must_finish(self):
        self.assertEqual(classify(http({"choices": [CHOICE]}), CHAT)[0], "accepted")
        for finish in ["length", "content_filter", "tool_calls", "unexpected", None]:
            with self.subTest(finish=finish):
                row = http({"choices": [CHOICE, {**CHOICE, "finish_reason": finish}]})
                self.assertEqual(classify(row, CHAT)[0], "review")

    def test_review_empty_or_refused_messages(self):
        for msg in [
            {},
            {"content": "  "},
            {"content": 3},
            {"content": "Blue", "refusal": "Declined"},
        ]:
            with self.subTest(msg=msg):
                row = http({"choices": [{**CHOICE, "message": msg}]})
                self.assertEqual(classify(row, CHAT)[0], "review")

    def test_tool_finish_requires_matching_call_structure(self):
        call = {"type": "function", "id": "step1", "function": FUNCTION}
        for finish, message, expected in [
            ("tool_calls", {"content": None, "tool_calls": [call]}, "accepted"),
            ("tool_calls", {"content": False, "tool_calls": [call]}, "review"),
            ("function_call", {"function_call": FUNCTION}, "accepted"),
            ("tool_calls", {"tool_calls": [call, None]}, "review"),
            ("stop", {"content": "Blue", "tool_calls": [call]}, "review"),
        ]:
            with self.subTest(message=message):
                row = http({"choices": [{"finish_reason": finish, "message": message}]})
                self.assertEqual(classify(row, CHAT)[0], expected)


class FailureTests(unittest.TestCase):
    def test_batch_allowlist(self):
        for code in ["server_error", "request_timeout", "batch_expired"]:
            row = {"response": None, "error": {"code": code}}
            self.assertEqual(classify(row, RESPONSES), ("retry", code))
        unknown = {"error": {"code": "private_detail", "message": "server_error"}}
        self.assertEqual(classify(unknown, RESPONSES), ("review", "unknown_error"))

    def test_retry_transient_http_failures_only(self):
        for status, body in [
            (408, None),
            (503, {}),
            (500, {"error": {"type": "server_error"}}),
            (429, {"error": {"code": "rate_limit_exceeded", "type": "tokens"}}),
            (429, {"error": {"type": "rate_limit_error", "code": "slow_down"}}),
        ]:
            with self.subTest(status=status):
                self.assertEqual(classify(http(body, status), CHAT)[0], "retry")
        for status in [400, 401, 403, 404, 409, 422, 429, 600]:
            self.assertEqual(classify(http({}, status), CHAT)[0], "review")

    def test_quota_and_unknown_codes_never_retried(self):
        for error in [
            {"code": "insufficient_quota"},
            {"code": "credit_balance_exhausted"},
            {"code": "project_spend_limit_exceeded"},
            {"type": "insufficient_quota", "code": "rate_limit_exceeded"},
            {"message": "Unrecognized failure"},
            {"code": "unknown_error"},
        ]:
            for status in [408, 429, 503]:
                with self.subTest(error=error, status=status):
                    row = http({"error": error}, status)
                    self.assertEqual(classify(row, RESPONSES)[0], "review")

    def test_contradictory_failure_and_output(self):
        row = result(MESSAGE)
        row["error"] = {"code": "batch_expired"}
        self.assertEqual(classify(row, RESPONSES), ("review", "conflicting_result"))
        mixed = http({"choices": [CHOICE], "error": {"code": "server_error"}}, 503)
        self.assertEqual(classify(mixed, CHAT)[0], "review")
        nested = result(MESSAGE)
        nested["response"]["error"] = {"code": "server_error"}
        self.assertEqual(classify(nested, RESPONSES)[0], "review")

    def test_malformed_values_are_reviewable(self):
        for row in [
            None,
            {},
            {"error": []},
            {"response": 0},
            {"error": {"code": []}},
            http([], 500),
            http({"error": {"type": {}}}, 429),
            http({}, "200"),
            http(None),
            http({"choices": [[]]}),
            result(None),
            result({"type": {}}),
            result({**MESSAGE, "content": [None]}),
        ]:
            for endpoint in [CHAT, RESPONSES]:
                with self.subTest(row=row, endpoint=endpoint):
                    self.assertEqual(classify(row, endpoint)[0], "review")
        self.assertEqual(classify(result(MESSAGE), "/v1/embeddings")[0], "review")
