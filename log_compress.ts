/**
 * Ported from para-rsi/rsi-auto (pi_extensions/log_compress.ts @ 2a64e9c, PR #410).
 *
 * Dual-container adaptation:
 * - Removes the dead `structuredContent !== undefined` early-return guard so
 *   Pi 1.1.0 bash/exec outputs (which always carry structuredContent) are
 *   actually compressed; returning `{ content }` without `structuredContent`
 *   drops the stale copy in ExtensionRunner.
 * - Handles both `event.toolName === "bash"` and `event.toolName === "exec"`.
 * - Preserves UTF-16 surrogate-safe wide-line / head+tail truncation,
 *   8 KiB / 180-line thresholds, error-cluster & metric-line protection,
 *   progress/epoch spam collapsing, and strict no-gain guard.
 * - Does not persist full logs to `/tmp/rsi_full_logs` inside the serve
 *   container (unreachable from the task container); instead instructs the
 *   model to re-run with targeted grep/head/tail when needed.
 * - Emits concise `[log-compress]` diagnostics to stderr (never stdout).
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const TRIGGER_BYTES = 8192, TRIGGER_LINES = 180, HEAD_KEEP = 40, TAIL_KEEP = 80;
const MAX_MID_ERR = 60, MAX_MID_METRIC_SAFETY = 500;
const MAX_LINE_CHARS = 512, WIDE_LINE_HEAD = 320, WIDE_LINE_TAIL = 140, MAX_METRIC_LINE_CHARS = 2048;
const MAX_PROCESS_CHARS = 2 * 1024 * 1024;
const COMPRESS_MARKER = "[rsi-log-compress truncated";

const PROGRESS_RE = new RegExp("(?:\\b\\d+(?:\\.\\d+)?\\s*(?:it/s|s/it|MB/s|KB/s|samples/s|steps/s)\\b|\\b\\d{1,3}%\\|\\[?|[█▓▒━]{3,}|\\[={3,}>?|\\bETA[:=]\\s*\\d)", "i");
const EPOCH_RE = /^\s*(?:epoch|iter|iteration|step|batch|trial)\b.*\d+/i;
const CRITICAL_RE = /(?:Traceback\s*\(most recent call last\)|\b(?:Error|Exception|AssertionError|RuntimeError|ValueError|TypeError|KeyError|MemoryError|ModuleNotFoundError|FileNotFoundError|CUDA out of memory|OutOfMemoryError|OOM|Killed|Segmentation fault|CRITICAL|FATAL)\b)/i;
const METRIC_RE = new RegExp("(?:^|[\\s|,;:\\[\\](){}=_-])(?:fold|cv|oof|auc|rmse|logloss|f1|acc|macro|score|metric|val_|valid)", "i");
const NUM_RE = /-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/gi;

const isProtected = (l: string): boolean => CRITICAL_RE.test(l) || METRIC_RE.test(l);
const sig = (l: string): string => l.replace(NUM_RE, "#").replace(/\s+/g, " ").trim().slice(0, 120);
const safeHead = (s: string, n: number): string => {
  const e = n > 0 && n < s.length && s.charCodeAt(n - 1) >= 0xd800 && s.charCodeAt(n - 1) <= 0xdbff ? n - 1 : n;
  return s.slice(0, e);
};
const safeTail = (s: string, n: number): string => {
  const i = Math.max(0, s.length - n);
  const st = i > 0 && i < s.length && s.charCodeAt(i) >= 0xdc00 && s.charCodeAt(i) <= 0xdfff ? i + 1 : i;
  return s.slice(st);
};

function truncateWideLine(line: string): string {
  const isMetric = METRIC_RE.test(line);
  if (line.length <= (isMetric ? MAX_METRIC_LINE_CHARS : MAX_LINE_CHARS)) return line;
  const h = isMetric ? 1200 : WIDE_LINE_HEAD, t = isMetric ? 780 : WIDE_LINE_TAIL;
  const omitted = line.length - h - t;
  return omitted <= 32 ? line : `${safeHead(line, h)} ... [${omitted} chars truncated] ... ${safeTail(line, t)}`;
}

function normalizeLines(raw: string): string[] {
  return raw.replace(/\r\n/g, "\n").split("\n").map((line) => {
    if (!line.includes("\r")) return line;
    const parts = line.split("\r");
    for (let i = parts.length - 1; i >= 0; i--) if (parts[i].trim()) return parts[i];
    return "";
  });
}

function collapseSpam(lines: string[]): { lines: string[]; collapsed: number } {
  const out: string[] = [];
  let collapsed = 0;
  for (let i = 0; i < lines.length; ) {
    const cur = lines[i];
    if (isProtected(cur)) { out.push(cur); i += 1; continue; }
    if (PROGRESS_RE.test(cur)) {
      let j = i + 1;
      while (j < lines.length && PROGRESS_RE.test(lines[j]) && !isProtected(lines[j])) j += 1;
      if (j - i > 2) {
        out.push(lines[i], `... [${j - i - 2} progress lines collapsed] ...`, lines[j - 1]);
        collapsed += j - i - 2;
      } else {
        out.push(...lines.slice(i, j));
      }
      i = j;
      continue;
    }
    if (EPOCH_RE.test(cur)) {
      const s = sig(cur);
      let j = i + 1;
      while (j < lines.length && EPOCH_RE.test(lines[j]) && !isProtected(lines[j]) && sig(lines[j]) === s) j += 1;
      if (j - i > 4) {
        out.push(lines[i], `... [${j - i - 2} repetitive step lines collapsed] ...`, lines[j - 1]);
        collapsed += j - i - 2;
      } else {
        out.push(...lines.slice(i, j));
      }
      i = j;
      continue;
    }
    out.push(cur);
    i += 1;
  }
  return { lines: out, collapsed };
}

export interface CompressResult {
  text: string;
  origBytes: number;
  outBytes: number;
  origLines: number;
  outLines: number;
}

export function compressLog(bounded: string, origBytes: number, capped: boolean): CompressResult | null {
  const norm = normalizeLines(bounded);
  const head = norm.slice(0, HEAD_KEEP);
  const tailStart = Math.max(HEAD_KEEP, norm.length - TAIL_KEEP);
  const tail = norm.slice(tailStart);
  const { lines: mid, collapsed } = collapseSpam(norm.slice(HEAD_KEEP, tailStart));

  let midOut: string[] = [];
  if (mid.length <= 24) {
    midOut = mid;
  } else {
    const keep = new Set<number>(), metricIdxs: number[] = [];
    let errB = MAX_MID_ERR;
    for (let i = 0; i < mid.length; i++) {
      if (CRITICAL_RE.test(mid[i]) && errB > 0) {
        for (let k = Math.max(0, i - 2); k <= Math.min(mid.length - 1, i + 6) && errB > 0; k++) {
          if (!keep.has(k)) { keep.add(k); errB -= 1; }
        }
      } else if (METRIC_RE.test(mid[i])) {
        metricIdxs.push(i);
      }
    }
    if (metricIdxs.length <= MAX_MID_METRIC_SAFETY) {
      for (const idx of metricIdxs) keep.add(idx);
    } else {
      const half = Math.floor(MAX_MID_METRIC_SAFETY / 2);
      for (const idx of metricIdxs.slice(0, half)) keep.add(idx);
      for (const idx of metricIdxs.slice(metricIdxs.length - half)) keep.add(idx);
    }
    const idxs = Array.from(keep).sort((a, b) => a - b);
    if (idxs.length === 0) {
      midOut.push(`... [omitted ${tailStart - HEAD_KEEP} middle lines (${collapsed} spam collapsed)] ...`);
    } else {
      let prev = -1;
      for (const idx of idxs) {
        if (idx - prev - 1 > 0) midOut.push(`... [omitted ${idx - prev - 1} lines] ...`);
        midOut.push(mid[idx]);
        prev = idx;
      }
      if (mid.length - 1 - prev > 0) midOut.push(`... [omitted ${mid.length - 1 - prev} lines] ...`);
    }
  }
  const assembled = [...head, ...midOut, ...tail].map(truncateWideLine);
  const body = assembled.join("\n");
  const bodyBytes = Buffer.byteLength(body, "utf8");
  if (!capped && bodyBytes >= origBytes) return null;
  const result = `${body}\n${COMPRESS_MARKER} lines=${norm.length}->${assembled.length} bytes=${origBytes}->${bodyBytes}; re-run with targeted grep/head/tail if needed]`;
  const outBytes = Buffer.byteLength(result, "utf8");
  if (!capped && outBytes >= origBytes) return null;
  return { text: result, origBytes, outBytes, origLines: norm.length, outLines: assembled.length };
}

export default function (pi: ExtensionAPI) {
  pi.on("tool_result", (event) => {
    try {
      if (event.toolName !== "bash" && event.toolName !== "exec") return;
      // Pi 1.1.0 bash/exec results always set structuredContent; returning { content }
      // without structuredContent drops the stale structuredContent in ExtensionRunner.
      if (!Array.isArray(event.content) || event.content.length === 0) return;

      let changed = false;
      const newContent = event.content.map((block) => {
        if (!block || block.type !== "text" || typeof block.text !== "string" || block.text.includes(COMPRESS_MARKER)) return block;
        const origBytes = Buffer.byteLength(block.text, "utf8");
        if (block.text.length <= TRIGGER_BYTES && origBytes <= TRIGGER_BYTES && block.text.split("\n").length <= TRIGGER_LINES) {
          return block;
        }
        const origChars = block.text.length, capped = origChars > MAX_PROCESS_CHARS;
        let bounded = block.text;
        if (capped) {
          const mk = `\n... [input truncated in memory to ${MAX_PROCESS_CHARS}c; orig=${origChars}c/${origBytes}B] ...\n`;
          const avail = Math.max(0, MAX_PROCESS_CHARS - mk.length), half = Math.floor(avail / 2);
          bounded = safeHead(block.text, half) + mk + safeTail(block.text, avail - half);
        }
        const compressed = compressLog(bounded, origBytes, capped);
        if (compressed === null) return block;
        changed = true;
        console.error(
          `[log-compress] tool=${event.toolName} lines=${compressed.origLines}->${compressed.outLines} bytes=${compressed.origBytes}->${compressed.outBytes}`,
        );
        return { ...block, text: compressed.text };
      });
      return changed ? { content: newContent } : undefined;
    } catch { return; }
  });
}
