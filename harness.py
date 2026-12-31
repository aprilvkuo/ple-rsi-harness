# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Pi coding agent harness (`@earendil-works/pi-coding-agent`).

Runs Pi on a task container through `taskbridge.Relay`. `task-tools.ts` routes
`read`, `write`, `edit`, and `bash` to the task container (supporting
`TASK_TOOLS_READONLY=1` to omit `write` and `edit` for read-only verification
passes). After the main Solver completes with sufficient remaining budget and
new/modified deliverables on disk, an optional fresh-context Adversarial Critic
loop (`RSI_CRITIC_MAX_ROUNDS`, default 1) independently audits the deliverables
and triggers targeted Solver repair only on concrete, evidence-backed hard
defects, guarded by pre-change backups and structural rollback checks.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

import taskbridge

HERE = pathlib.Path(__file__).resolve().parent
# npm ci, from package-lock.json
PI = shutil.which("pi") or str(HERE / "node_modules" / ".bin" / "pi")
# pi's --thinking level: off, minimal, low, medium, high, xhigh or max
THINKING = "max"
# stop pi this long before the deadline (less on short tasks) so its answer
# arrives
STOP_BEFORE_SEC = 90
CATALOG_TIMEOUT_SEC = 30
# Compaction budget aligned with settings.json and rsi-compact.ts.
# floor(0.8 * 40000) = 32000 summary output tokens (vs 13107 default).
# Context window ceiling and image LRU masking auto-scale inside rsi-compact.ts
# from the active model's contextWindow (>=500k -> 750k effectiveWindow, image
# LRU disabled by default; <500k -> 200k effectiveWindow, keepRecentImages=3).
COMPACTION_RESERVE_TOKENS = 40000
COMPACTION_KEEP_RECENT_TOKENS = 20000
# Provider-safe Pi retry & HTTP idle defaults (aligned with pi-opus reference).
RETRY_SETTINGS = {
    "maxRetries": 8,
    "baseDelayMs": 2000,
    "maxAgentDelayMs": 60000,
}
HTTP_IDLE_TIMEOUT_MS = 3_600_000
# Adversarial Critic loop budgets (overridable via env vars).
DEFAULT_CRITIC_MAX_ROUNDS = 1
DEFAULT_CRITIC_MIN_REMAINING_SEC = 900
CRITIC_MAX_SEC = 600
REPAIR_MAX_SEC = 1200
MAX_FINAL_MESSAGE_AUDIT_CHARS = 32000
MIN_FINAL_MESSAGE_AUDIT_CHARS = 40
FALLBACK_EMPTY_FINAL = "(pi stopped without a final message)"
# Request features the Google Cloud route for Claude refuses. pi leaves them
# out, and the Anthropic API works without them too.
COMPAT = {
    "supportsStrictTools": False,
    "supportsMidConvoEffort": False,
    "supportsMidConvoSystemMessages": False,
    "supportsMidConvoToolChanges": False,
}
# Generic fallback limits for models absent from Pi's built-in catalog.
# Override via MODEL_CONTEXT_WINDOW / MODEL_MAX_TOKENS / MODEL_INPUT_MODALITIES.
# Intentionally omits `reasoning: true` so OpenAI-compatible endpoints that
# reject `reasoning_effort` do not fail with HTTP 400.
UNKNOWN_MODEL = {
    "input": ["text", "image"],
    "contextWindow": 262144,
    "maxTokens": 65536,
}
# Gemini 4+ and Gemini Helium models are absent from Pi 1.1.0's built-in
# catalog and reject `thinkingBudget` with HTTP 400 on Vertex AI.
# Leave `reasoning` unset (and omit `--thinking`) so the evaluation gateway /
# local model proxy (`effort_default.py`) applies the model's default
# `thinkingLevel` (`XHIGH` for Neon/Hydrogen/Helium, `HIGH` for Argon/Carbon).
_GEMINI_THINKING_LEVEL_RE = re.compile(
    r"gemini-(?:[4-9]|[1-9]\d|helium)", re.IGNORECASE
)
GEMINI_4_MODEL = {
    "input": ["text", "image"],
    "contextWindow": 1_048_576,
    "maxTokens": 65_536,
}
NOTE = (
    "You are working on an engineering task. Your tools act on the task's Linux"
    " container, whose working directory is {workdir}; it has no internet"
    " access. Read the whole instruction and the files it points to, put every"
    " deliverable exactly where and in the format the instruction asks, and"
    " check what you wrote. When you are done, reply with a short summary of"
    " what you delivered and where."
    "\n\nExecution discipline:\n"
    "1. Early Working Draft: After reading the instruction and key inputs, run"
    " a script early to write a complete, structurally valid draft of every"
    " deliverable at its exact required path. Do not spend dozens of turns"
    " exploring with zero output files on disk.\n"
    "2. Self-Audit Script: After writing the draft, write and run a local"
    " verification script that re-reads every deliverable from disk and checks:"
    " (a) every hard constraint, ID, required field, section, and sub-file from"
    " the instruction and input docs is covered with no None/TBD/placeholders;"
    " (b) summary tables, registers, and reports match independently recomputed"
    " values across all files; (c) physical scale & input grounding — load or"
    " execute each generated numeric, geometric, tabular, or code artifact"
    " end-to-end and compare its units, dimensions, coordinate/value bounding"
    " boxes, order-of-magnitude range, and entity counts directly against the"
    " raw input files (catching unit inversions, shifted coordinate frames, or"
    " empty/degenerate outputs).\n"
    "3. Direct Image Inspection: For drawings or image inputs, inspect them"
    " directly with the read tool (or combine with scripts) instead of guessing"
    " from ASCII art.\n"
    "4. Concise Turns & Pivot Rule: Put complex logic in script files rather"
    " than long single-turn reasoning. After two consecutive identical errors,"
    " diagnose and switch approach. Never announce a next step without calling"
    " a tool."
)
TIME_NOTE = (
    " You have about {minutes} minutes in all; leave time to finish and verify"
    " the deliverables."
)


