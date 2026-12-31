# rsi-ple-harness

A general-purpose engineering agent harness for Physical-Engineering's Last Exam (PLE-Bench),
built on [Pi](https://github.com/badlogic/pi-mono) (`@earendil-works/pi-coding-agent` 1.1.0)
under the Apache-2.0 license.

## Target Model

`submission.yaml` targets `google-cloud/gemini-4-neon` (Gemini 4 Neon via the native Gemini API).

Because `gemini-4-neon` (and the other Gemini 4 / Gemini Helium models) are absent from Pi 1.1.0's
built-in catalog and reject Vertex AI `thinkingBudget` parameters with HTTP 400, `harness.py`
explicitly registers Gemini 4+ / Gemini Helium models with `1,048,576` context tokens, `65,536`
max output tokens, `["text", "image"]` modalities, and omits both `reasoning: true` and the
`--thinking` CLI flag. This allows the evaluation model gateway (and local `kit/model_proxy`) to
apply the model's highest native `thinkingLevel` (`XHIGH` for Gemini 4 Neon, Gemini 4 Hydrogen,
and Gemini Helium; `HIGH` for Gemini 4 Argon and Carbon) cleanly.

The harness also preserves native support for `google-cloud/claude-opus-5-5` (`anthropic-messages`,
`1M` context, `128K` max output, `--thinking max`, `cacheWarming: "streaming"`, and Google Cloud
`compat` flags) as well as local `openai-compatible/<model>` servers for offline dev-set runs.

## Components

| File | Purpose |
|---|---|
| `submission.yaml` | Model declaration (`google-cloud/gemini-4-neon`), install command, and serve entrypoint |
| `serve.py` | WebSocket entrypoint invoking `harness.solve` |
| `harness.py` | Pi runner with Gemini 4+/Helium, native Anthropic/Gemini & OpenAI-compatible routing, single-round bounded read-only Adversarial Critic-Repair loop (`RSI_CRITIC_MAX_ROUNDS=1`, `CRITIC_MAX_SEC=600`, supporting files, `final_message`-only, and mixed rubric tasks), backup/rollback guards, and per-turn `[rsi-usage]` prefix-cache telemetry |
| `task-tools.ts` | Relays `read`, `write`, `edit`, and `bash` into the task container (with `TASK_TOOLS_READONLY=1` support) |
| `deliverable-verify.ts` | Pre-settle deliverable integrity check, truncation/markup-leak recovery, and `final_message`-only compatibility |
| `rsi-compact.ts` | Context-window-aware KV-cache-safe compaction (`>=500k` models scale to `750k` effective window with image LRU disabled by default and gated behind `maskHigh`; `<500k` models retain `200k` cap and image LRU), sticky text masking with 8-turn anti-thrash cooldown, passive omission markers, auto-ledger, and circuit-breaker fallback |
| `log_compress.ts` | Bounded tool output compression |
| `taskbridge.py` | Competition serve/relay protocol |
| `package.json`, `package-lock.json` | Pinned Pi 1.1.0 dependency tree |

## KV-Cache-Safe 1M Scaling & Bounded Critic (v1.1.1)

- **Large-Context (`>=500k`) Watermark & Image-LRU Protection (`rsi-compact.ts`)**: Models with
  `contextWindow >= 500,000` (e.g., `1,048,576`-token Gemini 4) automatically scale their effective
  compaction ceiling to `750,000` (`maskHigh=562,500`, `maskLow=337,500`, `softThreshold=600,000`,
  `hardThreshold=675,000`) and disable image LRU eviction by default (`keepRecentImages=-1`,
  `maxImageAgeTurns=-1`, and gated behind `maskHigh` even if explicitly enabled), preventing early
  mid-prefix mutations that break implicit KV prefix caching. Smaller `<500k` models preserve the
  `200k` cap and `keepRecentImages=3` / `maxImageAgeTurns=12` defaults. Passive omission markers
  replace `"re-read if needed"` text, and an 8-turn masking cooldown (bypassed at `hardThreshold`)
  prevents consecutive-turn prefix cache thrashing.
- **Single-Round Bounded Critic-Repair & Usage Telemetry (`harness.py`)**: Defaults to 1 focused
  read-only Critic round (`RSI_CRITIC_MAX_ROUNDS=1`, `CRITIC_MAX_SEC=600`, soft wrap-up at `450s`)
  targeting score-blocking hard constraints, physical/operating-mode boundary transitions, numerical
  consistency, and missing deliverables. Repair replaces Solver's saved `final_message` only on
  clean `rc=0`, non-timeout, non-rollback, `stop`-terminated non-tool completion (preserving Solver's
  answer on timeout/error/rollback/tool-use rounds), plus one compact `[rsi-usage]` line per turn.

## Verification & Local Testing

Run the official submission check with `MODEL_PROXY_URL` and `MODEL_PROXY_KEY` configured in your
environment or an external `--env-file`:

```bash
uv run python -m kit validate ../ple-submission-v1
uv run python -m kit artifacts ../ple-submission-v1
uv run python -m kit check --rebuild ../ple-submission-v1 --env-file /path/to/proxy.env
```

Never commit `.env`, API keys, or local log files. Keep `artifacts/` committed when submitting.
