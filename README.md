# rsi-ple-harness

A general-purpose engineering agent harness for Physical-Engineering's Last Exam (PLE-Bench),
built on [Pi](https://github.com/badlogic/pi-mono) (`@earendil-works/pi-coding-agent` 1.1.0)
under the Apache-2.0 license.

## Components

| File | Purpose |
|---|---|
| `submission.yaml` | Model declaration, install command, and serve entrypoint |
| `serve.py` | WebSocket entrypoint invoking `harness.solve` |
| `harness.py` | Pi runner with native Anthropic/Gemini & OpenAI-compatible routing, read-only Adversarial Critic-Repair loop (supporting files, `final_message`-only, and mixed rubric tasks), and backup/rollback guards |
| `task-tools.ts` | Relays `read`, `write`, `edit`, and `bash` into the task container (with `TASK_TOOLS_READONLY=1` support) |
| `deliverable-verify.ts` | Pre-settle deliverable integrity check, truncation/markup-leak recovery, and `final_message`-only compatibility |
| `rsi-compact.ts` | Dynamic context compaction, sticky observation/image masking, and Auto-Ledger (including conservative bash file-write tracking) |
| `log_compress.ts` | Bounded tool output compression |
| `taskbridge.py` | Competition serve/relay protocol |
| `package.json`, `package-lock.json` | Pinned Pi 1.1.0 dependency tree |

## Local Check & Model Switching

By default `submission.yaml` targets a local OpenAI-compatible server for `$0` dev-set testing:

```bash
uv run python -m kit check --rebuild ../ple-submission-v1 \
  --model-base-url http://<host>:4000/v1 --env-file /path/to/local.env
```

Before official submission, switch `submission.yaml` to:

```yaml
model_api: google-cloud/claude-opus-5-5
```

and remove `model_base_url`. Pi 1.1.0 natively recognizes `claude-opus-5-5` under `anthropic-messages`
(`1M` context, `128K` max output, `max` thinking) with `cacheWarming: "streaming"`, `httpIdleTimeoutMs: 3600000`,
and the Google Cloud compatibility flags preserved automatically.

Never commit `.env`, API keys, or local log files. Keep `artifacts/` committed when submitting.
