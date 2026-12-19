# Batch Stitch

**Recover a partially completed OpenAI Batch job without resubmitting every prompt.** Batch Stitch joins shuffled responses and error files to the original requests by `custom_id`. It remembers which requests succeeded across multiple submissions, restores the original order and writes a smaller retry file for you to inspect.

Use it for offline agent evaluations, classification jobs and extraction pipelines that use **Responses** or **Chat Completions**. No API key, network connection or third-party Python package is needed to run it. Batch Stitch never submits a job.

## Try it

Install with Python 3.11+ and Git in a virtual environment. Choose a new output directory each time.

```sh
python -m pip install git+https://github.com/tomamateimihaii/batch-stitch.git
batch-stitch --demo --out demo
```

```text
Requests 6 | Submissions 2
3 accepted | 1 retry | 1 review | 1 missing
Recovered on retry 1
See audit.jsonl for decisions. No requests sent.
```

The example uses synthetic color questions. Two requests expired in the first batch. On the second attempt, `basil` succeeded and `violet` expired again. Open `demo/retry.jsonl` and you'll find only `violet`. The incomplete answer for `snow` needs review. The lack of a result for `charcoal` could mean a download is missing.

## Recover a job

The [OpenAI Batch guide](https://developers.openai.com/api/docs/guides/batch) explains why you need both downloads. Output order can differ from input order, failures can go to a separate file, and a cancelled or expired job can still have completed requests. [Developers have reported partial completions](https://community.openai.com/t/batch-api-degraded-since-march-4-stuck-at-0-progress-expiring-after-partial-completion/1375809) and [truncated responses inside apparently successful batches](https://community.openai.com/t/auditing-openai-batch-api-silent-drops-status-code-0-truncated-outputs-finish-reason-length-and-3-file-custom-id-reconciliation/1438267).

**1.** Wait for the job to finish. Download all available output and error files. Keep the exact input you submitted. Omit a result file from the command if the service didn't create one.

```sh
batch-stitch requests.jsonl --results output.jsonl errors.jsonl --out first
```

**2.** Check the four files. The JSONL files follow the original input order.

| File | What's inside |
| --- | --- |
| `accepted.jsonl` | One complete result row per accepted request, including the original response wrapper |
| `retry.jsonl` | The original request lines selected for another attempt |
| `audit.jsonl` | Each ID's final state, reason, selected attempt and source lines for every submission |
| `summary.json` | Counts, retry policy and number of successful recoveries |

Review the proposed retries. Submit only the rows you intend to run again through your usual batch workflow. Keep the actual submitted subset. Don't send an empty file.

**3.** After the retry finishes, include its submitted input followed by its own output and error files. This command assumes you submitted all of `first/retry.jsonl`.

```sh
batch-stitch requests.jsonl --results output.jsonl errors.jsonl --attempt first/retry.jsonl second-output.jsonl second-errors.jsonl --out merged
```

Repeat `--attempt` in chronological order for later submissions. Always include earlier evidence. The tool has no persistent state outside the files you give it. Each attempt needs at least one result file, which can be empty if there are no results.

To track a decision in `audit.jsonl`, use the one-based `input_line`, `file_no` and `result_line` for the relevant attempt. For the command above, file 2 of attempt 2 is `second-errors.jsonl`. A conflicting row also has its own file and line numbers.

## Decision rules

| State | Decision |
| --- | --- |
| `accepted` | Keep the first complete result across submissions. A later timeout can't erase it. |
| `retry` | Propose another attempt for an explicit expiration, timeout, server failure or recognized rate limit, within the attempt cap. |
| `review` | Hold conflicting records, refusals, empty or truncated outputs, malformed tool calls, quota errors, permanent failures, unknown errors and exhausted attempts. |
| `missing` | No row arrived for the latest submission and earlier evidence hasn't resolved the request. Check the downloads first. |

- Within one attempt, extra byte-identical copies of the first result are counted once as evidence. Different rows for one ID override all other decisions and force review. Across attempts, a complete result takes precedence over ordinary review flags. Without a success, a review flag blocks retries.
- Responses must have completed status and text or a supported function call. Reasoning alone is insufficient. Chat Completions checks the requested choice count and each finish reason. Treat an accepted record as structurally complete. Check factual quality and application-specific output schemas separately.
- Retry candidates include `batch_expired`, `request_timeout`, `server_error`, HTTP 408 and 5xx with compatible or absent error details, and 429 with an explicit rate-limit signal. An ambiguous 429 stays in review because [the same status can indicate an exhausted budget](https://developers.openai.com/api/docs/guides/error-codes).
- `--max-attempts 3` is the default. The count includes the original submission and advances only when that ID appears in a submitted input. `--include-missing` opts missing rows into this policy. Use it only after confirming the batch is final and downloads are complete. A missing row alone cannot establish whether a request ran.

## Input and automation

Supply UTF-8 JSONL with one object per line, unique string IDs, one model, and a single POST endpoint of `/v1/responses` or `/v1/chat/completions`. The parser rejects duplicate object keys, duplicate submitted IDs and results for IDs outside that attempt. Retry input lines must match their originals byte for byte except for line endings. Even reformatting a request can trigger this check. For edited prompts, use new IDs and a separate run. Always pair the correct downloads with each submission. IDs alone can't prove file provenance.

Use `--json` for a machine-readable summary on stdout. Normal completion returns 0. With `--require-complete`, unresolved rows return 1 after the report is written. Invalid input or an I/O failure returns 2. Existing output directories are refused. Treat an export without `summary.json` as interrupted.

Batch Stitch indexes data in temporary SQLite storage beside the output directory. Leave space for the index and exported files. Original payload bytes are copied with LF line endings, preserving numeric precision. Requests, responses and IDs may contain private information. Keep the working directory private. The audit includes IDs and locations but omits prompt text, model output and error messages.

## Reproduce the 50,000-row test

The [recovery drill](examples/recovery_drill.py) generates reversed results and expires every tenth request. It feeds the 5,000 proposed retries into a simulated second run and verifies every merged answer in order. All data is temporary and synthetic.

```sh
git clone https://github.com/tomamateimihaii/batch-stitch.git
cd batch-stitch
python -m pip install .
python examples/recovery_drill.py --rows 50000
python -m unittest discover -s tests -v
```

[MIT license](LICENSE)
