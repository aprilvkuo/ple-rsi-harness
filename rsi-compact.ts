/**
 * Ported from para-rsi/rsi-auto (pi_extensions/rsi-compact.ts @ 2a64e9c, PR #410)
 * with dual-container adaptation and zero-probe Auto-Ledger.
 *
 * Key capabilities:
 * - Dynamic watermarks (`resolveWatermarks`) scaled from model `contextWindow`:
 *   large-context models (>= 500k, e.g. 1M Gemini 4) cap at 750k
 *   (maskHigh=562.5k, maskLow=337.5k, softThreshold=600k, hardThreshold=675k),
 *   while smaller models (< 500k) keep the conservative 200k cap (overridable
 *   via `RSI_COMPACT_MAX_WINDOW_TOKENS` / `COMPACT_MAX_WINDOW_TOKENS`).
 * - KV-cache-safe Sticky Observation Masking (`ENABLE_OBS_MASK` default true)
 *   with an 8-turn anti-thrash cooldown (bypassed at `hardThreshold`) and
 *   image LRU eviction disabled by default on >= 500k models (and gated behind
 *   `maskHigh` even if explicitly enabled), protecting the 8 most recent tool
 *   results and latest unmasked read of edited files.
 * - Compaction circuit breaker (default 2 consecutive failures -> 8-turn
 *   cooldown; resets on native_ok or dropping <= maskLow).
 * - Low-cost summarization: passes `thinkingLevel = "off"` to `piNativeCompact`
 *   with a concise <=1200-word summary instruction, honoring
 *   `RSI_COMPACT_RESERVE_TOKENS` (default 40k -> 32k summary budget).
 * - Pure in-memory Auto-Ledger (zero extra Relay calls): tracks modified files,
 *   last 15 command summaries (cmd/exitCode/error signature), unique error
 *   signatures, and which doc files (`NOTES.md`/`FALSIFIED.md`) actually exist
 *   (written/edited or successfully read in-session). Only reads those docs via
 *   Relay when tracked — 0 wasted `read_file` probes otherwise.
 */
import * as crypto from "node:crypto";
import * as http from "node:http";
import * as path from "node:path";
import { uuidv7 } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext, FileOperations, ProjectedSessionEntry } from "@earendil-works/pi-coding-agent";
import { DEFAULT_COMPACTION_SETTINGS, buildSessionProjection, compact as piNativeCompact, convertToLlm, estimateTokens, serializeConversation } from "@earendil-works/pi-coding-agent";

type CompactionPreparation = Parameters<typeof piNativeCompact>[0];
export interface Watermarks { contextWindow: number; effectiveWindow: number; softThreshold: number; hardThreshold: number; maskHigh: number; maskLow: number; }
export interface ImageMaskConfig { keepRecentImages: number; maxImageAgeTurns: number; isLargeContext: boolean; }
export interface BoundedSnapshot { text: string; bytes: number; ledgerBytes: number; relayReads: number; files: string[]; truncated: boolean; workDir: string; }
interface ToolCallMeta { name: string; filePath?: string; }
export interface ObsMaskState {
  stickyMaskedKeys: Set<string>;
  stickyMaskedImageKeys: Set<string>;
  lastAppliedSavedTokens: number;
  usageReflectedSavedTokens: number;
  lastContextAssistantCount: number;
  lastObsMaskAssistantTurn?: number;
  totalMaskedEvents: number;
  totalMaskedImages: number;
  totalImageKbSaved: number;
  lastMaskedCount: number;
  lastMaskedImageCount: number;
  lastImageKbSaved: number;
}
type LooseMsg = { role?: string; content?: unknown; toolName?: unknown; toolCallId?: unknown; isError?: unknown; details?: unknown; nestedCalls?: { calls?: unknown } };
type CompactFailClass = "" | "auth_unavailable" | "auth_lookup_error" | "native_compact_error";

interface RelayReadResponse { ok?: boolean; error?: string; truncated?: boolean; size?: number; content_b64?: string; }
interface CommandRecord { cmd: string; exitCode: number | null; failed: boolean; errSig: string; }

const FORBIDDEN_SEGMENTS = new Set(["judge_only", ".pi"]);
const TRACKED_DOC_BASENAMES = new Set(["NOTES.md", "FALSIFIED.md"]);
const MAX_SNAPSHOT_BYTES = 10 * 1024;
const MAX_LEDGER_BYTES = 4 * 1024;
const MAX_RAW_READ_BYTES = 64 * 1024;
const MAX_RECENT_COMMANDS = 15;
const MAX_MODIFIED_FILES = 60;
const MAX_BASH_MODIFIED_PER_CALL = 8;
const MAX_BASH_CMD_CAPTURE_CHARS = 2000;
const MAX_BASH_LEDGER_BYTES = 500;
const MAX_READ_IMAGES = 80;
const MAX_ERROR_SIGS = 12;
const DEFAULT_CONTEXT_WINDOW = 200_000, DEFAULT_MAX_WINDOW_TOKENS = 200_000, MIN_CONTEXT_WINDOW = 8_192;
const LARGE_CONTEXT_WINDOW_THRESHOLD = 500_000, LARGE_CONTEXT_MAX_WINDOW_TOKENS = 750_000;
const DEFAULT_RESERVE_TOKENS = 40_000, DEFAULT_KEEP_RECENT_TOKENS = 20_000;
const DEFAULT_CB_MAX_FAILURES = 2, DEFAULT_CB_COOLDOWN_TURNS = 8;
const DEFAULT_OBS_MASK_KEEP_RECENT = 8, MIN_OBS_MASK_CHARS = 800, OBS_MASK_PREFIX = "[obs_masked ";
const MIN_TURNS_BETWEEN_OBS_MASKS = 8;
const DEFAULT_OBS_MASK_KEEP_RECENT_IMAGES = 3, DEFAULT_OBS_MASK_MAX_IMAGE_AGE_TURNS = 12, OBS_IMAGE_MASK_PREFIX = "[obs_image_masked ";
const SOFT_WRAPUP_NOTICE =
  "\n[time_budget_notice: 75% of audit budget elapsed — stop heavy scripts now, summarize verified defects found so far, and immediately emit your final CRITIC_VERDICT: PASS or FAIL.]";
const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"]);
const RELAY_TIMEOUT_MS = 2500;
const SNAPSHOT_HEADER = "## Preserved Run State (Auto-Ledger + On-Demand Docs, <= 10 KiB)";
const CONCISE_SUMMARY_DIRECTIVE =
  "Keep the summary concise (<=1200 words), preserving exact file paths, verified numeric results, current deliverable status, and failed attempts.";

const normPathProp = (obj: unknown): string | undefined => {
  const p = obj && typeof obj === "object" && typeof (obj as Record<string, unknown>).path === "string" ? String((obj as Record<string, unknown>).path).trim() : "";
  return p ? path.posix.normalize(p) : undefined;
};
const parseIntEnv = (name: string, fallback: number, minVal: number): number => {
  const raw = process.env[name]?.trim() ?? "";
  if (!raw) return fallback;
  const n = Number(raw);
  return Number.isFinite(n) && Math.floor(n) >= minVal ? Math.floor(n) : fallback;
};
const isObsMaskEnabled = (): boolean => {
  const s = process.env.ENABLE_OBS_MASK?.trim().toLowerCase();
  return !s || (s !== "0" && s !== "false" && s !== "off");
};
export function resolveImageMaskConfig(contextWindow: number): ImageMaskConfig {
  const isLargeContext = contextWindow >= LARGE_CONTEXT_WINDOW_THRESHOLD;
  return {
    keepRecentImages: parseIntEnv(
      "RSI_OBS_MASK_KEEP_RECENT_IMAGES",
      isLargeContext ? -1 : DEFAULT_OBS_MASK_KEEP_RECENT_IMAGES,
      -1,
    ),
    maxImageAgeTurns: parseIntEnv(
      "RSI_OBS_MASK_MAX_IMAGE_AGE_TURNS",
      isLargeContext ? -1 : DEFAULT_OBS_MASK_MAX_IMAGE_AGE_TURNS,
      -1,
    ),
    isLargeContext,
  };
}
const getObsMaskCooldownTurns = (): number => parseIntEnv("RSI_OBS_MASK_COOLDOWN_TURNS", MIN_TURNS_BETWEEN_OBS_MASKS, 0);
const getSoftWrapupEpochSec = (): number | null => {
  const raw = process.env.RSI_SOFT_WRAPUP_EPOCH_SEC?.trim() ?? "";
  if (!raw) return null;
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? n : null;
};
const isImageBlock = (b: unknown): b is { type: "image"; data?: unknown; mimeType?: unknown } =>
  Boolean(b && typeof b === "object" && (b as { type?: unknown }).type === "image");
const hasImageBlock = (content: unknown): boolean => Array.isArray(content) && content.some(isImageBlock);
const isImagePath = (p: string): boolean => IMAGE_EXTS.has(path.posix.extname(p).toLowerCase());
const imageBlockApproxKb = (b: { data?: unknown }): number =>
  typeof b.data === "string" && b.data.length > 0 ? Math.max(1, Math.round(Buffer.byteLength(b.data, "utf8") / 1024)) : 1;
const getRelayUrl = (): string => (process.env.TASK_RELAY_URL ?? process.env.TASKBRIDGE_URL ?? "").trim().replace(/\/$/, "");
const getTaskWorkdir = (): string => (process.env.TASK_WORKDIR ?? "/").trim() || "/";

function sliceUtf8(text: string, maxBytes: number, fromTail = false): string {
  if (maxBytes <= 0) return "";
  const buf = Buffer.from(text, "utf8");
  if (buf.length <= maxBytes) return text;
  if (!fromTail) {
    let end = maxBytes;
    while (end > 0 && (buf[end] & 0xc0) === 0x80) end--;
    return buf.subarray(0, end).toString("utf8");
  }
  let start = buf.length - maxBytes;
  while (start < buf.length && (buf[start] & 0xc0) === 0x80) start++;
  return buf.subarray(start).toString("utf8");
}

function fitHeadTail(text: string, maxBytes: number, headRatio: number): { text: string; truncated: boolean } {
  const total = Buffer.byteLength(text, "utf8");
  if (total <= maxBytes) return { text, truncated: false };
  const marker = `\n...[truncated ${Math.max(1, total - maxBytes)} bytes]...\n`;
  const avail = Math.max(0, maxBytes - Buffer.byteLength(marker, "utf8"));
  if (avail <= 32) return { text: sliceUtf8(text, maxBytes), truncated: true };
  const head = Math.floor(avail * headRatio);
  return { text: `${sliceUtf8(text, head)}${marker}${sliceUtf8(text, Math.max(0, avail - head), true)}`, truncated: true };
}