def note(session: taskbridge.Session) -> str:
  """Returns the Solver system prompt note, including remaining time if set."""
  text = NOTE.format(workdir=session.workdir)
  left = session.time_left()
  if left is None:
    return text
  return text + TIME_NOTE.format(minutes=max(1, int(left // 60)))
CRITIC_SYSTEM_PROMPT = (
    "You are an independent adversarial QA reviewer auditing deliverables in"
    " {workdir} (no internet access). Your workspace is strictly read-only:"
    " write/edit tools are disabled, and you MUST NOT create, modify, or delete"
    " any file inside {workdir}. If you need a temporary script, write it only"
    " to /tmp/critic_audit.py and never touch workspace deliverables.\n\n"
    "Focus strictly on score-blocking hard constraints, physical or"
    " operating-mode boundary transitions (where active equipment, geometry,"
    " loads, limits, or configuration change across stages/modes), numerical"
    " consistency, and missing required deliverables; ignore minor formatting,"
    " wording, or stylistic nits.\n\n"
    "Do NOT trust the solver's summary claim and do NOT reuse any solver-written"
    " audit or check script. Re-read the original task instruction and all"
    " relevant input specification, contract, addendum, and schema files"
    " directly, then inspect the actual deliverables on disk using"
    " /tmp/critic_audit.py across 4 hard checks:\n"
    "1. Hard clauses & exact contract coverage: check for any omitted explicit"
    " numbered requirement, prohibition, delay/ordering constraint, missing"
    " required file/column/section, mismatched exact enum spelling or casing"
    " versus source documents, or leftover None/TBD/placeholder values.\n"
    "2. Cross-file conservation & consistency: check that totals, quantities,"
    " areas, schedules, constraint IDs, and conclusions match 100% across all"
    " files inside the delivered package.\n"
    "3. Independent from-scratch recomputation: pick 2-3 core pass/fail"
    " physical or mathematical hard constraints, write <=30 lines from raw"
    " input files and delivered geometry/parameters, and verify whether the"
    " recomputed values match the deliverable's declared values and bounds.\n"
    "4. Physical scale, units, bounds & entity-count check: load/execute each"
    " numeric, geometric, tabular, or code deliverable end-to-end and compare"
    " its units, dimensions, coordinate/value bounding boxes, order-of-magnitude"
    " range, and entity counts directly against the raw input files (catching"
    " unit inversions, shifted frames, or degenerate empty shells).\n"
    "5. Visual/drawing spot-check (if drawings/images exist): use the read tool"
    " to spot-check critical items for obvious omissions or invalid layouts.\n\n"
    "Keep all temporary verification scripts fast and lightweight (<15s per"
    " run; avoid heavy pixel-by-pixel convolutions or brute-force exhaustive"
    " searches) so you always emit your final verdict within the time budget.\n\n"
    "Strict output contract (no stylistic or wording nitpicks):\n"
    "- If you find NO concrete, evidence-backed hard defect, end your reply"
    " with a standalone final line:\n"
    "CRITIC_VERDICT: PASS\n"
    "- If you find ANY concrete hard defect backed by both input source"
    " evidence and actual disk evidence, list numbered defects in the form:\n"
    "1. [defect_type] <input source evidence> -> <deliverable file/line/value>"
    " -> <independent recomputation or verification finding>\n"
    "and end your reply with a standalone final line:\n"
    "CRITIC_VERDICT: FAIL"
)

_VERDICT_RE = re.compile(
    r"^\s*[*_`]*CRITIC_VERDICT:\s*(PASS|FAIL)[*_`]*\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_NUMBERED_DEFECT_RE = re.compile(r"^\s*(?:\d+[.)]|[-*]\s*\[)", re.MULTILINE)
_SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
}
_SKIP_SUFFIXES = (".pyc", ".pyo", ".tmp")


def _parse_int_env(name: str, default: int, min_val: int = 0) -> int:
  raw = os.environ.get(name, "").strip()
  if not raw:
    return default
  try:
    val = int(raw)
  except ValueError:
    return default
  return val if val >= min_val else default


def _uses_proxy_thinking_level(
    provider_name: str | None, model: str | None
) -> bool:
  """Returns True for Google Gemini 4+/Helium models that reject thinkingBudget."""
  p = (provider_name or "").strip().lower()
  m = (model or "").strip().lower()
  if not m:
    return False
  return p in ("google", "google-cloud", "google-vertex", "gemini") and bool(
      _GEMINI_THINKING_LEVEL_RE.search(m)
  )


def _unknown_model_config(
    provider_name: str | None = None, model: str | None = None
) -> dict[str, Any]:
  """Returns generic limits for unknown models, honoring env overrides."""
  use_g4 = _uses_proxy_thinking_level(provider_name, model)
  defaults = GEMINI_4_MODEL if use_g4 else UNKNOWN_MODEL
  cfg: dict[str, Any] = {
      "input": list(defaults["input"]),
      "contextWindow": defaults["contextWindow"],
      "maxTokens": defaults["maxTokens"],
  }
  raw_ctx = os.environ.get("MODEL_CONTEXT_WINDOW", "").strip()
  if raw_ctx:
    try:
      parsed = int(raw_ctx)
      if parsed >= 8192:
        cfg["contextWindow"] = parsed
    except ValueError:
      pass
  raw_max = os.environ.get("MODEL_MAX_TOKENS", "").strip()
  if raw_max:
    try:
      parsed = int(raw_max)
      if parsed >= 1024:
        cfg["maxTokens"] = parsed
    except ValueError:
      pass
  raw_input = os.environ.get("MODEL_INPUT_MODALITIES", "").strip()
  if raw_input:
    mods = [m.strip() for m in raw_input.split(",") if m.strip()]
    if mods:
      cfg["input"] = mods
  raw_reasoning = os.environ.get("MODEL_REASONING", "").strip().lower()
  if raw_reasoning in ("1", "true", "yes"):
    cfg["reasoning"] = True
  elif raw_reasoning in ("0", "false", "no"):
    cfg["reasoning"] = False
  elif use_g4:
    # Intentionally omit `reasoning` for Gemini 4+ / Gemini Helium: Pi 1.1.0
    # sends `thinkingBudget` when `reasoning` is true, which Vertex AI rejects
    # with HTTP 400. Omitting it lets the model proxy inject `thinkingLevel`.
    pass
  elif provider_name in ("anthropic", "google"):
    # Native Claude / earlier Gemini endpoints support reasoning; omit on
    # unknown OpenAI-compatible servers that may reject `reasoning_effort`.
    cfg["reasoning"] = True
  return cfg


def provider() -> tuple[str, dict[str, Any]]:
  """Returns the Pi provider name and its `models.json` entry."""
  anth_url = os.environ.get("ANTHROPIC_BASE_URL", "").strip().rstrip("/")
  if anth_url:
    return "anthropic", {
        "baseUrl": anth_url,
        "api": "anthropic-messages",
        "apiKey": "$ANTHROPIC_API_KEY",
        "compat": dict(COMPAT),
    }
  gemini_url = os.environ.get("GOOGLE_GEMINI_BASE_URL", "").strip().rstrip("/")
  if gemini_url:
    return "google", {
        "baseUrl": gemini_url + "/v1beta",
        "api": "google-generative-ai",
        "apiKey": "$GEMINI_API_KEY",
    }
  return "model", {
      "baseUrl": os.environ["MODEL_BASE_URL"].strip().rstrip("/"),
      "api": "openai-completions",
      "apiKey": "$MODEL_API_KEY",
  }


def build_settings(provider_name: str) -> dict[str, Any]:
  """Builds Pi settings.json preserving native Claude cache warming & timeouts."""
  override = os.environ.get("RSI_CACHE_WARMING", "").strip().lower()
  if override in ("off", "streaming", "idle"):
    cache_warming = override
  else:
    # Keep streaming cache warming on Anthropic (matches pi-opus reference);
    # avoid extra warming pings on OpenAI-compatible local servers.
    cache_warming = "streaming" if provider_name == "anthropic" else "off"
  return {
      "defaultProjectTrust": "never",
      "quietStartup": True,
      "cacheWarming": cache_warming,
      "retry": dict(RETRY_SETTINGS),
      "httpIdleTimeoutMs": HTTP_IDLE_TIMEOUT_MS,
      "compaction": {
          "enabled": True,
          "reserveTokens": COMPACTION_RESERVE_TOKENS,
          "keepRecentTokens": COMPACTION_KEEP_RECENT_TOKENS,
      },
  }


def in_catalog(name: str, model: str, env: dict[str, str]) -> bool:
  """Checks whether Pi's built-in model catalog recognizes `model`."""
  try:
    out = subprocess.run(
        [PI, "--offline", "--list-models", model],
        env=env,
        capture_output=True,
        text=True,
        timeout=CATALOG_TIMEOUT_SEC,
        check=False,
    ).stdout
  except (subprocess.TimeoutExpired, OSError):
    return False
  return any(line.split()[:2] == [name, model] for line in out.splitlines())


def configure(
    agent_dir: pathlib.Path,
    relay: taskbridge.Relay,
    session: taskbridge.Session,
    env: dict[str, str],
) -> tuple[str, str]:
  """Writes Pi's model, settings, and MCP configuration files for a task."""
  model = os.environ["MODEL_NAME"]
  name, config = provider()
  models = agent_dir / "models.json"
  models.write_text(json.dumps({"providers": {name: config}}))
  if not in_catalog(name, model, env):
    config["models"] = [{"id": model, "name": model, **_unknown_model_config(name, model)}]
    models.write_text(json.dumps({"providers": {name: config}}))
  settings = build_settings(name)
  (agent_dir / "settings.json").write_text(json.dumps(settings))
  servers = {
      s["name"]: {"url": relay.mcp_url(s["name"]), "timeout": 300}
      for s in session.mcp_servers
  }
  (agent_dir / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
  return name, model


def parse_critic_verdict(text: str) -> tuple[str, list[str], str]:
  """Parses Critic's strict verdict contract; fails open on ambiguity.

  Returns:
    `(verdict, defects, defect_text)` where `verdict` is `"PASS"`, `"FAIL"`,
    or `"UNKNOWN"`.
  """
  if not text or not text.strip():
    return "UNKNOWN", [], ""
  matches = list(_VERDICT_RE.finditer(text))
  if not matches:
    return "UNKNOWN", [], ""
  last = matches[-1]
  verdict = last.group(1).upper()
  if verdict == "PASS":
    return "PASS", [], ""
  after = text[last.end() :].strip()
  before = text[: last.start()].strip()
  candidate = after if len(after) >= 20 else before
  if not candidate:
    return "UNKNOWN", [], ""
  lines = candidate.splitlines()
  numbered = [ln.strip() for ln in lines if _NUMBERED_DEFECT_RE.match(ln)]
  defect_text = candidate[-6000:] if len(candidate) > 6000 else candidate
  if numbered:
    return "FAIL", numbered, defect_text
  # Accept explicit defect section even without standard numbering.
  if len(candidate) >= 30:
    return "FAIL", [candidate[:200]], defect_text
  return "UNKNOWN", [], ""


def _diff_deliverables(
    before: dict[str, list[int]], after: dict[str, list[int]]
) -> list[str]:
  changed: list[str] = []
  for rel, meta in sorted(after.items()):
    name = pathlib.PurePosixPath(rel).name
    if name == "critic_audit.py" or name.endswith(_SKIP_SUFFIXES):
      continue
    if before.get(rel) != meta:
      changed.append(rel)
  return changed


def _latest_session_file(sessions_dir: pathlib.Path) -> pathlib.Path | None:
  if not sessions_dir.is_dir():
    return None
  files = sorted(
      sessions_dir.glob("*.jsonl"),
      key=lambda p: p.stat().st_mtime_ns,
      reverse=True,
  )
  return files[0] if files else None


async def _log_critic(session: taskbridge.Session, message: str) -> None:
  print(message, file=sys.stderr, flush=True)
  try:
    await session.log(message)
  except Exception:
    pass


async def _exec_json(
    session: taskbridge.Session, script: str, timeout_sec: int = 45
) -> dict[str, Any] | None:
  cmd = f"python3 -c {shlex.quote(script)}"
  try:
    res = await session.exec(cmd, timeout_sec=timeout_sec)
  except Exception:
    return None
  if res.get("exit_code") != 0:
    return None
  out = (res.get("output") or "").strip()
  for line in reversed(out.splitlines()):
    line = line.strip()
    if line.startswith("{") and line.endswith("}"):
      try:
        parsed = json.loads(line)
        if isinstance(parsed, dict):
          return parsed
      except ValueError:
        continue
  return None


async def _snapshot_workdir(session: taskbridge.Session) -> dict[str, list[int]]:
  script = (
      "import json, os\n"
      f"root = {session.workdir!r}\n"
      f"skip = {sorted(_SKIP_DIRS)!r}\n"
      "snap = {}\n"
      "for dp, dns, fns in os.walk(root):\n"
      "    rel_d = os.path.relpath(dp, root)\n"
      "    depth = 0 if rel_d == '.' else rel_d.count(os.sep) + 1\n"
      "    dns[:] = [d for d in sorted(dns) if d not in skip and not d.startswith('.rsi_backup_')]\n"
      "    if depth >= 4:\n"
      "        dns[:] = []\n"
      "    for fn in sorted(fns):\n"
      "        p = os.path.join(dp, fn)\n"
      "        try:\n"
      "            if os.path.islink(p):\n"
      "                continue\n"
      "            st = os.stat(p)\n"
      "            if not os.path.isfile(p):\n"
      "                continue\n"
      "            rel = os.path.relpath(p, root).replace(os.sep, '/')\n"
      "            snap[rel] = [int(st.st_size), int(st.st_mtime_ns)]\n"
      "        except OSError:\n"
      "            pass\n"
      "print(json.dumps(snap))\n"
  )
  data = await _exec_json(session, script, timeout_sec=30)
  return data if isinstance(data, dict) else {}


async def _inspect_deliverables(
    session: taskbridge.Session, rel_paths: list[str]
) -> tuple[str, dict[str, dict[str, Any]]]:
  script = (
      "import hashlib, json, os, zipfile\n"
      f"root = {session.workdir!r}\n"
      f"rels = {rel_paths!r}\n"
      "info = {}\n"
      "for rel in rels:\n"
      "    p = os.path.join(root, rel)\n"
      "    if not os.path.isfile(p):\n"
      "        continue\n"
      "    st = os.stat(p)\n"
      "    sha = ''\n"
      "    if st.st_size <= 104857600:\n"
      "        h = hashlib.sha256()\n"
      "        with open(p, 'rb') as f:\n"
      "            for chunk in iter(lambda: f.read(1048576), b''):\n"
      "                h.update(chunk)\n"
      "        sha = h.hexdigest()\n"
      "    entry = {'size': int(st.st_size), 'mtime_ns': int(st.st_mtime_ns), 'sha256': sha}\n"
      "    if rel.lower().endswith('.zip'):\n"
      "        try:\n"
      "            with zipfile.ZipFile(p, 'r') as zf:\n"
      "                entry['zip_members'] = [[z.filename, int(z.file_size)] for z in zf.infolist()[:120]]\n"
      "        except Exception as e:\n"
      "            entry['zip_error'] = str(e)[:120]\n"
      "    info[rel] = entry\n"
      "print(json.dumps(info))\n"
  )
  data = await _exec_json(session, script, timeout_sec=45)
  integrity = data if isinstance(data, dict) else {}
  lines: list[str] = []
  for rel in sorted(integrity):
    ent = integrity[rel]
    full = os.path.join(session.workdir, rel)
    lines.append(f"- {full} ({ent.get('size', 0)} bytes)")
    if "zip_error" in ent:
      lines.append(f"  zip_error: {ent['zip_error']}")
    elif isinstance(ent.get("zip_members"), list):
      for name, sz in ent["zip_members"][:60]:
        lines.append(f"  - [zip] {name} ({sz} bytes)")
      if len(ent["zip_members"]) > 60:
        lines.append(f"  - ... ({len(ent['zip_members']) - 60} more members)")
  return "\n".join(lines) or "(no deliverable metadata collected)", integrity


async def _backup_deliverables(
    session: taskbridge.Session, rel_paths: list[str], backup_dir: str
) -> bool:
  script = (
      "import json, os, shutil\n"
      f"root = {session.workdir!r}\n"
      f"rels = {rel_paths!r}\n"
      f"bdir = {backup_dir!r}\n"
      "files_dir = os.path.join(bdir, 'files')\n"
      "if os.path.exists(bdir):\n"
      "    shutil.rmtree(bdir, ignore_errors=True)\n"
      "os.makedirs(files_dir, exist_ok=True)\n"
      "saved = []\n"
      "for rel in rels:\n"
      "    src = os.path.join(root, rel)\n"
      "    if not os.path.isfile(src):\n"
      "        continue\n"
      "    st = os.stat(src)\n"
      "    if st.st_size <= 0:\n"
      "        continue\n"
      "    dst = os.path.join(files_dir, rel)\n"
      "    os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
      "    shutil.copy2(src, dst)\n"
      "    saved.append(rel)\n"
      "with open(os.path.join(bdir, 'manifest.json'), 'w') as f:\n"
      "    json.dump({'files': saved}, f)\n"
      "print(json.dumps({'ok': True, 'count': len(saved)}))\n"
  )
  data = await _exec_json(session, script, timeout_sec=60)
  return bool(data and data.get("ok"))


async def _restore_deliverables(
    session: taskbridge.Session, backup_dir: str
) -> bool:
  script = (
      "import json, os, shutil\n"
      f"root = {session.workdir!r}\n"
      f"bdir = {backup_dir!r}\n"
      "mp = os.path.join(bdir, 'manifest.json')\n"
      "if not os.path.isfile(mp):\n"
      "    print(json.dumps({'ok': False, 'reason': 'missing_manifest'}))\n"
      "    raise SystemExit(0)\n"
      "saved = json.load(open(mp)).get('files', [])\n"
      "restored = 0\n"
      "for rel in saved:\n"
      "    src = os.path.join(bdir, 'files', rel)\n"
      "    dst = os.path.join(root, rel)\n"
      "    if os.path.isfile(src):\n"
      "        os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
      "        shutil.copy2(src, dst)\n"
      "        restored += 1\n"
      "print(json.dumps({'ok': True, 'restored': restored}))\n"
  )
  data = await _exec_json(session, script, timeout_sec=60)
  return bool(data and data.get("ok"))


async def _verify_and_maybe_restore(
    session: taskbridge.Session, backup_dir: str
) -> tuple[bool, list[str]]:
  """Checks backed-up deliverables remain non-empty and structurally valid.

  Restores all backed-up files on any regression and returns `(restored, issues)`.
  """
  script = (
      "import ast, csv, json, os, shutil, zipfile\n"
      f"root = {session.workdir!r}\n"
      f"bdir = {backup_dir!r}\n"
      "mp = os.path.join(bdir, 'manifest.json')\n"
      "if not os.path.isfile(mp):\n"
      "    print(json.dumps({'restored': False, 'issues': []}))\n"
      "    raise SystemExit(0)\n"
      "saved = json.load(open(mp)).get('files', [])\n"
      "issues = []\n"
      "for rel in saved:\n"
      "    p = os.path.join(root, rel)\n"
      "    if not os.path.isfile(p):\n"
      "        issues.append(f'missing:{rel}')\n"
      "        continue\n"
      "    if os.path.getsize(p) <= 0:\n"
      "        issues.append(f'empty:{rel}')\n"
      "        continue\n"
      "    low = rel.lower()\n"
      "    try:\n"
      "        if low.endswith('.zip'):\n"
      "            with zipfile.ZipFile(p, 'r') as zf:\n"
      "                bad = zf.testzip()\n"
      "                if bad is not None or not zf.namelist():\n"
      "                    issues.append(f'bad_zip:{rel}:{bad}')\n"
      "        elif low.endswith('.json'):\n"
      "            json.load(open(p, encoding='utf-8'))\n"
      "        elif low.endswith('.py'):\n"
      "            ast.parse(open(p, encoding='utf-8').read(), filename=rel)\n"
      "        elif low.endswith('.csv'):\n"
      "            with open(p, encoding='utf-8', newline='') as f:\n"
      "                row = next(csv.reader(f), None)\n"
      "                if not row:\n"
      "                    issues.append(f'empty_csv:{rel}')\n"
      "    except Exception as e:\n"
      "        issues.append(f'corrupt:{rel}:{type(e).__name__}')\n"
      "restored = False\n"
      "if issues:\n"
      "    for rel in saved:\n"
      "        src = os.path.join(bdir, 'files', rel)\n"
      "        dst = os.path.join(root, rel)\n"
      "        if os.path.isfile(src):\n"
      "            os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
      "            shutil.copy2(src, dst)\n"
      "    restored = True\n"
      "print(json.dumps({'restored': restored, 'issues': issues[:10]}))\n"
  )
  data = await _exec_json(session, script, timeout_sec=60)
  if not isinstance(data, dict):
    return False, ["verify_exec_failed"]
  return bool(data.get("restored")), list(data.get("issues") or [])


def _count_integrity_changes(
    pre: dict[str, dict[str, Any]], post: dict[str, dict[str, Any]]
) -> int:
  changed = 0
  for rel, ent in pre.items():
    cur = post.get(rel)
    if cur is None:
      changed += 1
    elif (
        cur.get("size") != ent.get("size")
        or cur.get("mtime_ns") != ent.get("mtime_ns")
        or (ent.get("sha256") and cur.get("sha256") != ent.get("sha256"))
    ):
      changed += 1
  return changed


class Run:
  """Tracks JSON stream events from a single Pi subprocess run."""

  def __init__(
      self, session: taskbridge.Session, model: str, phase: str = "solver"
  ):
    self.session, self.model, self.phase, self.replies = (
        session,
        model,
        phase,
        0,
    )
    self.last_text = ""
    self.last_stop_reason = ""
    self.last_had_tool_calls = False
    self.final_stop_text = ""
    self.rc: int | None = None

  async def on_event(self, event: dict[str, Any]) -> None:
    """Processes a parsed JSON event from Pi, updating final message and usage."""
    kind, message = event.get("type"), event.get("message") or {}
    if kind == "message_end" and message.get("role") == "assistant":
      self.replies += 1
      content = message.get("content") or []
      text = "\n".join(
          b.get("text", "")
          for b in content
          if isinstance(b, dict) and b.get("type") == "text"
      )
      tool_calls = sum(
          1
          for b in content
          if isinstance(b, dict)
          and b.get("type") in ("toolCall", "tool_use", "tool_call")
      )
      text_stripped = text.strip()
      if text_stripped:
        self.last_text = text_stripped
      raw_stop_reason = message.get("stopReason")
      stop_reason = (
          raw_stop_reason.strip() if isinstance(raw_stop_reason, str) else ""
      )
      has_tool_call = tool_calls > 0
      self.last_stop_reason = stop_reason
      self.last_had_tool_calls = has_tool_call
      if stop_reason == "stop" and not has_tool_call and text_stripped:
        self.final_stop_text = text_stripped
      else:
        self.final_stop_text = ""
      # input_tokens counts cached prompt tokens too
      u = message.get("usage") or {}
      raw_in = int(u.get("input", 0) or 0)
      cache_read = int(u.get("cacheRead", 0) or 0)
      cache_write = int(u.get("cacheWrite", 0) or 0)
      out_tokens = int(u.get("output", 0) or 0)
      total_in = raw_in + cache_read + cache_write
      uncached = raw_in + cache_write
      if stop_reason == "error":
        await self.session.log(
            f"pi: model error: {message.get('errorMessage')}"
        )
      if stop_reason in ("length", "aborted") or (
          tool_calls == 0 and not text_stripped
      ):
        await self.session.log(
            f"pi: turn_stop stopReason={stop_reason} out={out_tokens}"
            f" text_chars={len(text_stripped)} tool_calls={tool_calls}"
        )
      await self.session.usage(
          self.model,
          input_tokens=total_in,
          output_tokens=out_tokens,
          cache_read_tokens=cache_read,
      )
      if isinstance(u, dict) and any(
          k in u for k in ("input", "cacheRead", "cacheWrite", "output")
      ):
        hit_pct = (100.0 * cache_read / total_in) if total_in > 0 else 0.0
        usage_line = (
            f"[rsi-usage] phase={self.phase} turn={self.replies}"
            f" in={total_in} uncached={uncached} cache_read={cache_read}"
            f" hit_pct={hit_pct:.1f} out={out_tokens}"
        )
        print(usage_line, file=sys.stderr, flush=True)
        await self.session.log(usage_line)
    elif kind == "tool_execution_start":
      await self.session.log(
          f"pi: {event.get('toolName')} {json.dumps(event.get('args'))[:300]}"
      )
    elif kind in ("auto_retry_start", "compaction_start"):
      await self.session.log(f"pi: {kind} {json.dumps(event)[:300]}")

  async def on_line(self, line: bytes) -> None:
    """Parses a raw stdout line from Pi as JSON and forwards it to `on_event`."""
    try:
      event = json.loads(line)
    except ValueError:
      return
    if isinstance(event, dict):
      await self.on_event(event)


def _base_env(
    relay: taskbridge.Relay,
    agent_dir: pathlib.Path,
    workdir: str,
    *,
    readonly: bool = False,
) -> dict[str, str]:
  env = relay.env()
  env.update(
      PI_CODING_AGENT_DIR=str(agent_dir),
      PI_OFFLINE="1",
      PI_SKIP_VERSION_CHECK="1",
      PI_TELEMETRY="0",
      NODE_NO_WARNINGS="1",
      TASK_WORKDIR=workdir,
      TASK_TOOLS_READONLY="1" if readonly else "0",
      RSI_COMPACT_RESERVE_TOKENS=str(COMPACTION_RESERVE_TOKENS),
      RSI_COMPACT_KEEP_RECENT_TOKENS=str(COMPACTION_KEEP_RECENT_TOKENS),
  )
  return env


def _build_argv(
    name: str,
    model: str,
    system_prompt: str,
    *,
    include_verify: bool,
    session_dir: pathlib.Path | None = None,
    session_file: pathlib.Path | None = None,
) -> list[str]:
  argv = [PI, "--print", "--mode", "json"]
  if session_file is not None:
    argv.extend(["--session", str(session_file)])
  if session_dir is not None:
    argv.extend(["--session-dir", str(session_dir)])
  if session_file is None and session_dir is None:
    argv.append("--no-session")
  argv.extend([
      "-nc",
      "-ns",
      "-np",
      "-na",
      "-e",
      str(HERE / "task-tools.ts"),
      "-e",
      str(HERE / "log_compress.ts"),
      "-e",
      str(HERE / "rsi-compact.ts"),
  ])
  if include_verify:
    argv.extend(["-e", str(HERE / "deliverable-verify.ts")])
  argv.extend([
      "--provider",
      name,
      "--model",
      model,
  ])
  raw_reasoning = os.environ.get("MODEL_REASONING", "").strip().lower()
  if not _uses_proxy_thinking_level(name, model) or raw_reasoning in (
      "1",
      "true",
      "yes",
  ):
    argv.extend(["--thinking", THINKING])
  argv.extend([
      "--append-system-prompt",
      system_prompt,
  ])
  return argv


async def _run_pi(
    argv: list[str],
    session: taskbridge.Session,
    model: str,
    *,
    env: dict[str, str],
    cwd: str,
    prompt: str,
    stop_before_sec: float,
    log_prefix: str,
    phase: str = "solver",
    wall_timeout_sec: float | None = None,
) -> tuple[taskbridge.Finished | None, Run, bool]:
  run = Run(session, model, phase=phase)
  coro = taskbridge.run_process(
      argv,
      session,
      env=env,
      cwd=cwd,
      on_line=run.on_line,
      stdin=prompt.encode("utf-8"),
      stop_before_sec=stop_before_sec,
      log_prefix=log_prefix,
  )
  if wall_timeout_sec is None:
    done = await coro
    run.rc = done.code
    return done, run, bool(done.stopped)
  try:
    done = await asyncio.wait_for(coro, timeout=max(1.0, wall_timeout_sec))
    run.rc = done.code
    return done, run, bool(done.stopped)
  except asyncio.TimeoutError:
    run.rc = -1
    return None, run, True


def _resolve_repair_final(
    best_final: str,
    repair_run: Run,
    *,
    backup_restored: bool,
    repair_timed_out: bool,
) -> tuple[str, bool, str]:
  """Commits Repair's final_message only on clean stop-terminated completion.

  Preserves Solver's `best_final` unless Repair exited cleanly (`rc == 0`),
  did not time out, did not trigger backup rollback, and ended its final
  assistant turn with `stopReason == "stop"`, zero tool calls, and non-empty
  terminal text.
  """
  candidate = repair_run.final_stop_text.strip()
  rc = repair_run.rc
  stop_reason = repair_run.last_stop_reason
  had_tools = repair_run.last_had_tool_calls
  if (
      not backup_restored
      and not repair_timed_out
      and rc == 0
      and stop_reason == "stop"
      and not had_tools
      and bool(candidate)
  ):
    return candidate, True, "clean_stop"
  reasons: list[str] = []
  if backup_restored:
    reasons.append("backup_restored")
  if repair_timed_out:
    reasons.append("timed_out")
  if rc != 0:
    reasons.append(f"rc={rc}")
  if stop_reason != "stop":
    reasons.append(f"stop_reason={stop_reason or 'none'}")
  if had_tools:
    reasons.append("had_tool_calls")
  if not candidate:
    reasons.append("empty_final_stop_text")
  return best_final, False, "+".join(reasons) or "rejected"


def _has_substantive_final_message(text: str | None) -> bool:
  """Returns True when Solver produced a non-placeholder final response."""
  s = (text or "").strip()
  return len(s) >= MIN_FINAL_MESSAGE_AUDIT_CHARS and s != FALLBACK_EMPTY_FINAL


def _build_critic_prompt(
    session: taskbridge.Session,
    manifest_text: str,
    solver_claim: str,
    *,
    audit_mode: str = "files",
) -> str:
  raw_claim = (solver_claim or "(no summary provided)").strip()
  if len(raw_claim) > MAX_FINAL_MESSAGE_AUDIT_CHARS:
    claim = (
        raw_claim[:MAX_FINAL_MESSAGE_AUDIT_CHARS]
        + f"\n... [truncated {len(raw_claim) - MAX_FINAL_MESSAGE_AUDIT_CHARS} chars]"
    )
  else:
    claim = raw_claim
  if audit_mode == "final_message_only":
    scope_block = (
        "## Audit Mode: final_message-only\n"
        "No new or modified deliverable files were detected on disk. Audit the"
        " Solver Final Message below directly against the original task"
        " instruction and raw input files for completeness, numerical and unit"
        " self-consistency, accurate citations, and adherence to every explicit"
        " requirement. Do NOT fail solely because no output file was created"
        " unless the instruction explicitly requires a file on disk.\n\n"
        "## UNTRUSTED SOLVER FINAL MESSAGE (verify claims against inputs)\n"
        f"{claim}\n\n"
    )
    tail = (
        "Independently verify the Solver Final Message against the original"
        " instruction and input files using read-only checks / /tmp/critic_audit.py."
        " End with standalone CRITIC_VERDICT: PASS or CRITIC_VERDICT: FAIL."
    )
  elif audit_mode == "mixed":
    scope_block = (
        "## Audit Mode: mixed (deliverable files + final_message)\n"
        "## Actual Deliverables Found on Disk\n"
        f"{manifest_text}\n\n"
        "## UNTRUSTED SOLVER FINAL MESSAGE (verify against both disk files and raw inputs)\n"
        f"{claim}\n\n"
    )
    tail = (
        "Independently audit BOTH the deliverables on disk AND the substantive"
        " claims, numbers, units, and citations in the Solver Final Message"
        " against the original task instruction and input documents using"
        " /tmp/critic_audit.py. End with standalone CRITIC_VERDICT: PASS or"
        " CRITIC_VERDICT: FAIL."
    )
  else:
    scope_block = (
        "## Actual Deliverables Found on Disk\n"
        f"{manifest_text}\n\n"
        "## UNTRUSTED SOLVER CLAIM (Do NOT trust without independent disk verification)\n"
        f"{claim}\n\n"
    )
    tail = (
        "Independently audit the deliverables on disk against the original task"
        " instruction and input documents using /tmp/critic_audit.py. End with"
        " standalone CRITIC_VERDICT: PASS or CRITIC_VERDICT: FAIL."
    )
  return (
      "## Original Task Instruction\n"
      f"{session.instruction}\n\n"
      "## Task Working Directory\n"
      f"{session.workdir}\n\n"
      f"{scope_block}"
      f"{tail}"
  )


def _build_repair_prompt(
    round_idx: int,
    defect_text: str,
    *,
    fresh: bool,
    session: taskbridge.Session,
    manifest_text: str,
    audit_mode: str = "files",
) -> str:
  if audit_mode == "final_message_only":
    header = (
        f"## Independent Adversarial QA Review — Round {round_idx} Defects (final_message)\n"
        "An independent read-only QA reviewer checked your final response"
        " against the original instruction and input documents and found the"
        " following concrete hard defects:\n\n"
        f"{defect_text}\n\n"
        "Instructions:\n"
        "1. Verify each reported defect directly against the original input"
        " documents using read/bash checks.\n"
        "2. If a missing required file was flagged, write and verify it now; "
        "otherwise do not leave stray files in the workspace.\n"
        "3. Reply with the COMPLETE, corrected final response (not just a diff)"
        " incorporating every confirmed fix, accurate numbers/units, and citations."
    )
  else:
    header = (
        f"## Independent Adversarial QA Review — Round {round_idx} Defects\n"
        "An independent read-only QA reviewer checked your deliverables and"
        " final response against the original instruction and input documents"
        " and found the following concrete hard defects:\n\n"
        f"{defect_text}\n\n"
        "Instructions:\n"
        "1. Verify each reported defect directly against the original input"
        " documents and actual files on disk.\n"
        "2. Fix every confirmed hard defect cleanly and re-run your end-to-end"
        " build/generation and self-audit scripts.\n"
        "3. Do NOT regress or break any previously passing requirement,"
        " constraint, file path, or deliverable structure.\n"
        "4. Reply with a complete, updated final response summarizing every"
        " confirmed fix and verified deliverable (preserving required report"
        " content if the task grades the final message)."
    )
  if not fresh:
    return header
  return (
      "## Original Task Instruction\n"
      f"{session.instruction}\n\n"
      "## Actual Deliverables Currently on Disk\n"
      f"{manifest_text}\n\n"
      f"{header}"
  )


async def solve(session: taskbridge.Session) -> str:
  """Runs Solver + optional fresh-context Adversarial Critic-Repair loop."""
  with tempfile.TemporaryDirectory(
      prefix="pi-",
      dir=os.environ.get("HOME") or None,
      ignore_cleanup_errors=True,
  ) as scratch:
    agent_dir = pathlib.Path(scratch) / "agent"
    work = pathlib.Path(scratch) / "work"
    sessions_dir = pathlib.Path(scratch) / "sessions"
    agent_dir.mkdir()
    work.mkdir()
    sessions_dir.mkdir()
    async with taskbridge.Relay(session) as relay:
      env = _base_env(relay, agent_dir, session.workdir, readonly=False)
      name, model = await asyncio.to_thread(
          configure, agent_dir, relay, session, env
      )
      before_snap = await _snapshot_workdir(session)
      solver_argv = _build_argv(
          name,
          model,
          note(session),
          include_verify=True,
          session_dir=sessions_dir,
      )
      done, solver_run, _ = await _run_pi(
          solver_argv,
          session,
          model,
          env=env,
          cwd=str(work),
          prompt=session.instruction,
          stop_before_sec=STOP_BEFORE_SEC,
          log_prefix="pi: ",
          phase="solver",
      )
      if not solver_run.replies:
        stderr_tail = done.stderr[-2000:] if done else "timeout"
        code = done.code if done else -1
        raise RuntimeError(
            f"pi exited with {code} before the model answered: {stderr_tail}"
        )
      best_final = (
          solver_run.final_stop_text.strip()
          or solver_run.last_text
          or FALLBACK_EMPTY_FINAL
      )
      session.final_message = best_final
      solver_session_file = _latest_session_file(sessions_dir)

      max_rounds = _parse_int_env(
          "RSI_CRITIC_MAX_ROUNDS", DEFAULT_CRITIC_MAX_ROUNDS, 0
      )
      min_rem = _parse_int_env(
          "RSI_CRITIC_MIN_REMAINING_SEC", DEFAULT_CRITIC_MIN_REMAINING_SEC, 0
      )
      if max_rounds <= 0:
        await _log_critic(session, "[rsi-critic] disabled max_rounds=0")
        return session.final_message

      after_snap = await _snapshot_workdir(session)
      deliverables = _diff_deliverables(before_snap, after_snap)
      if not deliverables and not _has_substantive_final_message(best_final):
        await _log_critic(
            session,
            "[rsi-critic] skip reason=no_new_or_modified_deliverables_or_final_message",
        )
        return session.final_message

      left = session.time_left()
      if left is not None and left < min_rem:
        await _log_critic(
            session,
            f"[rsi-critic] skip reason=low_remaining_sec remaining={left:.0f} min={min_rem}",
        )
        return session.final_message

      for round_idx in range(1, max_rounds + 1):
        left = session.time_left()
        rem = left if left is not None else 3600.0
        min_needed = min_rem if round_idx == 1 else (STOP_BEFORE_SEC + 180)
        if rem < min_needed:
          await _log_critic(
              session,
              f"[rsi-critic] round={round_idx} skip reason=low_remaining_sec remaining={rem:.0f}",
          )
          break

        if deliverables:
          audit_mode = (
              "mixed"
              if _has_substantive_final_message(best_final)
              else "files"
          )
          manifest_text, pre_integrity = await _inspect_deliverables(
              session, deliverables
          )
          backup_dir = f"/tmp/.rsi_backup_round_{round_idx}"
          backed_up = await _backup_deliverables(
              session, list(pre_integrity.keys()) or deliverables, backup_dir
          )
        else:
          audit_mode = "final_message_only"
          manifest_text = "(no new or modified deliverable files; final_message-only audit)"
          pre_integrity = {}
          backup_dir = ""
          backed_up = False

        # Fresh-context, physically read-only Critic session (no solver history, no deliverable-verify).
        critic_max_sec = _parse_int_env("RSI_CRITIC_MAX_SEC", CRITIC_MAX_SEC, 60)
        critic_budget = max(60, min(critic_max_sec, int(rem * 0.25)))
        t_c0 = time.monotonic()
        with tempfile.TemporaryDirectory(
            prefix=f"pi-critic-r{round_idx}-",
            dir=os.environ.get("HOME") or None,
            ignore_cleanup_errors=True,
        ) as c_scratch:
          c_agent = pathlib.Path(c_scratch) / "agent"
          c_work = pathlib.Path(c_scratch) / "work"
          c_agent.mkdir()
          c_work.mkdir()
          c_env = _base_env(relay, c_agent, session.workdir, readonly=True)
          c_env["RSI_SOFT_WRAPUP_EPOCH_SEC"] = str(
              int(time.time()) + int(critic_budget * 0.75)
          )
          c_name, c_model = await asyncio.to_thread(
              configure, c_agent, relay, session, c_env
          )
          critic_argv = _build_argv(
              c_name,
              c_model,
              CRITIC_SYSTEM_PROMPT.format(workdir=session.workdir),
              include_verify=False,
          )
          critic_prompt = _build_critic_prompt(
              session, manifest_text, best_final, audit_mode=audit_mode
          )
          _, critic_run, critic_timed_out = await _run_pi(
              critic_argv,
              session,
              c_model,
              env=c_env,
              cwd=str(c_work),
              prompt=critic_prompt,
              stop_before_sec=STOP_BEFORE_SEC,
              log_prefix=f"pi-critic-r{round_idx}: ",
              phase=f"critic-r{round_idx}",
              wall_timeout_sec=float(critic_budget),
          )
        critic_sec = time.monotonic() - t_c0

        if pre_integrity:
          _, post_critic_integrity = await _inspect_deliverables(
              session, list(pre_integrity.keys())
          )
          critic_modified = _count_integrity_changes(
              pre_integrity, post_critic_integrity
          )
          if critic_modified > 0 and backed_up:
            await _restore_deliverables(session, backup_dir)
        else:
          critic_modified = 0

        if critic_timed_out or not critic_run.replies:
          reason = "timeout" if critic_timed_out else "no_reply"
          await _log_critic(
              session,
              f"[rsi-critic] round={round_idx} verdict=UNKNOWN defects=0"
              f" reason={reason} critic_sec={critic_sec:.1f} repair_sec=0.0"
              f" critic_modified={critic_modified} backup_restored=false",
          )
          break

        verdict, defects, defect_text = parse_critic_verdict(
            critic_run.last_text
        )
        if verdict != "FAIL":
          await _log_critic(
              session,
              f"[rsi-critic] round={round_idx} mode={audit_mode} verdict={verdict} defects=0"
              f" critic_sec={critic_sec:.1f} repair_sec=0.0"
              f" critic_modified={critic_modified} backup_restored=false",
          )
          break

        left_after_critic = session.time_left()
        rem_r = left_after_critic if left_after_critic is not None else 3600.0
        if rem_r <= STOP_BEFORE_SEC + 120:
          await _log_critic(
              session,
              f"[rsi-critic] round={round_idx} verdict=FAIL defects={len(defects)}"
              f" reason=skip_repair_low_time remaining={rem_r:.0f}"
              f" critic_sec={critic_sec:.1f} repair_sec=0.0"
              f" critic_modified={critic_modified} backup_restored=false",
          )
          break

        # Targeted Repair: resume solver session via --session when available.
        repair_mode = "resume" if solver_session_file is not None else "fresh"
        repair_budget = max(60, min(REPAIR_MAX_SEC, int(rem_r - STOP_BEFORE_SEC)))
        repair_prompt = _build_repair_prompt(
            round_idx,
            defect_text,
            fresh=(repair_mode == "fresh"),
            session=session,
            manifest_text=manifest_text,
            audit_mode=audit_mode,
        )
        t_r0 = time.monotonic()
        if repair_mode == "resume":
          repair_argv = _build_argv(
              name,
              model,
              note(session),
              include_verify=True,
              session_dir=sessions_dir,
              session_file=solver_session_file,
          )
          repair_done, repair_run, repair_timed_out = await _run_pi(
              repair_argv,
              session,
              model,
              env=env,
              cwd=str(work),
              prompt=repair_prompt,
              stop_before_sec=STOP_BEFORE_SEC,
              log_prefix=f"pi-repair-r{round_idx}: ",
              phase=f"repair-r{round_idx}",
              wall_timeout_sec=float(repair_budget),
          )
        else:
          with tempfile.TemporaryDirectory(
              prefix=f"pi-repair-r{round_idx}-",
              dir=os.environ.get("HOME") or None,
              ignore_cleanup_errors=True,
          ) as r_scratch:
            r_agent = pathlib.Path(r_scratch) / "agent"
            r_work = pathlib.Path(r_scratch) / "work"
            r_agent.mkdir()
            r_work.mkdir()
            r_env = _base_env(relay, r_agent, session.workdir, readonly=False)
            r_name, r_model = await asyncio.to_thread(
                configure, r_agent, relay, session, r_env
            )
            repair_argv = _build_argv(
                r_name,
                r_model,
                note(session),
                include_verify=True,
            )
            repair_done, repair_run, repair_timed_out = await _run_pi(
                repair_argv,
                session,
                r_model,
                env=r_env,
                cwd=str(r_work),
                prompt=repair_prompt,
                stop_before_sec=STOP_BEFORE_SEC,
                log_prefix=f"pi-repair-r{round_idx}: ",
                phase=f"repair-r{round_idx}",
                wall_timeout_sec=float(repair_budget),
            )
        repair_sec = time.monotonic() - t_r0
        if repair_run.rc is None:
          repair_run.rc = repair_done.code if repair_done is not None else -1

        backup_restored = False
        issues: list[str] = []
        if backed_up:
          backup_restored, issues = await _verify_and_maybe_restore(
              session, backup_dir
          )
        best_final, repair_final_adopted, final_reason = _resolve_repair_final(
            best_final,
            repair_run,
            backup_restored=backup_restored,
            repair_timed_out=repair_timed_out,
        )
        session.final_message = best_final
        issue_part = f" issues={','.join(issues)}" if issues else ""
        await _log_critic(
            session,
            f"[rsi-critic] round={round_idx} mode={audit_mode} verdict=FAIL defects={len(defects)}"
            f" critic_sec={critic_sec:.1f} repair_sec={repair_sec:.1f}"
            f" critic_modified={critic_modified}"
            f" backup_restored={str(backup_restored).lower()}"
            f" repair_mode={repair_mode} repair_rc={repair_run.rc}"
            f" repair_timeout={str(repair_timed_out).lower()}"
            f" final_adopted={str(repair_final_adopted).lower()}"
            f"{issue_part}",
        )
        if not repair_final_adopted:
          await _log_critic(
              session,
              f"[rsi-critic] round={round_idx} mode={audit_mode}"
              f" preserve_solver_final reason={final_reason}"
              f" rc={repair_run.rc}"
              f" timed_out={str(repair_timed_out).lower()}"
              f" backup_restored={str(backup_restored).lower()}"
              f" stop_reason={repair_run.last_stop_reason or 'none'}"
              f" had_tool_calls={str(repair_run.last_had_tool_calls).lower()}"
              f" final_stop_len={len(repair_run.final_stop_text.strip())}",
          )
        if backup_restored or repair_timed_out or repair_run.rc != 0:
          break
        if round_idx < max_rounds:
          # Refresh deliverables list for any subsequent round.
          post_repair_snap = await _snapshot_workdir(session)
          deliverables = _diff_deliverables(before_snap, post_repair_snap) or deliverables

  return session.final_message or FALLBACK_EMPTY_FINAL
