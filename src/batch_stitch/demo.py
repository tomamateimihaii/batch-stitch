"""Build a synthetic two-attempt run on local disk."""

import json


def _write(directory, name, rows):
    path = directory / name
    with path.open("x", encoding="utf-8", newline="\n") as out:
        for row in rows:
            out.write(json.dumps(row) + "\n")
    return path


def _success(key, text):
    content = [{"type": "output_text", "text": text}]
    body = {
        "status": "completed",
        "output": [{"type": "message", "role": "assistant", "content": content}],
    }
    return {"custom_id": key, "response": {"status_code": 200, "body": body}, "error": None}


def _expired(key):
    return {"custom_id": key, "response": None, "error": {"code": "batch_expired"}}


def demo(directory):
    prompts = ["Ocean", "Basil", "Violet", "Snow", "Charcoal", "Lemon"]
    requests = [
        {
            "custom_id": word.lower(),
            "method": "POST",
            "url": "/v1/responses",
            "body": {"model": "demo", "input": f"Name the main color of {word}."},
        }
        for word in prompts
    ]
    first = _write(directory, "input.jsonl", requests)
    short = {
        "custom_id": "snow",
        "response": {"status_code": 200, "body": {"status": "incomplete", "output": []}},
        "error": None,
    }
    output = _write(
        directory,
        "output.jsonl",
        [
            _success("lemon", "yellow"),
            short,
            _success("ocean", "blue"),
        ],
    )
    errors = _write(directory, "errors.jsonl", [_expired("violet"), _expired("basil")])
    retry = _write(directory, "submitted-again.jsonl", requests[1:3])
    second = _write(directory, "second.jsonl", [_expired("violet"), _success("basil", "green")])
    return [(first, [output, errors]), (retry, [second])]