export function scrubSecrets(text: string): string {
  return text
    .replace(/\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/gi, "Bearer [REDACTED]")
    .replace(/\b(sk-[A-Za-z0-9_-]{12,}|ya29\.[A-Za-z0-9._-]{12,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{12,})/g, "[REDACTED]")
    .replace(/\b(KAGGLE_KEY|MODEL_API_KEY|API_KEY|AUTH_TOKEN|ACCESS_TOKEN|HF_TOKEN)\s*[:=]\s*[^\s,\x27\x22;]+/gi, "$1=[REDACTED]");
}

function isSafeAbsPath(p: string): boolean {
  if (!p || p.includes("\0") || !path.posix.isAbsolute(p)) return false;
  const segs = p.split("/").filter(Boolean);
  return !segs.some((s) => s === ".." || FORBIDDEN_SEGMENTS.has(s));
}

export function extractPrimaryWorkdir(prompt: string): string | null {
  if (!prompt) return null;
  const m = prompt.match(/You are working in\s+[`"']?(\/[^\s`"'),;]+)[`"']?/i);
  if (!m?.[1]) return null;
  const cand = path.posix.normalize(m[1]).replace(/\/+$/, "") || "/";
  return isSafeAbsPath(cand) ? cand : null;
}

function extractResultText(content: unknown): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b): b is { type: "text"; text: string } => Boolean(b && (b as { type?: unknown }).type === "text" && typeof (b as { text?: unknown }).text === "string"))
    .map((b) => b.text)
    .join("\n");
}

function firstErrorLine(text: string): string {
  if (!text) return "";
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const hit =
    lines.find((l) => /(?:Traceback|ModuleNotFoundError|FileNotFoundError|ImportError|SyntaxError|ValueError|TypeError|KeyError|RuntimeError|AssertionError|MemoryError|Error:|Exception:|OOM|Killed|Permission denied|No such file|Command exited with code)/i.test(l)) ??
    lines[lines.length - 1] ??
    "";
  return scrubSecrets(hit).replace(/\s+/g, " ").slice(0, 120);
}

const IGNORED_BASH_PATH_PREFIXES = ["/dev/", "/proc/", "/sys/", "/etc/", "/usr/", "/bin/", "/sbin/", "/lib/", "/lib64/", "/tmp/pi-", "/tmp/critic_audit"];
const BASH_OUTPUT_VERB_RE = /\b(?:wrote|written|saved|created|generated|exported|updated|output(?:ted)?)\b[^\n]{0,40}?([/~A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z][A-Za-z0-9]{0,7})/gi;

function cleanBashCandidatePath(raw: string, workdir: string): string | null {
  let s = raw.trim().replace(/^[`'"(]+|[`'".,;:!?)]+$/g, "");
  if (!s || s.length > 240) return null;
  if (s.startsWith("-") || s.includes("$") || s.includes("*") || s.includes("?") || s.includes("://") || s.includes("\0")) return null;
  if (/^\d+$/.test(s) || /^&\d+$/.test(s) || /^\d+(?:\.\d+)+$/.test(s)) return null;
  if (!/[/.]/.test(s)) return null;
  const resolved = path.posix.isAbsolute(s)
    ? path.posix.normalize(s)
    : path.posix.normalize(path.posix.join(workdir || "/", s));
  if (!isSafeAbsPath(resolved)) return null;
  if (IGNORED_BASH_PATH_PREFIXES.some((p) => resolved === p.replace(/\/$/, "") || resolved.startsWith(p))) return null;
  return resolved;
}

/**
 * Conservatively extracts file paths created or updated by a successful bash/exec
 * command and its concise output text. Bounded to <= 8 paths per call.
 */
export function extractBashModifiedPaths(cmdRaw: string, outputText: string, workdir = "/"): string[] {
  const found: string[] = [];
  const seen = new Set<string>();
  const add = (cand: string | undefined) => {
    if (!cand || found.length >= MAX_BASH_MODIFIED_PER_CALL) return;
    const norm = cleanBashCandidatePath(cand, workdir);
    if (norm && !seen.has(norm)) {
      seen.add(norm);
      found.push(norm);
    }
  };
  const cmd = (cmdRaw || "").slice(0, MAX_BASH_CMD_CAPTURE_CHARS);
  if (cmd) {
    // 1. Shell output redirections (skip >&2, 2>&1, /dev/null)
    const redirRe = /(?:^|[\s;|&(])(?:\d?>>?)\s*(?!&)(["']?)([^\s"'|;&><]+)\1/g;
    let m: RegExpExecArray | null;
    while ((m = redirRe.exec(cmd)) !== null) add(m[2]);
    // 2. tee [-a] <file>
    const teeRe = /\btee\s+(?:-a\s+)?(["']?)([^\s"'|;&><]+)\1/g;
    while ((m = teeRe.exec(cmd)) !== null) add(m[2]);
    // 3. touch <file>
    const touchRe = /\btouch\s+(?:-[A-Za-z]+\s+)*(["']?)([^\s"'|;&><]+)\1/g;
    while ((m = touchRe.exec(cmd)) !== null) add(m[2]);
    // 4. cp/mv <src...> <dst> within simple segments
    for (const seg of cmd.split(/[;\n&|]+/)) {
      const cpMv = seg.trim().match(/^(?:cp|mv)\s+(?:-[A-Za-z-]+\s+)*(.+)$/);
      if (cpMv?.[1]) {
        const toks = cpMv[1].trim().split(/\s+/);
        if (toks.length >= 2) add(toks[toks.length - 1]);
      }
      // 5. Explicit -o / --output / --out <path>
      const outFlagRe = /(?:--output|--out|-o)(?:=|\s+)(["']?)([^\s"'|;&><]+)\1/g;
      while ((m = outFlagRe.exec(seg)) !== null) add(m[2]);
    }
  }
  if (outputText && found.length < MAX_BASH_MODIFIED_PER_CALL) {
    const tail = outputText.length > 4000 ? outputText.slice(-4000) : outputText;
    BASH_OUTPUT_VERB_RE.lastIndex = 0;
    let om: RegExpExecArray | null;
    while ((om = BASH_OUTPUT_VERB_RE.exec(tail)) !== null) {
      add(om[1]);
      if (found.length >= MAX_BASH_MODIFIED_PER_CALL) break;
    }
  }
  return found;
}

function extractExitCode(details: unknown, structured: unknown, text: string, isError: boolean): number | null {
  for (const src of [details, structured]) {
    if (src && typeof src === "object") {
      const code = (src as Record<string, unknown>).exitCode ?? (src as Record<string, unknown>).exit_code;
      if (typeof code === "number" && Number.isFinite(code)) return Math.trunc(code);
    }
  }
  const m = text.match(/Command exited with code\s+(-?\d+)/i);
  if (m?.[1]) return Number(m[1]);
  return isError ? 1 : 0;
}

/**
 * Pure in-memory structured execution ledger maintained solely from tool events.
 * Zero Relay calls; survives compaction by injecting <= 4 KiB into the snapshot.
 */
export class AutoLedger {
  private pendingCalls = new Map<string, { name: string; filePath?: string; cmd?: string; cmdFull?: string }>();
  private modifiedFiles: string[] = [];
  private modifiedSet = new Set<string>();
  private bashModifiedFiles: string[] = [];
  private bashModifiedSet = new Set<string>();
  private workdir = "/";

  setWorkdir(wd: string): void {
    if (wd && path.posix.isAbsolute(wd)) this.workdir = path.posix.normalize(wd);
  }

  private recordBashModified(rawPath: string): void {
    this.recordModified(rawPath);
    const clean = path.posix.normalize(rawPath.trim());
    if (!clean || this.bashModifiedSet.has(clean)) return;
    this.bashModifiedSet.add(clean);
    this.bashModifiedFiles.push(clean);
    if (this.bashModifiedFiles.length > 20) {
      const dropped = this.bashModifiedFiles.shift();
      if (dropped) this.bashModifiedSet.delete(dropped);
    }
  }
  private readImages: string[] = [];
  private readImagesSet = new Set<string>();
  private trackedDocs = new Set<string>();
  private recentCommands: CommandRecord[] = [];
  private errorSigs = new Map<string, number>();

  private recordModified(rawPath: string): void {
    const clean = path.posix.normalize(rawPath.trim());
    if (!clean) return;
    if (!this.modifiedSet.has(clean)) {
      this.modifiedSet.add(clean);
      this.modifiedFiles.push(clean);
      if (this.modifiedFiles.length > MAX_MODIFIED_FILES) {
        const dropped = this.modifiedFiles.shift();
        if (dropped) this.modifiedSet.delete(dropped);
      }
    }
    const base = path.posix.basename(clean);
    if (TRACKED_DOC_BASENAMES.has(base)) {
      this.trackedDocs.add(clean);
    }
  }

  private recordReadImage(rawPath: string): void {
    const clean = path.posix.normalize(rawPath.trim());
    if (!clean || this.readImagesSet.has(clean)) return;
    this.readImagesSet.add(clean);
    this.readImages.push(clean);
    if (this.readImages.length > MAX_READ_IMAGES) {
      const dropped = this.readImages.shift();
      if (dropped) this.readImagesSet.delete(dropped);
    }
  }

  private recordErrorSig(sigRaw: string): void {
    const sig = sigRaw.replace(/\b\d+\b/g, "#").slice(0, 100).trim();
    if (!sig) return;
    const count = (this.errorSigs.get(sig) ?? 0) + 1;
    this.errorSigs.delete(sig);
    this.errorSigs.set(sig, count);
    while (this.errorSigs.size > MAX_ERROR_SIGS) {
      const oldest = this.errorSigs.keys().next().value;
      if (oldest === undefined) break;
      this.errorSigs.delete(oldest);
    }
  }

  onToolStart(toolCallId: string, toolName: string, args: unknown): void {
    const filePath = normPathProp(args);
    const cmdRaw = args && typeof args === "object" && typeof (args as Record<string, unknown>).command === "string"
      ? String((args as Record<string, unknown>).command)
      : undefined;
    const cmdFull = cmdRaw ? cmdRaw.slice(0, MAX_BASH_CMD_CAPTURE_CHARS) : undefined;
    const cmd = cmdRaw ? scrubSecrets(cmdRaw).replace(/\s+/g, " ").trim().slice(0, 100) : undefined;
    if (toolCallId) {
      this.pendingCalls.set(toolCallId, { name: toolName, filePath, cmd, cmdFull });
      if (this.pendingCalls.size > 128) {
        const oldest = this.pendingCalls.keys().next().value;
        if (oldest !== undefined) this.pendingCalls.delete(oldest);
      }
    }
    if ((toolName === "write" || toolName === "edit") && filePath) {
      this.recordModified(filePath);
    }
  }

  onToolResult(
    toolCallId: string,
    toolName: string,
    input: unknown,
    content: unknown,
    details: unknown,
    structuredContent: unknown,
    isError: boolean,
  ): void {
    const pending = toolCallId ? this.pendingCalls.get(toolCallId) : undefined;
    if (toolCallId) this.pendingCalls.delete(toolCallId);
    const name = toolName || pending?.name || "";
    const filePath = pending?.filePath ?? normPathProp(input);
    const text = extractResultText(content);

    if ((name === "write" || name === "edit") && !isError && filePath) {
      this.recordModified(filePath);
    } else if (name === "read" && !isError && filePath) {
      const base = path.posix.basename(filePath);
      if (TRACKED_DOC_BASENAMES.has(base)) {
        this.trackedDocs.add(path.posix.normalize(filePath));
      }
      if (isImagePath(filePath) || hasImageBlock(content)) {
        this.recordReadImage(filePath);
      }
    } else if (name === "bash" || name === "exec") {
      const inputCmd = input && typeof input === "object" && typeof (input as Record<string, unknown>).command === "string"
        ? String((input as Record<string, unknown>).command)
        : "";
      const cmdFull = pending?.cmdFull ?? inputCmd.slice(0, MAX_BASH_CMD_CAPTURE_CHARS);
      const cmdRaw = pending?.cmd ?? (inputCmd
        ? scrubSecrets(inputCmd).replace(/\s+/g, " ").trim().slice(0, 100)
        : "");
      const exitCode = extractExitCode(details, structuredContent, text, isError);
      const failed = isError || (exitCode !== null && exitCode !== 0);
      const errSig = failed ? firstErrorLine(text) : "";
      if (errSig) this.recordErrorSig(errSig);
      if (!failed && (cmdFull || text)) {
        for (const p of extractBashModifiedPaths(cmdFull, text, this.workdir)) {
          this.recordBashModified(p);
        }
      }
      if (cmdRaw || failed) {
        this.recentCommands.push({ cmd: cmdRaw || "(cmd)", exitCode, failed, errSig });
        if (this.recentCommands.length > MAX_RECENT_COMMANDS) {
          this.recentCommands.shift();
        }
      }
    } else if (isError) {
      const errSig = firstErrorLine(text);
      if (errSig) this.recordErrorSig(`${name}: ${errSig}`);
    }
  }

  getTrackedDocPaths(defaultWorkdir: string): string[] {
    const out: string[] = [];
    const seen = new Set<string>();
    for (const p of this.trackedDocs) {
      const abs = path.posix.isAbsolute(p) ? path.posix.normalize(p) : path.posix.normalize(path.posix.join(defaultWorkdir || "/", p));
      if (isSafeAbsPath(abs) && !seen.has(abs)) {
        seen.add(abs);
        out.push(abs);
      }
    }
    return out;
  }

  hasAnyData(): boolean {
    return this.modifiedFiles.length > 0 || this.readImages.length > 0 || this.recentCommands.length > 0 || this.errorSigs.size > 0;
  }

  format(maxBytes = MAX_LEDGER_BYTES): { text: string; bytes: number; truncated: boolean } {
    if (!this.hasAnyData()) return { text: "", bytes: 0, truncated: false };
    const lines: string[] = ["### Auto-Ledger (in-memory session state)"];
    if (this.modifiedFiles.length > 0) {
      lines.push(`Modified files (${this.modifiedFiles.length}):`);
      for (const f of this.modifiedFiles.slice(-30)) lines.push(`- ${scrubSecrets(f)}`);
    }
    if (this.bashModifiedFiles.length > 0) {
      const bLines: string[] = [];
      let bBytes = 0;
      for (const f of this.bashModifiedFiles.slice(-15)) {
        const line = `- ${scrubSecrets(f)}`;
        const addBytes = Buffer.byteLength(line, "utf8") + 1;
        if (bBytes + addBytes > MAX_BASH_LEDGER_BYTES) break;
        bLines.push(line);
        bBytes += addBytes;
      }
      if (bLines.length > 0) {
        lines.push(`Bash-created/updated hints (${this.bashModifiedFiles.length}, bounded):`);
        lines.push(...bLines);
      }
    }
    if (this.readImages.length > 0) {
      lines.push(`Read images (${this.readImages.length}, avoid re-reading unless re-checking):`);
      for (const f of this.readImages.slice(-40)) lines.push(`- ${scrubSecrets(f)}`);
    }
    if (this.recentCommands.length > 0) {
      lines.push(`Recent commands (last ${this.recentCommands.length}):`);
      for (const c of this.recentCommands) {
        const status = c.exitCode !== null ? `exit=${c.exitCode}` : c.failed ? "fail" : "ok";
        lines.push(`- [${status}] ${c.cmd}${c.errSig ? ` | err: ${c.errSig}` : ""}`);
      }
    }
    if (this.errorSigs.size > 0) {
      lines.push("Error signatures:");
      for (const [sig, cnt] of Array.from(this.errorSigs.entries()).reverse()) {
        lines.push(`- (${cnt}x) ${sig}`);
      }
    }
    const raw = scrubSecrets(lines.join("\n"));
    const fitted = fitHeadTail(raw, maxBytes, 0.5);
    return { text: fitted.text, bytes: Buffer.byteLength(fitted.text, "utf8"), truncated: fitted.truncated };
  }

  hydrateFromSessionEntries(entries: readonly unknown[]): { scannedMessages: number; modifiedCount: number; imageCount: number } {
    const callMetaById = new Map<string, { name: string; filePath?: string; cmdFull?: string }>();
    let scannedMessages = 0;
    for (const rawEntry of entries) {
      if (!rawEntry || typeof rawEntry !== "object") continue;
      const e = rawEntry as { type?: unknown; message?: unknown; role?: unknown; content?: unknown; toolCallId?: unknown; toolName?: unknown; details?: unknown; isError?: unknown };
      const msg = (e.type === "message" && e.message && typeof e.message === "object")
        ? (e.message as { role?: unknown; content?: unknown; toolCallId?: unknown; toolName?: unknown; details?: unknown; isError?: unknown })
        : e;
      if (msg.role === "assistant") {
        scannedMessages += 1;
        if (Array.isArray(msg.content)) {
          for (const b of msg.content) {
            const tc = b as { type?: unknown; id?: unknown; name?: unknown; arguments?: unknown } | null;
            if (tc?.type !== "toolCall") continue;
            const name = typeof tc.name === "string" ? tc.name : "";
            const filePath = normPathProp(tc.arguments);
            const cmdFull = (name === "bash" || name === "exec") && tc.arguments && typeof tc.arguments === "object" && typeof (tc.arguments as Record<string, unknown>).command === "string"
              ? String((tc.arguments as Record<string, unknown>).command).slice(0, MAX_BASH_CMD_CAPTURE_CHARS)
              : undefined;
            if (typeof tc.id === "string" && tc.id) {
              callMetaById.set(tc.id, { name, filePath, cmdFull });
            }
            if ((name === "write" || name === "edit") && filePath) {
              this.recordModified(filePath);
            } else if (name === "read" && filePath) {
              const base = path.posix.basename(filePath);
              if (TRACKED_DOC_BASENAMES.has(base)) {
                this.trackedDocs.add(path.posix.normalize(filePath));
              }
              if (isImagePath(filePath)) {
                this.recordReadImage(filePath);
              }
            }
          }
        }
      } else if (msg.role === "toolResult") {
        scannedMessages += 1;
        const cid = typeof msg.toolCallId === "string" ? msg.toolCallId : "";
        const meta = cid ? callMetaById.get(cid) : undefined;
        const name = typeof msg.toolName === "string" && msg.toolName ? msg.toolName : (meta?.name ?? "");
        const filePath = meta?.filePath ?? normPathProp(msg.details);
        if (name === "read" && !msg.isError && filePath && (isImagePath(filePath) || hasImageBlock(msg.content))) {
          this.recordReadImage(filePath);
        } else if ((name === "bash" || name === "exec") && !msg.isError) {
          const outText = extractResultText(msg.content);
          const exitCode = extractExitCode(msg.details, undefined, outText, Boolean(msg.isError));
          if (exitCode === null || exitCode === 0) {
            for (const p of extractBashModifiedPaths(meta?.cmdFull ?? "", outText, this.workdir)) {
              this.recordBashModified(p);
            }
          }
        }
      }
    }
    return { scannedMessages, modifiedCount: this.modifiedFiles.length, imageCount: this.readImages.length };
  }

  reset(): void {
    this.pendingCalls.clear();
    this.modifiedFiles = [];
    this.modifiedSet.clear();
    this.bashModifiedFiles = [];
    this.bashModifiedSet.clear();
    if (process.env.TASK_WORKDIR && path.posix.isAbsolute(process.env.TASK_WORKDIR)) this.workdir = path.posix.normalize(process.env.TASK_WORKDIR);
    this.readImages = [];
    this.readImagesSet.clear();
    this.trackedDocs.clear();
    this.recentCommands = [];
    this.errorSigs.clear();
  }
}

export async function readTaskFileViaRelay(
  relayUrl: string,
  absPath: string,
  timeoutMs = RELAY_TIMEOUT_MS,
): Promise<{ text: string; truncatedRaw: boolean } | null> {
  if (!relayUrl || !isSafeAbsPath(absPath)) return null;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (val: { text: string; truncatedRaw: boolean } | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(val);
    };
    let url: URL;
    try {
      url = new URL(`${relayUrl.replace(/\/$/, "")}/read_file`);
    } catch {
      finish(null);
      return;
    }
    const body = Buffer.from(JSON.stringify({ path: absPath }));
    const req = http.request(
      {
        hostname: url.hostname,
        port: url.port,
        path: url.pathname,
        method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": body.length },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          try {
            if (res.statusCode !== 200) { finish(null); return; }
            const out = JSON.parse(Buffer.concat(chunks).toString("utf-8") || "{}") as RelayReadResponse;
            if (out.ok === false || typeof out.content_b64 !== "string") { finish(null); return; }
            const buf = Buffer.from(out.content_b64, "base64");
            if (buf.length === 0) { finish({ text: "", truncatedRaw: false }); return; }
            if (buf.length <= MAX_RAW_READ_BYTES) {
              finish({ text: scrubSecrets(buf.toString("utf8")), truncatedRaw: Boolean(out.truncated) });
              return;
            }
            const hLen = 8192, tLen = MAX_RAW_READ_BYTES - hLen;
            const head = buf.subarray(0, hLen).toString("utf8");
            const tail = buf.subarray(Math.max(0, buf.length - tLen)).toString("utf8");
            const omitted = Math.max(0, buf.length - hLen - tLen);
            finish({ text: scrubSecrets(`${head}\n...[truncated ${omitted} raw bytes]...\n${tail}`), truncatedRaw: true });
          } catch {
            finish(null);
          }
        });
      },
    );
    const timer = setTimeout(() => { req.destroy(); finish(null); }, timeoutMs);
    req.on("error", () => finish(null));
    req.write(body);
    req.end();
  });
}

export async function buildBoundedDiskSnapshotAsync(
  relayUrl: string,
  primaryWorkdir: string | null,
  ledger: AutoLedger,
): Promise<BoundedSnapshot> {
  const workDir = primaryWorkdir ?? getTaskWorkdir();
  const sections: string[] = [], files: string[] = [];
  let truncated = false;
  let relayReads = 0;

  const ledgerSnap = ledger.format(MAX_LEDGER_BYTES);
  if (ledgerSnap.text) {
    sections.push(ledgerSnap.text);
    files.push("auto-ledger");
    if (ledgerSnap.truncated) truncated = true;
  }

  // Zero-probe guarantee: only call Relay for doc files explicitly tracked by AutoLedger.
  const trackedDocs = relayUrl ? ledger.getTrackedDocPaths(workDir) : [];
  if (trackedDocs.length > 0) {
    const reads = await Promise.all(
      trackedDocs.slice(0, 4).map(async (absPath) => {
        relayReads += 1;
        const data = await readTaskFileViaRelay(relayUrl, absPath);
        return data && data.text.trim() ? { absPath, data } : null;
      }),
    );
    for (const hit of reads) {
      if (!hit) continue;
      const base = path.posix.basename(hit.absPath);
      const limit = base === "NOTES.md" ? 3600 : 2200;
      const ratio = base === "NOTES.md" ? 0.35 : 0.2;
      const f = fitHeadTail(hit.data.text.trim(), limit, ratio);
      if (!f.text.trim()) continue;
      sections.push(`### ${base} (${hit.absPath})\n${f.text}`);
      files.push(base);
      if (hit.data.truncatedRaw || f.truncated) truncated = true;
    }
  }

  if (!sections.length) {
    return { text: "", bytes: 0, ledgerBytes: 0, relayReads, files: [], truncated: false, workDir };
  }
  let assembled = `${SNAPSHOT_HEADER}\n\n${sections.join("\n\n")}`;
  if (Buffer.byteLength(assembled, "utf8") > MAX_SNAPSHOT_BYTES) {
    truncated = true;
    const notice = "\n...[bounded snapshot capped at 10 KiB]...";
    assembled = `${sliceUtf8(assembled, MAX_SNAPSHOT_BYTES - Buffer.byteLength(notice, "utf8"))}${notice}`;
  }
  return {
    text: assembled,
    bytes: Buffer.byteLength(assembled, "utf8"),
    ledgerBytes: ledgerSnap.bytes,
    relayReads,
    files,
    truncated,
    workDir,
  };
}

function stripPriorSnapshot(prev: string | undefined): string {
  if (!prev || !prev.startsWith("## Preserved Run State")) return prev || "";
  for (const sep of ["\n\n## Summarized Conversation\n", "\n\n## Compaction Fallback Note\n"]) {
    const idx = prev.indexOf(sep);
    if (idx !== -1) return prev.slice(idx + 2).trim();
  }
  return "";
}

function parseSoftCompactOverride(): number | null {
  const s = process.env.RSI_SOFT_COMPACT_TOKENS?.trim().toLowerCase();
  if (!s) return null;
  if (s === "0" || s === "false" || s === "off" || s === "disabled") return 0;
  const n = Number(s);
  return Number.isFinite(n) ? (n <= 0 ? 0 : Math.floor(n)) : null;
}

function resolveMaxWindowOverride(): number | null {
  for (const name of ["RSI_COMPACT_MAX_WINDOW_TOKENS", "COMPACT_MAX_WINDOW_TOKENS"]) {
    const raw = process.env[name]?.trim() ?? "";
    if (!raw) continue;
    const n = Number(raw);
    if (Number.isFinite(n) && Math.floor(n) >= MIN_CONTEXT_WINDOW) return Math.floor(n);
  }
  return null;
}

export function resolveWatermarks(ctx: ExtensionContext | undefined, usageWindow?: unknown): Watermarks {
  let ctxWin: unknown;
  try { ctxWin = typeof ctx?.getContextUsage === "function" ? ctx.getContextUsage()?.contextWindow : undefined; } catch {}
  const picked = [usageWindow, ctxWin, ctx?.model?.contextWindow].find(
    (c): c is number => typeof c === "number" && Number.isFinite(c) && Math.floor(c) >= MIN_CONTEXT_WINDOW,
  );
  const contextWindow = picked ? Math.floor(picked) : DEFAULT_CONTEXT_WINDOW;
  const defaultMaxWin = contextWindow >= LARGE_CONTEXT_WINDOW_THRESHOLD
    ? LARGE_CONTEXT_MAX_WINDOW_TOKENS
    : DEFAULT_MAX_WINDOW_TOKENS;
  const maxWin = resolveMaxWindowOverride() ?? defaultMaxWin;
  const effectiveWindow = Math.min(contextWindow, maxWin);
  const realMaskHigh = Math.floor(effectiveWindow * 0.75);
  const realMaskLow = Math.floor(effectiveWindow * 0.45);
  const realSoft = Math.floor(effectiveWindow * 0.8);
  const realHard = Math.floor(effectiveWindow * 0.9);
  const override = parseSoftCompactOverride();
  if (override !== null && override > 0) {
    const ovHigh = Math.max(1, Math.min(override - 1, Math.floor(override * 0.94)));
    const ovLow = Math.max(1, Math.min(ovHigh - 1, Math.floor(override * 0.56)));
    const maskHigh = Math.min(realMaskHigh, ovHigh);
    const maskLow = Math.max(1, Math.min(maskHigh - 1, Math.min(realMaskLow, ovLow)));
    const hardThreshold = Math.min(realHard, Math.max(override + 1, Math.floor(override * 1.125)));
    return { contextWindow, effectiveWindow, softThreshold: override, hardThreshold, maskHigh, maskLow };
  }
  return {
    contextWindow,
    effectiveWindow,
    softThreshold: override === 0 ? 0 : realSoft,
    hardThreshold: realHard,
    maskHigh: realMaskHigh,
    maskLow: realMaskLow,
  };
}

const serializeSafe = (msgs: readonly unknown[]): string =>
  !Array.isArray(msgs) || !msgs.length
    ? ""
    : (() => {
        try { return serializeConversation(convertToLlm(msgs as Parameters<typeof convertToLlm>[0])); } catch { return ""; }
      })();

const emitAudit = (pi: ExtensionAPI, data: Record<string, unknown>) => {
  try { (pi as unknown as { appendEntry?: (t: string, d?: unknown) => void }).appendEntry?.("rsi_compact_audit", data); } catch {}
};

const emitStatusAudit = (
  pi: ExtensionAPI,
  status: string,
  trigger: string,
  reason: string,
  tokensBefore = 0,
  isSplitTurn = false,
  cid = uuidv7(),
) =>
  emitAudit(pi, {
    correlation_id: cid,
    status,
    trigger,
    is_split_turn: isSplitTurn,
    tokens_before: tokensBefore,
    snapshot_bytes: 0,
    snapshot_truncated: false,
    snapshot_files: [],
    reason: scrubSecrets(reason).slice(0, 240),
    duration_ms: 0,
  });

function addFileOp(ops: FileOperations, name: unknown, args: unknown): void {
  const p = args && typeof args === "object" && typeof (args as Record<string, unknown>).path === "string" ? String((args as Record<string, unknown>).path) : "";
  if (p) {
    if (name === "read") ops.read.add(p);
    else if (name === "write") ops.written.add(p);
    else if (name === "edit") ops.edited.add(p);
  }
}

function computeFileLists(ops: FileOperations | undefined): { readFiles: string[]; modifiedFiles: string[] } {
  const modified = new Set<string>([...(ops?.edited ?? []), ...(ops?.written ?? [])]);
  return { readFiles: [...(ops?.read ?? [])].filter((f) => !modified.has(f)).sort(), modifiedFiles: [...modified].sort() };
}

function mergePriorFileDetails(ops: FileOperations, details: unknown): void {
  if (!details || typeof details !== "object") return;
  const d = details as { readFiles?: unknown; modifiedFiles?: unknown };
  if (Array.isArray(d.readFiles)) for (const f of d.readFiles) if (typeof f === "string") ops.read.add(f);
  if (Array.isArray(d.modifiedFiles)) for (const f of d.modifiedFiles) if (typeof f === "string") ops.edited.add(f);
}

function collectFileOps(msgs: readonly unknown[], prevDetails: unknown): FileOperations {
  const ops: FileOperations = { read: new Set<string>(), written: new Set<string>(), edited: new Set<string>() };
  mergePriorFileDetails(ops, prevDetails);
  for (const m of msgs) {
    const msg = m as LooseMsg | null;
    if (msg?.role === "toolResult") {
      if (Array.isArray(msg.nestedCalls?.calls)) {
        for (const c of msg.nestedCalls.calls) addFileOp(ops, (c as { name?: unknown } | null)?.name, (c as { arguments?: unknown } | null)?.arguments);
      }
    } else if (msg?.role === "assistant" && Array.isArray(msg.content)) {
      for (const b of msg.content) {
        const tc = b as { type?: string; name?: unknown; arguments?: unknown } | null;
        if (tc?.type === "toolCall") addFileOp(ops, tc.name, tc.arguments);
      }
    }
  }
  return ops;
}

function extractMsgText(msg: unknown): string {
  const c = (msg as LooseMsg | null)?.content;
  if (typeof c === "string") return c;
  return Array.isArray(c)
    ? c
        .filter((b): b is { type: "text"; text: string } => Boolean(b && (b as { type?: unknown }).type === "text" && typeof (b as { text?: unknown }).text === "string"))
        .map((b) => b.text)
        .join("\n")
    : "";
}

function safeMsgTokens(msg: unknown): number {
  try {
    const n = estimateTokens(msg as Parameters<typeof estimateTokens>[0]);
    if (typeof n === "number" && Number.isFinite(n) && n >= 0) return n;
  } catch {}
  return Math.ceil(extractMsgText(msg).length / 4);
}

const fastTextHash = (s: string): string => crypto.createHash("sha256").update(s).digest("base64url").slice(0, 16);

function makeStickyKey(msg: LooseMsg, rawText: string): string {
  const tool = typeof msg.toolName === "string" ? msg.toolName.trim() : "";
  const cid = typeof msg.toolCallId === "string" ? msg.toolCallId.trim() : "";
  const fp = `${tool}:${rawText.length}:${fastTextHash(rawText)}`;
  return cid ? `id:${cid}:${fp}` : `fp:${fp}`;
}

function buildMaskedContent(content: unknown, placeholder: string): unknown {
  if (!Array.isArray(content)) return [{ type: "text" as const, text: placeholder }];
  const out: unknown[] = [];
  let inserted = false;
  for (const b of content) {
    const isText = b && typeof b === "object" && (b as { type?: unknown }).type === "text" && typeof (b as { text?: unknown }).text === "string";
    if (isText) {
      const txt = (b as { text: string }).text;
      // Preserve image-mask placeholders when masking surrounding text blocks.
      if (txt.startsWith(OBS_IMAGE_MASK_PREFIX)) {
        out.push(b);
      } else if (!inserted) {
        out.push({ type: "text" as const, text: placeholder });
        inserted = true;
      }
    } else {
      out.push(b);
    }
  }
  if (!inserted) out.push({ type: "text" as const, text: placeholder });
  return out;
}

function buildObsPlaceholder(msg: LooseMsg, rawText: string, callMeta: ToolCallMeta | undefined): string {
  const tool = typeof msg.toolName === "string" && msg.toolName.trim() ? msg.toolName.trim() : "tool";
  const ptr = callMeta?.filePath ? ` path=${callMeta.filePath}` : "";
  let errPart = "";
  if (msg.isError === true) {
    const chosen = firstErrorLine(rawText);
    if (chosen) errPart = ` err=${JSON.stringify(chosen)}`;
  }
  return `${OBS_MASK_PREFIX}tool=${tool} chars=${rawText.length}${ptr}${errPart} (omitted from earlier turn)]`;
}

function makeImageStickyKey(msg: LooseMsg, imgIdx: number): string {
  const cid = typeof msg.toolCallId === "string" ? msg.toolCallId.trim() : "";
  const content = Array.isArray(msg.content) ? msg.content : [];
  let lenSum = 0;
  let sample = "";
  for (const b of content) {
    if (isImageBlock(b) && typeof b.data === "string") {
      lenSum += b.data.length;
      if (sample.length < 64) sample += b.data.slice(0, 32);
    }
  }
  const fp = `${lenSum}:${fastTextHash(sample || String(imgIdx))}`;
  return cid ? `img:${cid}:${fp}` : `img:${imgIdx}:${fp}`;
}

function maskImageBlocks(
  msg: LooseMsg,
  filePath: string | undefined,
): { msg: LooseMsg; count: number; kbSaved: number } | null {
  if (!Array.isArray(msg.content)) return null;
  let count = 0;
  let kbSaved = 0;
  const nextContent: unknown[] = [];
  const safePath = filePath || "unknown";
  for (const b of msg.content) {
    if (isImageBlock(b)) {
      const mime = typeof b.mimeType === "string" && b.mimeType.trim() ? b.mimeType.trim() : "image/unknown";
      const kb = imageBlockApproxKb(b);
      nextContent.push({
        type: "text" as const,
        text: `${OBS_IMAGE_MASK_PREFIX}path=${safePath} mime=${mime} approx_kb=${kb} (omitted from earlier turn)]`,
      });
      count += 1;
      kbSaved += kb;
    } else {
      nextContent.push(b);
    }
  }
  if (count === 0) return null;
  return { msg: { ...msg, content: nextContent }, count, kbSaved };
}

export function maskContextMessages(
  messages: readonly unknown[],
  ctx: ExtensionContext | undefined,
  obsState: ObsMaskState,
): { messages: Parameters<typeof convertToLlm>[0] } | undefined {
  if (!isObsMaskEnabled() || !Array.isArray(messages) || !messages.length) return undefined;
  let usage: { tokens?: unknown; contextWindow?: unknown } | undefined;
  try { usage = typeof ctx?.getContextUsage === "function" ? ctx.getContextUsage() : undefined; } catch {}
  const { contextWindow, maskHigh, maskLow, hardThreshold } = resolveWatermarks(ctx, usage?.contextWindow);
  const keepRecent = parseIntEnv("RSI_OBS_MASK_KEEP_RECENT", DEFAULT_OBS_MASK_KEEP_RECENT, 0);
  const { keepRecentImages, maxImageAgeTurns, isLargeContext } = resolveImageMaskConfig(contextWindow);
  const obsMaskCooldown = getObsMaskCooldownTurns();
  const callMetaById = new Map<string, ToolCallMeta>();
  const editedFiles = new Set<string>();
  const latestUnmaskedReadByPath = new Map<string, number>();
  const toolResultIdxs: number[] = [];
  const imageToolResultIdxs: number[] = [];
  const keyByIdx = new Map<number, string>();
  const imgKeyByIdx = new Map<number, string>();
  const imgAssistantPosByIdx = new Map<number, number>();
  const textByIdx = new Map<number, string>();
  const presentKeys = new Set<string>();
  const presentImgKeys = new Set<string>();
  let assistantCount = 0;

  for (let i = 0; i < messages.length; i++) {
    const m = messages[i] as LooseMsg | null;
    if (m?.role === "assistant") {
      assistantCount += 1;
      if (Array.isArray(m.content)) {
        for (const b of m.content) {
          const tc = b as { type?: string; id?: unknown; name?: unknown; arguments?: unknown } | null;
          if (tc?.type !== "toolCall") continue;
          const name = typeof tc.name === "string" ? tc.name : "", filePath = normPathProp(tc.arguments);
          if (typeof tc.id === "string" && tc.id) callMetaById.set(tc.id, { name, filePath });
          if ((name === "write" || name === "edit") && filePath) editedFiles.add(filePath);
        }
      }
    } else if (m?.role === "toolResult") {
      toolResultIdxs.push(i);
      const rawText = extractMsgText(m), key = makeStickyKey(m, rawText);
      textByIdx.set(i, rawText); keyByIdx.set(i, key); presentKeys.add(key);
      if (hasImageBlock(m.content)) {
        const imgKey = makeImageStickyKey(m, imageToolResultIdxs.length);
        imageToolResultIdxs.push(i);
        imgKeyByIdx.set(i, imgKey);
        imgAssistantPosByIdx.set(i, assistantCount);
        presentImgKeys.add(imgKey);
      }
      if (m.toolName === "read" && !obsState.stickyMaskedKeys.has(key)) {
        const cid = typeof m.toolCallId === "string" ? m.toolCallId : "";
        const fp = callMetaById.get(cid)?.filePath ?? normPathProp(m.details);
        if (fp) latestUnmaskedReadByPath.set(fp, i);
      }
    }
  }
  for (const k of obsState.stickyMaskedKeys) if (!presentKeys.has(k)) obsState.stickyMaskedKeys.delete(k);
  for (const k of obsState.stickyMaskedImageKeys) if (!presentImgKeys.has(k)) obsState.stickyMaskedImageKeys.delete(k);

  const protectedIdxs = new Set<number>(toolResultIdxs.slice(Math.max(0, toolResultIdxs.length - keepRecent)));
  for (const f of editedFiles) {
    const idx = latestUnmaskedReadByPath.get(f);
    if (idx !== undefined) protectedIdxs.add(idx);
  }
  const protectedImgIdxs = new Set<number>(
    keepRecentImages < 0
      ? imageToolResultIdxs
      : imageToolResultIdxs.slice(Math.max(0, imageToolResultIdxs.length - keepRecentImages)),
  );

  const out: unknown[] = messages.slice();
  let rawVisibleTokens = 0, stickyVisibleTokens = 0;
  let maskedTextCount = 0, maskedImageMsgCount = 0, activeImageBlocksMasked = 0, activeImageKbSaved = 0;
  let newlyMaskedImages = 0, newlyImageKbSaved = 0;

  const rawTokByIdx = new Array<number>(messages.length);
  for (let i = 0; i < messages.length; i++) {
    const rawTok = safeMsgTokens(messages[i]);
    rawTokByIdx[i] = rawTok;
    rawVisibleTokens += rawTok;
  }
  const currentTokByIdx = rawTokByIdx.slice();

  const applyImageMaskAt = (i: number, imgKey: string | undefined, wasSticky: boolean): number => {
    const m = out[i] as LooseMsg;
    const cid = typeof m.toolCallId === "string" ? m.toolCallId.trim() : "";
    const fp = callMetaById.get(cid)?.filePath ?? normPathProp(m.details);
    const hit = maskImageBlocks(m, fp);
    if (!hit) return 0;
    const prevTok = currentTokByIdx[i];
    const nextTok = safeMsgTokens(hit.msg);
    const saved = Math.max(0, prevTok - nextTok);
    out[i] = hit.msg;
    currentTokByIdx[i] = nextTok;
    maskedImageMsgCount += 1;
    activeImageBlocksMasked += hit.count;
    activeImageKbSaved += hit.kbSaved;
    if (imgKey && !wasSticky) {
      obsState.stickyMaskedImageKeys.add(imgKey);
      newlyMaskedImages += hit.count;
      newlyImageKbSaved += hit.kbSaved;
    }
    return saved;
  };

  // Phase 1a: Re-apply sticky image masks (and run unconditional image LRU only on <500k models).
  const imageMaskConfigured = keepRecentImages >= 0 || maxImageAgeTurns > 0;
  for (const i of imageToolResultIdxs) {
    const imgKey = imgKeyByIdx.get(i);
    const wasSticky = Boolean(imgKey && obsState.stickyMaskedImageKeys.has(imgKey));
    if (wasSticky) {
      applyImageMaskAt(i, imgKey, true);
      continue;
    }
    if (!isLargeContext && imageMaskConfigured) {
      const imgPos = imgAssistantPosByIdx.get(i) ?? assistantCount;
      const isAged = maxImageAgeTurns > 0 && assistantCount - imgPos >= maxImageAgeTurns;
      const isBeyondLru = keepRecentImages >= 0 && !protectedImgIdxs.has(i);
      if (isAged || isBeyondLru) applyImageMaskAt(i, imgKey, false);
    }
  }

  const buildMaskFor = (i: number, ignoreProtection: boolean): { msg: unknown; key: string; saved: number } | null => {
    const baseMsg = out[i] as LooseMsg | null;
    if (baseMsg?.role !== "toolResult" || (!ignoreProtection && protectedIdxs.has(i))) return null;
    const rawText = textByIdx.get(i) ?? "";
    if (rawText.length < MIN_OBS_MASK_CHARS || rawText.startsWith(OBS_MASK_PREFIX) || rawText.startsWith(OBS_IMAGE_MASK_PREFIX)) return null;
    const key = keyByIdx.get(i) ?? makeStickyKey(messages[i] as LooseMsg, rawText);
    const cid = typeof baseMsg.toolCallId === "string" ? baseMsg.toolCallId.trim() : "";
    const placeholder = buildObsPlaceholder(baseMsg, rawText, callMetaById.get(cid));
    if (placeholder.length >= rawText.length) return null;
    const masked = { ...baseMsg, content: buildMaskedContent(baseMsg.content, placeholder) };
    const saved = currentTokByIdx[i] - safeMsgTokens(masked);
    return saved > 0 ? { msg: masked, key, saved } : null;
  };

  // Phase 2: Sticky text masking (re-apply previously masked text blocks).
  for (let i = 0; i < messages.length; i++) {
    const key = keyByIdx.get(i);
    if (key && obsState.stickyMaskedKeys.has(key)) {
      const hit = buildMaskFor(i, true);
      if (hit) {
        out[i] = hit.msg;
        currentTokByIdx[i] = Math.max(0, currentTokByIdx[i] - hit.saved);
        maskedTextCount += 1;
      }
    }
    stickyVisibleTokens += currentTokByIdx[i];
  }

  const stickySavedTokens = Math.max(0, rawVisibleTokens - stickyVisibleTokens);
  if (obsState.lastContextAssistantCount >= 0 && assistantCount > obsState.lastContextAssistantCount) {
    obsState.usageReflectedSavedTokens = Math.min(obsState.lastAppliedSavedTokens, stickySavedTokens);
  } else {
    obsState.usageReflectedSavedTokens = Math.min(obsState.usageReflectedSavedTokens, stickySavedTokens);
  }
  const usageTokens = typeof usage?.tokens === "number" && Number.isFinite(usage.tokens) && usage.tokens > 0 ? usage.tokens : 0;
  const expectedSeenVisible = Math.max(0, rawVisibleTokens - obsState.usageReflectedSavedTokens);
  const systemOverhead = usageTokens > 0 ? Math.max(0, usageTokens - expectedSeenVisible) : 0;
  let currentTotalTokens = stickyVisibleTokens + systemOverhead;
  let newlyMasked = 0;

  const rawLastMaskTurn = typeof obsState.lastObsMaskAssistantTurn === "number" ? obsState.lastObsMaskAssistantTurn : -1;
  const lastMaskTurn = rawLastMaskTurn >= 0 && rawLastMaskTurn <= assistantCount ? rawLastMaskTurn : -1;
  const inObsMaskCooldown =
    obsMaskCooldown > 0 && lastMaskTurn >= 0 && assistantCount - lastMaskTurn < obsMaskCooldown;
  const allowHighWatermarkMask =
    currentTotalTokens >= maskHigh && (!inObsMaskCooldown || currentTotalTokens >= hardThreshold);

  // Phase 1b: On >=500k models, even explicitly enabled image masking is gated behind maskHigh (+ cooldown).
  if (isLargeContext && imageMaskConfigured && allowHighWatermarkMask) {
    for (const i of imageToolResultIdxs) {
      const imgKey = imgKeyByIdx.get(i);
      if (imgKey && obsState.stickyMaskedImageKeys.has(imgKey)) continue;
      const imgPos = imgAssistantPosByIdx.get(i) ?? assistantCount;
      const isAged = maxImageAgeTurns > 0 && assistantCount - imgPos >= maxImageAgeTurns;
      const isBeyondLru = keepRecentImages >= 0 && !protectedImgIdxs.has(i);
      if (!isAged && !isBeyondLru) continue;
      const saved = applyImageMaskAt(i, imgKey, false);
      if (saved > 0) {
        stickyVisibleTokens = Math.max(0, stickyVisibleTokens - saved);
        currentTotalTokens = Math.max(0, currentTotalTokens - saved);
      }
    }
  }

  // Phase 3: New text masking when total context crosses maskHigh (respecting turn cooldown below hardThreshold).
  if (allowHighWatermarkMask && currentTotalTokens >= maskHigh) {
    for (const i of toolResultIdxs) {
      if (currentTotalTokens <= maskLow) break;
      const key = keyByIdx.get(i);
      if (key && obsState.stickyMaskedKeys.has(key)) continue;
      const hit = buildMaskFor(i, false);
      if (!hit) continue;
      obsState.stickyMaskedKeys.add(hit.key);
      out[i] = hit.msg;
      currentTokByIdx[i] = Math.max(0, currentTokByIdx[i] - hit.saved);
      maskedTextCount += 1;
      newlyMasked += 1;
      stickyVisibleTokens = Math.max(0, stickyVisibleTokens - hit.saved);
      currentTotalTokens = Math.max(0, currentTotalTokens - hit.saved);
    }
  }
  if (newlyMasked > 0 || (isLargeContext && newlyMaskedImages > 0)) {
    obsState.lastObsMaskAssistantTurn = assistantCount;
  }
  obsState.lastAppliedSavedTokens = Math.max(0, rawVisibleTokens - stickyVisibleTokens);
  obsState.lastContextAssistantCount = assistantCount;
  obsState.lastMaskedCount = maskedTextCount;
  obsState.lastMaskedImageCount = maskedImageMsgCount;
  obsState.lastImageKbSaved = activeImageKbSaved;
  if (newlyMasked > 0 || newlyMaskedImages > 0) {
    obsState.totalMaskedEvents += newlyMasked;
    obsState.totalMaskedImages += newlyMaskedImages;
    obsState.totalImageKbSaved += newlyImageKbSaved;
    console.error(
      `[rsi-compact] obs_masked newly_masked_count=${newlyMasked} active=${maskedTextCount} epoch_saved_tokens=${Math.round(obsState.lastAppliedSavedTokens)} images_masked_count=${newlyMaskedImages} active_images_masked=${activeImageBlocksMasked} image_kb_saved=${Math.round(newlyImageKbSaved)} epoch_image_kb_saved=${Math.round(activeImageKbSaved)} maskHigh=${maskHigh} maskLow=${maskLow}`,
    );
  }
  const changed = maskedTextCount > 0 || maskedImageMsgCount > 0;
  return changed ? { messages: out as Parameters<typeof convertToLlm>[0] } : undefined;
}

function resolveCompactionSettings() {
  return {
    enabled: DEFAULT_COMPACTION_SETTINGS.enabled,
    reserveTokens: parseIntEnv("RSI_COMPACT_RESERVE_TOKENS", DEFAULT_RESERVE_TOKENS, 4096),
    keepRecentTokens: parseIntEnv("RSI_COMPACT_KEEP_RECENT_TOKENS", DEFAULT_KEEP_RECENT_TOKENS, 1024),
  };
}

function buildSoftPreparation(projected: readonly ProjectedSessionEntry[], tokensBefore: number, threshold: number): CompactionPreparation | null {
  if (!projected.length || projected[projected.length - 1]?.sourceEntry?.type === "compaction") return null;
  const prevIdx = projected.findIndex((e) => e.sourceEntry?.type === "compaction" && Array.isArray(e.messages) && e.messages.length > 0);
  const prevEntry = prevIdx >= 0 ? (projected[prevIdx].sourceEntry as { summary?: string; details?: unknown }) : undefined;
  const start = prevIdx >= 0 ? prevIdx + 1 : 0, end = projected.length;
  const settings = resolveCompactionSettings();
  const keepRecent = Math.min(settings.keepRecentTokens, Math.max(1024, Math.floor(threshold * 0.25)));
  const isCutMsg = (m: unknown) => { const r = (m as { role?: string } | null)?.role; return r === "user" || r === "assistant" || r === "custom" || r === "branchSummary"; };
  const isTurnStart = (e: ProjectedSessionEntry) =>
    e.sourceEntry?.type !== "compaction" && e.messages.some((m) => { const r = (m as { role?: string } | null)?.role; return r === "user" || r === "custom" || r === "branchSummary"; });
  const cuts: number[] = [];
  for (let i = start; i < end; i++) if (projected[i].sourceEntry?.type !== "compaction" && projected[i].messages.some(isCutMsg)) cuts.push(i);
  if (!cuts.length) return null;
  let acc = 0, cutIdx = cuts[0];
  for (let i = end - 1; i >= start; i--) {
    const t = projected[i].messages.reduce((s, m) => s + estimateTokens(m), 0);
    if (!t) continue;
    acc += t;
    if (acc >= keepRecent) { cutIdx = cuts.find((c) => c >= i) ?? cuts[cuts.length - 1]; break; }
  }
  const firstKeptEntryId = projected[cutIdx]?.sourceEntry?.id;
  if (!firstKeptEntryId) return null;
  let isSplitTurn = false, turnStart = -1;
  if (!isTurnStart(projected[cutIdx])) for (let i = cutIdx - 1; i >= start; i--) if (isTurnStart(projected[i])) { isSplitTurn = true; turnStart = i; break; }
  const extract = (a: number, b: number) =>
    projected.slice(a, b).flatMap((e) => (e.sourceEntry?.type === "compaction" ? [] : e.messages.filter((m) => (m as { role?: string } | null)?.role !== "system")));
  const messagesToSummarize = extract(start, isSplitTurn ? turnStart : cutIdx);
  const turnPrefixMessages = isSplitTurn ? extract(turnStart, cutIdx) : [];
  if (!messagesToSummarize.length && !turnPrefixMessages.length) return null;
  const fileOps = collectFileOps([...messagesToSummarize, ...turnPrefixMessages], prevEntry?.details);
  return { firstKeptEntryId, messagesToSummarize, turnPrefixMessages, isSplitTurn, tokensBefore, previousSummary: prevEntry?.summary, fileOps, settings };
}

export default function (pi: ExtensionAPI) {
  let sessionGen = 0, compactInFlight = false, lastCompactionCycleAudited = false, lastSoftCompactTurn = -1, lastSoftCompactEntryId = "";
  let consecutiveCompactFailures = 0, sessionTurnSeq = 0, cbCooldownUntilTurn = 0, cbTripped = false;
  let primaryWorkdir: string | null = null;
  let ledgerHydrated = false;
  let softWrapupNoticeEmitted = false;
  let configLogged = false;
  const ledger = new AutoLedger();
  if (process.env.TASK_WORKDIR) ledger.setWorkdir(process.env.TASK_WORKDIR);
  const maybeLogConfig = (ctx: ExtensionContext | undefined, usageWindow?: unknown) => {
    if (configLogged) return;
    let ctxWin: unknown;
    try { ctxWin = typeof ctx?.getContextUsage === "function" ? ctx.getContextUsage()?.contextWindow : undefined; } catch {}
    const hasWin = [usageWindow, ctxWin, ctx?.model?.contextWindow].some(
      (c): c is number => typeof c === "number" && Number.isFinite(c) && Math.floor(c) >= MIN_CONTEXT_WINDOW,
    );
    if (!hasWin) return;
    configLogged = true;
    const wm = resolveWatermarks(ctx, usageWindow);
    const imgCfg = resolveImageMaskConfig(wm.contextWindow);
    console.error(
      `[rsi-compact] config contextWindow=${wm.contextWindow} effectiveWindow=${wm.effectiveWindow} maskHigh=${wm.maskHigh} maskLow=${wm.maskLow} softThreshold=${wm.softThreshold} hardThreshold=${wm.hardThreshold} keepRecentImages=${imgCfg.keepRecentImages} maxImageAgeTurns=${imgCfg.maxImageAgeTurns} obsMaskCooldown=${getObsMaskCooldownTurns()}`,
    );
  };
  const maybeHydrateLedger = (ctx: ExtensionContext | undefined, trigger: string) => {
    if (ledgerHydrated) return;
    try {
      const entries = ctx?.sessionManager?.getEntries?.();
      if (!Array.isArray(entries) || entries.length === 0) return;
      const stats = ledger.hydrateFromSessionEntries(entries);
      if (stats.scannedMessages > 0) {
        ledgerHydrated = true;
        if (stats.modifiedCount > 0 || stats.imageCount > 0) {
          console.error(
            `[rsi-compact] ledger_hydrated trigger=${trigger} entries=${entries.length} modified=${stats.modifiedCount} images=${stats.imageCount}`,
          );
        }
      }
    } catch {}
  };
  const obsState: ObsMaskState = {
    stickyMaskedKeys: new Set<string>(),
    stickyMaskedImageKeys: new Set<string>(),
    lastAppliedSavedTokens: 0,
    usageReflectedSavedTokens: 0,
    lastContextAssistantCount: -1,
    lastObsMaskAssistantTurn: -1,
    totalMaskedEvents: 0,
    totalMaskedImages: 0,
    totalImageKbSaved: 0,
    lastMaskedCount: 0,
    lastMaskedImageCount: 0,
    lastImageKbSaved: 0,
  };

  const resetObsMaskState = () => {
    obsState.stickyMaskedKeys.clear();
    obsState.stickyMaskedImageKeys.clear();
    obsState.lastAppliedSavedTokens = 0;
    obsState.usageReflectedSavedTokens = 0;
    obsState.lastContextAssistantCount = -1;
    obsState.lastObsMaskAssistantTurn = -1;
    obsState.lastMaskedCount = 0;
    obsState.lastMaskedImageCount = 0;
    obsState.lastImageKbSaved = 0;
  };
  const resetCircuitBreaker = (emitRecovered = false, trigger = "reset") => {
    const wasTripped = cbTripped;
    consecutiveCompactFailures = 0;
    cbCooldownUntilTurn = 0;
    cbTripped = false;
    if (emitRecovered && wasTripped) {
      console.error(`[rsi-compact] cb_recovered trigger=${trigger}`);
      emitStatusAudit(pi, "cb_recovered", trigger, "native_compact_recovered");
    }
  };
  const resetSessionState = () => {
    sessionGen += 1;
    compactInFlight = false;
    lastCompactionCycleAudited = false;
    lastSoftCompactTurn = -1;
    lastSoftCompactEntryId = "";
    sessionTurnSeq = 0;
    primaryWorkdir = null;
    ledgerHydrated = false;
    softWrapupNoticeEmitted = false;
    configLogged = false;
    ledger.reset();
    resetObsMaskState();
    resetCircuitBreaker(false, "session_reset");
  };

  async function runWrappedCompaction(
    preparation: CompactionPreparation,
    ctx: ExtensionContext,
    customInstructions: string | undefined,
    signal: AbortSignal | undefined,
    trigger: string,
  ) {
    const gen = sessionGen, startedAt = Date.now(), cid = uuidv7();
    const tokensBefore = typeof preparation?.tokensBefore === "number" ? preparation.tokensBefore : 0;
    const isSplitTurn = Boolean(preparation?.isSplitTurn);
    if (compactInFlight) {
      emitStatusAudit(pi, "reentrant_skipped", trigger, "recursion_guard", tokensBefore, isSplitTurn, cid);
      return undefined;
    }
    compactInFlight = true;
    lastCompactionCycleAudited = false;
    let auditEmitted = false, status = "fallback_native", reason = "uninitialized";
    let snapshot: BoundedSnapshot = {
      text: "",
      bytes: 0,
      ledgerBytes: 0,
      relayReads: 0,
      files: [],
      truncated: false,
      workDir: primaryWorkdir ?? getTaskWorkdir(),
    };
    const finalize = () => {
      const rec = {
        correlation_id: cid,
        status,
        trigger,
        is_split_turn: isSplitTurn,
        tokens_before: tokensBefore,
        snapshot_bytes: snapshot.bytes,
        ledger_bytes: snapshot.ledgerBytes,
        relay_reads: snapshot.relayReads,
        obs_masked: obsState.totalMaskedEvents,
        cb_tripped: cbTripped,
        snapshot_truncated: snapshot.truncated,
        snapshot_files: snapshot.files,
        reason: scrubSecrets(reason).slice(0, 240),
        duration_ms: Math.max(0, Date.now() - startedAt),
      };
      if (!auditEmitted) {
        auditEmitted = true;
        if (gen === sessionGen) { lastCompactionCycleAudited = true; emitAudit(pi, rec); }
      }
      return rec;
    };
    try {
      snapshot = await buildBoundedDiskSnapshotAsync(getRelayUrl(), primaryWorkdir, ledger);
      if (gen !== sessionGen) { status = "aborted"; reason = "session_changed"; return undefined; }
      if (signal?.aborted) { status = "aborted"; reason = "signal_aborted"; return undefined; }
      const msgs = Array.isArray(preparation?.messagesToSummarize) ? preparation.messagesToSummarize : [];
      const prefixMsgs = Array.isArray(preparation?.turnPrefixMessages) ? preparation.turnPrefixMessages : [];
      const firstKeptEntryId = typeof preparation?.firstKeptEntryId === "string" ? preparation.firstKeptEntryId : "";
      const cleanPrev = stripPriorSnapshot(preparation?.previousSummary);
      const effectiveOps: FileOperations = {
        read: new Set(preparation?.fileOps?.read ?? []),
        written: new Set(preparation?.fileOps?.written ?? []),
        edited: new Set(preparation?.fileOps?.edited ?? []),
      };
      if (trigger !== "soft_threshold" && typeof ctx?.sessionManager?.getBranch === "function") {
        const br = ctx.sessionManager.getBranch();
        for (let i = br.length - 1; i >= 0; i--) {
          if (br[i]?.type === "compaction") { mergePriorFileDetails(effectiveOps, (br[i] as { details?: unknown }).details); break; }
        }
      }
      const settings = resolveCompactionSettings();
      const effectiveSettings = {
        enabled: settings.enabled,
        reserveTokens: Math.max(settings.reserveTokens, preparation?.settings?.reserveTokens ?? 0),
        keepRecentTokens: preparation?.settings?.keepRecentTokens ?? settings.keepRecentTokens,
      };
      const cleanPrep: CompactionPreparation = {
        ...preparation,
        previousSummary: cleanPrev || undefined,
        fileOps: effectiveOps,
        settings: effectiveSettings,
      };
      const mergedInstructions = customInstructions?.trim()
        ? `${customInstructions.trim()}\n${CONCISE_SUMMARY_DIRECTIVE}`
        : CONCISE_SUMMARY_DIRECTIVE;

      let failClass: CompactFailClass = "", failReason = "native_model_unavailable";
      let auth: { ok?: boolean; apiKey?: string; headers?: Record<string, string>; env?: Record<string, string>; error?: string } | undefined;
      const model = ctx?.model;
      if (model && ctx?.modelRegistry?.getApiKeyAndHeaders) {
        try {
          auth = (await ctx.modelRegistry.getApiKeyAndHeaders(model)) as typeof auth;
          if (gen !== sessionGen) { status = "aborted"; reason = "session_changed"; return undefined; }
          if (signal?.aborted) { status = "aborted"; reason = "signal_aborted"; return undefined; }
          if (!auth?.ok) { failClass = "auth_unavailable"; failReason = `auth_unavailable: ${auth?.error || "no_credentials"}`; }
        } catch (err) {
          if (gen !== sessionGen) { status = "aborted"; reason = "session_changed"; return undefined; }
          if (signal?.aborted) { status = "aborted"; reason = "signal_aborted"; return undefined; }
          failClass = "auth_lookup_error";
          failReason = `auth_lookup_error: ${err instanceof Error ? err.message : String(err)}`;
        }
      }
      if (auth?.ok && model) {
        try {
          // Disable thinking for compaction summaries to avoid wasting summary token budget.
          const nativeRes = await piNativeCompact(
            cleanPrep,
            model,
            auth.apiKey,
            auth.headers,
            mergedInstructions,
            signal,
            "off",
            undefined,
            auth.env,
          );
          if (gen !== sessionGen) { status = "aborted"; reason = "session_changed"; return undefined; }
          if (signal?.aborted) { status = "aborted"; reason = "signal_aborted"; return undefined; }
          const summary = snapshot.text ? `${snapshot.text}\n\n## Summarized Conversation\n${nativeRes.summary}` : nativeRes.summary;
          status = "native_ok";
          reason = "ok";
          resetObsMaskState();
          const audit = finalize();
          const base = nativeRes.details && typeof nativeRes.details === "object" ? (nativeRes.details as Record<string, unknown>) : {};
          resetCircuitBreaker(true, trigger);
          console.error(
            `[rsi-compact] compact trigger=${trigger} status=${status} tokens_before=${Math.round(tokensBefore)} split=${isSplitTurn} obs_masked=${obsState.totalMaskedEvents} ledger_bytes=${snapshot.ledgerBytes} relay_reads=${snapshot.relayReads} files=${snapshot.files.join(",") || "none"} snapshot_bytes=${snapshot.bytes} cb_tripped=${cbTripped}`,
          );
          return { compaction: { ...nativeRes, summary, details: { ...base, rsiCompactAudit: audit } } };
        } catch (err) {
          if (gen !== sessionGen) { status = "aborted"; reason = "session_changed"; return undefined; }
          if (signal?.aborted) { status = "aborted"; reason = "signal_aborted"; return undefined; }
          failClass = "native_compact_error";
          failReason = `native_compact_error: ${err instanceof Error ? err.message : String(err)}`;
        }
      }
      if (gen !== sessionGen) { status = "aborted"; reason = "session_changed"; return undefined; }
      if (failClass) {
        consecutiveCompactFailures += 1;
        const maxFailures = parseIntEnv("RSI_COMPACT_CB_MAX_FAILURES", DEFAULT_CB_MAX_FAILURES, 1);
        const cooldownTurns = parseIntEnv("RSI_COMPACT_CB_COOLDOWN_TURNS", DEFAULT_CB_COOLDOWN_TURNS, 0);
        if (consecutiveCompactFailures >= maxFailures && cooldownTurns > 0) {
          cbTripped = true;
          cbCooldownUntilTurn = sessionTurnSeq + cooldownTurns;
          console.error(
            `[rsi-compact] cb_tripped trigger=${trigger} fail_class=${failClass} failures=${consecutiveCompactFailures} cooldown_turns=${cooldownTurns} ledger_bytes=${snapshot.ledgerBytes} relay_reads=${snapshot.relayReads}`,
          );
          emitStatusAudit(pi, "cb_tripped", trigger, `${failClass} x${consecutiveCompactFailures}; cooldown_turns=${cooldownTurns}`, tokensBefore, isSplitTurn);
        }
      }
      if (snapshot.bytes > 0) {
        status = "fallback_snapshot_only";
        reason = failReason;
        resetObsMaskState();
        const audit = finalize(), extra: string[] = [];
        if (cleanPrev) extra.push(`### Previous Summary Excerpt\n${fitHeadTail(cleanPrev, 1600, 0.35).text}`);
        if (isSplitTurn && prefixMsgs.length) {
          const pTxt = serializeSafe(prefixMsgs).trim();
          if (pTxt) {
            const pFit = fitHeadTail(pTxt, 2000, 0.5);
            extra.push(`### Turn Context (split turn${pFit.truncated ? "; head+tail truncated" : ""})\n${pFit.text}`);
          }
        }
        const tailTxt = serializeSafe(msgs).trim();
        if (tailTxt) extra.push(`### Recent Conversation Tail Excerpt\n${sliceUtf8(tailTxt, 3600, true)}`);
        const note = `## Compaction Fallback Note\nNative compaction unavailable (${audit.reason}; split_turn=${isSplitTurn}). Auto-Ledger snapshot preserved above. Verify active files in ${snapshot.workDir} before acting.`;
        const extraBlock = extra.length ? "\n\n" + extra.join("\n\n") : "";
        console.error(
          `[rsi-compact] compact trigger=${trigger} status=${status} tokens_before=${Math.round(tokensBefore)} split=${isSplitTurn} obs_masked=${obsState.totalMaskedEvents} ledger_bytes=${snapshot.ledgerBytes} relay_reads=${snapshot.relayReads} files=${snapshot.files.join(",") || "none"} snapshot_bytes=${snapshot.bytes} cb_tripped=${cbTripped} reason=${scrubSecrets(failReason).slice(0, 120)}`,
        );
        return {
          compaction: {
            summary: `${snapshot.text}\n\n${note}${extraBlock}`,
            firstKeptEntryId,
            tokensBefore,
            details: { ...computeFileLists(effectiveOps), rsiCompactAudit: audit, isSplitTurn },
            usage: undefined,
          },
        };
      }
      status = "fallback_native";
      reason = failReason;
      console.error(
        `[rsi-compact] compact trigger=${trigger} status=${status} tokens_before=${Math.round(tokensBefore)} obs_masked=${obsState.totalMaskedEvents} ledger_bytes=0 relay_reads=${snapshot.relayReads} files=none snapshot_bytes=0 cb_tripped=${cbTripped} reason=${scrubSecrets(failReason).slice(0, 120)}`,
      );
      return undefined;
    } finally {
      if (gen === sessionGen) compactInFlight = false;
      finalize();
    }
  }

  pi.on("session_start", (_event, ctx) => { resetSessionState(); maybeHydrateLedger(ctx, "session_start"); });
  pi.on("session_tree", (_event, ctx) => { resetSessionState(); maybeHydrateLedger(ctx, "session_tree"); });
  pi.on("agent_start", () => { lastSoftCompactTurn = -1; });
  pi.on("before_agent_start", (event, ctx) => {
    if (!compactInFlight) lastCompactionCycleAudited = false;
    if (!primaryWorkdir && typeof event?.prompt === "string") {
      primaryWorkdir = extractPrimaryWorkdir(event.prompt);
      if (primaryWorkdir) ledger.setWorkdir(primaryWorkdir);
    }
    maybeHydrateLedger(ctx, "before_agent_start");
    maybeLogConfig(ctx);
  });
  pi.on("tool_execution_start", (event) => {
    try {
      ledger.onToolStart(String(event?.toolCallId ?? ""), String(event?.toolName ?? ""), event?.args);
    } catch {}
  });
  pi.on("tool_result", (event) => {
    try {
      ledger.onToolResult(
        String(event?.toolCallId ?? ""),
        String(event?.toolName ?? ""),
        event?.input,
        event?.content,
        event?.details,
        event?.structuredContent,
        Boolean(event?.isError),
      );
    } catch {}
    if (!softWrapupNoticeEmitted) {
      const wrapupEpochSec = getSoftWrapupEpochSec();
      if (wrapupEpochSec !== null && Date.now() / 1000 >= wrapupEpochSec) {
        softWrapupNoticeEmitted = true;
        console.error(
          `[rsi-compact] soft_wrapup_notice_emitted epoch=${Math.round(Date.now() / 1000)} target=${Math.round(wrapupEpochSec)}`,
        );
        const srcContent = Array.isArray(event?.content) ? event.content : [];
        const nextContent: unknown[] = srcContent.slice();
        let appended = false;
        for (let i = nextContent.length - 1; i >= 0; i--) {
          const blk = nextContent[i] as { type?: unknown; text?: unknown } | null;
          if (blk && blk.type === "text" && typeof blk.text === "string") {
            nextContent[i] = { ...blk, text: `${blk.text}${SOFT_WRAPUP_NOTICE}` };
            appended = true;
            break;
          }
        }
        if (!appended) {
          nextContent.push({ type: "text" as const, text: SOFT_WRAPUP_NOTICE.trimStart() });
        }
        const result: { content: typeof nextContent; structuredContent?: unknown } = { content: nextContent };
        if (event && event.structuredContent !== undefined) {
          result.structuredContent = event.structuredContent;
        }
        return result as unknown as { content: typeof event.content; structuredContent?: typeof event.structuredContent };
      }
    }
    return undefined;
  });
  pi.on("session_compact", () => { resetObsMaskState(); });
  pi.on("session_compact_failed", (event) => {
    if (!lastCompactionCycleAudited) {
      const ev = event as { aborted?: boolean; errorMessage?: string; reason?: string };
      const rsn = scrubSecrets(String(ev?.errorMessage || (ev?.aborted ? "aborted" : ev?.reason || "engine_compact_failed"))).slice(0, 240);
      console.error(`[rsi-compact] engine_compact_failed reason=${rsn.slice(0, 160)}`);
      emitStatusAudit(pi, ev?.aborted ? "aborted" : "engine_compact_failed", "engine", rsn);
    }
    lastCompactionCycleAudited = false;
  });
  pi.on("context", (event, ctx) => {
    try {
      maybeLogConfig(ctx);
      return maskContextMessages(event?.messages, ctx, obsState);
    } catch {
      return undefined;
    }
  });
  pi.on("session_before_compact", async (event, ctx) =>
    runWrappedCompaction(event.preparation, ctx, event.customInstructions, event.signal, event.reason ?? "hook"),
  );
  pi.on("turn_end", async (event, ctx) => {
    const turnIdx = typeof event?.turnIndex === "number" ? event.turnIndex : -1;
    const entryId = typeof event?.messageEntryId === "string" ? event.messageEntryId : "";
    if (compactInFlight || event?.outcome === "aborted" || event?.outcome === "error") return;
    if ((entryId && entryId === lastSoftCompactEntryId) || (turnIdx >= 0 && turnIdx <= lastSoftCompactTurn)) return;
    if (Array.isArray(event?.entries) && event.entries.some((e) => e?.type === "compaction")) return;
    sessionTurnSeq += 1;
    let usage: { tokens?: unknown; contextWindow?: unknown } | undefined;
    try { usage = typeof ctx?.getContextUsage === "function" ? ctx.getContextUsage() : undefined; } catch { return; }
    const tokens = usage?.tokens, wm = resolveWatermarks(ctx, usage?.contextWindow);
    if (typeof tokens === "number" && Number.isFinite(tokens) && tokens > 0 && tokens <= wm.maskLow && (consecutiveCompactFailures > 0 || cbTripped)) {
      resetCircuitBreaker(false, "below_low_watermark");
    }
    if (wm.softThreshold <= 0 || typeof tokens !== "number" || !Number.isFinite(tokens) || tokens <= 0 || tokens < wm.softThreshold) return;
    if (cbTripped && sessionTurnSeq <= cbCooldownUntilTurn) {
      console.error(`[rsi-compact] cb_cooldown_skip turn=${sessionTurnSeq} until=${cbCooldownUntilTurn} tokens=${Math.round(tokens)}`);
      return;
    }
    console.error(`[rsi-compact] soft_trigger tokens=${Math.round(tokens)} threshold=${wm.softThreshold} turn=${turnIdx} obs_masked=${obsState.totalMaskedEvents}`);
    let projected: readonly ProjectedSessionEntry[] | null = null;
    if (Array.isArray(event?.context?.contextEntries) && event.context.contextEntries.length) projected = event.context.contextEntries;
    else if (typeof ctx?.sessionManager?.buildSessionProjection === "function") projected = ctx.sessionManager.buildSessionProjection().entries;
    else if (typeof ctx?.sessionManager?.getBranch === "function") projected = buildSessionProjection(ctx.sessionManager.getBranch()).entries;
    const prep = projected ? buildSoftPreparation(projected, tokens, wm.softThreshold) : null;
    if (!prep) return;
    const gen = sessionGen;
    const res = await runWrappedCompaction(prep, ctx, undefined, ctx?.signal, "soft_threshold");
    if (gen !== sessionGen || !res?.compaction) return;
    if (turnIdx >= 0) lastSoftCompactTurn = turnIdx;
    if (entryId) lastSoftCompactEntryId = entryId;
    return {
      entries: [
        ...(Array.isArray(event.entries) ? event.entries : []),
        {
          type: "compaction" as const,
          summary: res.compaction.summary,
          firstKeptEntryId: res.compaction.firstKeptEntryId,
          details: res.compaction.details,
          usage: res.compaction.usage,
        },
      ],
    };
  });
}
