/**
 * Box B deliverable verification & premature-stop recovery extension (v2.2) for Pi 1.1.0.
 *
 * Pure generic engineering guardrails (zero task-specific hardcoding):
 * 1. Fixes v2 order bug: executes `runVerify` BEFORE checking `bounceCount >= MAX_BOUNCES`,
 *    so a fixed deliverable after the final bounce is accurately logged as `pass` (not `skip`).
 * 2. Premature-stop & truncation recovery (`agent_before_settle`, independent budget
 *    `MAX_RECOVERY_BOUNCES = 3`, separate from deliverable `MAX_BOUNCES = 2`; hard-stops
 *    after 2 consecutive recoveries with zero tool calls):
 *    - `length_truncation`: assistant `stopReason === "length"` with 0 tool calls.
 *    - `raw_tool_markup_leak`: leaked raw tool-call markers (`<｜DSML｜`, `<|DSML|`,
 *      `<tool_call>`) in assistant text with 0 tool calls.
 *    - `empty_or_hanging_intent`: when deliverables have NOT passed verification,
 *      empty assistant text or unfinished hanging-intent closing sentences.
 * 3. Reads the real last assistant message via `message_end` (falling back to
 *    `event.context.contextMessages` and `event.entries`).
 * 4. Generic deliverable integrity checks:
 *    - Baseline `[size, mtime_ns]` comparison (catches unchanged pre-existing shells).
 *    - `.zip`: PK header, non-empty, `testzip()`, zero-byte member detection + count.
 *    - `.docx`/`.xlsx`/`.pptx`: PK header, non-empty, `testzip()`.
 *    - `.json`: JSON parse validity.
 *    - `.py`: `py_compile.compile` syntax check (using a temp cfile, zero stray files).
 *    - `.csv`: non-empty UTF-8/latin-1 readable with header + >=1 data row.
 * 5. Lightweight non-intrusive progress nudge (`turn_end`, max 2 per session) when
 *    >=25 tool calls occur without any write/edit, or 3 consecutive identical failed commands.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import http from "node:http";
import path from "node:path";

const RELAY = process.env.TASK_RELAY_URL ?? "";
const WORKDIR = process.env.TASK_WORKDIR ?? "/";
const RELAY_TIMEOUT_MS = 5000;
const EXEC_TIMEOUT_SEC = 5;
const MAX_TARGETS = 10;
const MAX_SNAPSHOT_FILES = 2000;
const MAX_BOUNCES = 2;
const MAX_RECOVERY_BOUNCES = 3;
const MAX_TOTAL_RECOVERIES = 12;
const MAX_CONSECUTIVE_EMPTY_RECOVERY = 2;
const MAX_PROGRESS_NUDGES = 2;
const NO_WRITE_NUDGE_THRESHOLD = 25;
const IDENTICAL_FAIL_NUDGE_THRESHOLD = 3;

const DELIVERABLE_EXT_RE =
	/\.(?:zip|docx|xlsx|pptx|pdf|ifc|csv|tsv|json|py|txt|md|xml|ya?ml|dxf|dwg|step|stp|stl|inp|png|jpe?g|html?|eml)$/i;

const NON_DELIVERABLE_BASENAMES = new Set([
	"task.md",
	"instruction.md",
	"readme.md",
	"notes.md",
	"falsified.md",
	"agents.md",
	"changelog.md",
	"oracle_client.py",
]);

const IGNORED_PATH_PREFIXES = [
	"/dev/",
	"/proc/",
	"/sys/",
	"/etc/",
	"/usr/",
	"/bin/",
	"/sbin/",
	"/lib/",
	"/lib64/",
	"/opt/harness/",
	"/tmp/pi-",
];

const RAW_TOOL_MARKUP_RE = /(?:<｜DSML｜|<\|DSML\||<\/?tool_call>)/i;

const HANGING_INTENT_RE =
	/(?:\b(?:next,?\s+i['’]ll|next,?\s+i\s+will|next\s+step\s*[:\-]|i\s+will\s+now|i['’]ll\s+now|let\s+me\s+(?:read|check|run|extract|inspect|write|build|verify|continue|start)|going\s+to\s+(?:read|check|run|extract|inspect|write|build|re-extract)|not\s+yet\s+saved|haven['’]t\s+written\s+yet|will\s+proceed\s+to)\b)/i;

const COMPLETED_SUMMARY_RE =
	/\b(?:all\s+(?:\w+\s+){0,3}(?:deliverables?|outputs?|files?)\s+(?:are|have\s+been)\s+(?:complete|completed|written|saved|verified|packaged|delivered)|deliverables?\s+(?:are|is)\s+(?:complete|ready|delivered))\b/i;

const FINAL_MESSAGE_HINT_RE =
	/\b(?:final\s+message|final\s+response|your\s+(?:final\s+)?reply|respond\s+(?:directly|in\s+text)|answer\s+directly|written\s+response|no\s+files?\s+(?:required|needed)|do\s+not\s+(?:write|create)\s+(?:any\s+)?files?|without\s+creating\s+(?:any\s+)?files?)\b/i;

const EXPLICIT_FILE_DELIVERABLE_RE =
	/\b(?:write|save|export|produce|output|deliver|submit|create|generate)\b[^.\n;]{0,60}?\b(?:file|archive|zip|workbook|spreadsheet|document|script|model|drawing|package|folder|directory|csv|json|docx|xlsx|pdf|ifc|dxf|py)\b/i;

const MIN_FINAL_MESSAGE_ONLY_CHARS = 40;

export function isFinalMessageOnlyPrompt(prompt: string, extractedTargets: string[]): boolean {
	if (extractedTargets.length > 0) return false;
	if (!prompt || !prompt.trim()) return false;
	if (FINAL_MESSAGE_HINT_RE.test(prompt)) return true;
	return !EXPLICIT_FILE_DELIVERABLE_RE.test(prompt);
}

export function isOnlyNoFileIssue(issues: string[]): boolean {
	return (
		issues.length > 0 &&
		issues.every((iss) => /^no (?:new or modified )?non-empty deliverable file found under /i.test(iss))
	);
}

const VERIFY_SCRIPT = String.raw`
import base64, csv, fnmatch, glob, json, os, py_compile, sys, tempfile, zipfile

IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".cache", ".venv", ".mypy_cache", ".pytest_cache"}
IGNORE_EXTS = {".tmp", ".log", ".pyc", ".pyo", ".pid", ".lock", ".swp"}
IGNORE_BASENAMES = {"NOTES.md", "FALSIFIED.md"}
ZIP_EXTS = {".zip", ".docx", ".xlsx", ".pptx"}
MAX_ZIP_TEST_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_CSV_BYTES = 16 * 1024 * 1024

def scan_dir(root, limit=2000):
    out = {}
    if not root or not os.path.isdir(root):
        return out
    count = 0
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in IGNORE_DIRS and not d.startswith(".plebench-")]
        for fn in sorted(fns):
            if fn.startswith(".") or fn in IGNORE_BASENAMES:
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext in IGNORE_EXTS:
                continue
            full = os.path.join(dp, fn)
            try:
                st = os.stat(full)
                if not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, root)
                out[rel] = [int(st.st_size), str(int(st.st_mtime_ns))]
                count += 1
                if count >= limit:
                    return out
            except OSError:
                continue
    return out

def resolve_target(t, workdir):
    return t if os.path.isabs(t) else os.path.normpath(os.path.join(workdir, t))

def expand_target(t, workdir):
    resolved = resolve_target(t, workdir)
    is_glob = any(ch in t for ch in "*?[")
    if not is_glob:
        return [resolved], False
    matches = [m for m in sorted(glob.glob(resolved, recursive=True)) if os.path.isfile(m)]
    if not matches and not os.path.isabs(t):
        pat = os.path.basename(t)
        base_depth = workdir.rstrip(os.sep).count(os.sep)
        for dp, dns, fns in os.walk(workdir):
            dns[:] = [d for d in dns if d not in IGNORE_DIRS]
            if dp.rstrip(os.sep).count(os.sep) - base_depth >= 4:
                dns[:] = []
            for fn in sorted(fns):
                if fnmatch.fnmatch(fn, pat):
                    matches.append(os.path.join(dp, fn))
    return matches[:10], True

def stat_file_meta(p):
    try:
        st = os.stat(p)
        if os.path.isfile(p):
            return [int(st.st_size), str(int(st.st_mtime_ns))]
    except OSError:
        pass
    return None

def check_csv_file(p, issues):
    try:
        row_count = 0
        try:
            with open(p, "r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.reader(fh):
                    if any(cell.strip() for cell in row):
                        row_count += 1
                        if row_count >= 2:
                            return
        except UnicodeDecodeError:
            row_count = 0
            with open(p, "r", encoding="latin-1", newline="") as fh:
                for row in csv.reader(fh):
                    if any(cell.strip() for cell in row):
                        row_count += 1
                        if row_count >= 2:
                            return
        if row_count < 2:
            issues.append(f"CSV has fewer than 2 non-empty rows (header + >=1 data row required, found {row_count}): {p}")
    except Exception as exc:
        issues.append(f"unreadable CSV ({type(exc).__name__}): {p}")

def check_py_file(p, issues):
    fd, tmp_pyc = tempfile.mkstemp(suffix=".pyc")
    os.close(fd)
    try:
        py_compile.compile(p, cfile=tmp_pyc, doraise=True)
    except py_compile.PyCompileError as exc:
        issues.append(f"Python syntax error ({exc.msg}): {p}")
    except Exception as exc:
        issues.append(f"Python compile check failed ({type(exc).__name__}): {p}")
    finally:
        try:
            os.unlink(tmp_pyc)
        except OSError:
            pass

def check_file_content(p, issues, baseline_targets=None, zip_info=None):
    try:
        st = os.stat(p)
    except OSError:
        issues.append(f"unreadable: {p}")
        return
    if not os.path.isfile(p):
        issues.append(f"not a regular file: {p}")
        return
    if st.st_size <= 0:
        issues.append(f"empty file (0 bytes): {p}")
        return
    if isinstance(baseline_targets, dict) and p in baseline_targets:
        prev = baseline_targets[p]
        if isinstance(prev, list) and len(prev) == 2:
            cur = [int(st.st_size), str(int(st.st_mtime_ns))]
            if cur == prev:
                issues.append(f"unmodified pre-existing file (unchanged from session start, {st.st_size} bytes): {p}")
                return
    ext = os.path.splitext(p)[1].lower()
    if ext in ZIP_EXTS:
        try:
            with open(p, "rb") as fh:
                magic = fh.read(4)
            if magic[:2] != b"PK":
                issues.append(f"invalid zip/office header: {p}")
                return
            with zipfile.ZipFile(p, "r") as zf:
                infos = zf.infolist()
                if not infos:
                    issues.append(f"empty archive (0 entries): {p}")
                    return
                if ext == ".zip":
                    file_infos = [info for info in infos if not info.is_dir()]
                    if zip_info is not None:
                        zip_info[p] = len(file_infos)
                    empty_members = [info.filename for info in file_infos if info.file_size == 0]
                    if empty_members:
                        sample = ", ".join(empty_members[:5])
                        issues.append(f"archive contains {len(empty_members)} zero-byte file(s) ({sample}): {p}")
                if st.st_size <= MAX_ZIP_TEST_BYTES:
                    bad = zf.testzip()
                    if bad is not None:
                        issues.append(f"corrupt archive entry '{bad}': {p}")
        except Exception as exc:
            issues.append(f"unreadable archive ({type(exc).__name__}): {p}")
    elif ext == ".json" and st.st_size <= MAX_JSON_BYTES:
        try:
            with open(p, "r", encoding="utf-8") as fh:
                json.load(fh)
        except Exception as exc:
            issues.append(f"invalid JSON ({type(exc).__name__}): {p}")
    elif ext == ".py":
        check_py_file(p, issues)
    elif ext == ".csv" and st.st_size <= MAX_CSV_BYTES:
        check_csv_file(p, issues)

mode = sys.argv[1]
payload = json.loads(base64.b64decode(sys.argv[2]).decode("utf-8"))
workdir = payload.get("workdir") or "/"
targets = payload.get("targets") or []

if mode == "snapshot":
    target_stats = {}
    for t in targets:
        paths, is_glob = expand_target(t, workdir)
        for p in paths:
            target_stats[p] = stat_file_meta(p)
    files = scan_dir(workdir, int(payload.get("limit", 2000)))
    print(json.dumps({"ok": True, "files": files, "target_stats": target_stats}))
elif mode == "verify":
    baseline = payload.get("baseline")
    baseline_targets = payload.get("baseline_targets")
    issues = []
    checked = []
    zip_info = {}

    if targets:
        for t in targets:
            paths, is_glob = expand_target(t, workdir)
            if is_glob:
                if not paths:
                    issues.append(f"missing pattern match: {t}")
                else:
                    for m in paths:
                        checked.append(m)
                        check_file_content(m, issues, baseline_targets, zip_info)
            else:
                resolved = paths[0]
                checked.append(resolved)
                if not os.path.exists(resolved):
                    issues.append(f"missing file: {resolved}")
                elif os.path.isdir(resolved):
                    non_empty = False
                    for dp, dns, fns in os.walk(resolved):
                        dns[:] = [d for d in dns if d not in IGNORE_DIRS]
                        for fn in fns:
                            fp = os.path.join(dp, fn)
                            try:
                                if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                                    non_empty = True
                                    break
                            except OSError:
                                pass
                        if non_empty:
                            break
                    if not non_empty:
                        issues.append(f"empty directory: {resolved}")
                else:
                    check_file_content(resolved, issues, baseline_targets, zip_info)
    else:
        current = scan_dir(workdir, int(payload.get("limit", 2000)))
        if isinstance(baseline, dict):
            changed = [
                rel for rel, meta in current.items()
                if meta[0] > 0 and (rel not in baseline or baseline[rel] != meta)
            ]
            if not changed:
                issues.append(f"no new or modified non-empty deliverable file found under {workdir}")
            else:
                checked = [os.path.join(workdir, r) for r in sorted(changed)[:10]]
        else:
            non_empty = [rel for rel, meta in current.items() if meta[0] > 0]
            if not non_empty:
                issues.append(f"no non-empty deliverable file found under {workdir}")
            else:
                checked = [os.path.join(workdir, r) for r in sorted(non_empty)[:10]]

    print(json.dumps({"ok": True, "mode": "targets" if targets else "workspace", "checked": checked, "zip_members": zip_info, "issues": issues}))
`;

interface ExecResponse {
	ok?: boolean;
	error?: string;
	output?: string;
	timed_out?: boolean;
	exit_code?: number;
}

export interface AssistantSummary {
	stopReason: string | null;
	text: string;
	toolCallCount: number;
}

export type RecoveryKind = "length_truncation" | "raw_tool_markup_leak" | "empty_or_hanging_intent";

function logErr(msg: string): void {
	console.error(`[deliverable-verify] ${msg}`);
}

function stripTrailingPunct(raw: string): string {
	return raw.replace(/[.,;:!?)\]}'"]+$/, "").replace(/^[("'[{]+/, "");
}

function isIgnoredPath(candidate: string): boolean {
	if (!candidate) return true;
	if (/^https?:\/\//i.test(candidate)) return true;
	if (candidate.startsWith("//")) return true;
	for (const pfx of IGNORED_PATH_PREFIXES) {
		if (candidate.startsWith(pfx)) return true;
	}
	if (/^v?\d+(?:\.\d+)+$/i.test(candidate)) return true;
	if (candidate.includes("...") || candidate.includes("<") || candidate.includes(">")) return true;
	const base = path.posix.basename(candidate).toLowerCase();
	if (NON_DELIVERABLE_BASENAMES.has(base)) return true;
	if (base.startsWith(".") && !base.startsWith("*.")) return true;
	return false;
}

export function extractTargets(prompt: string): string[] {
	if (!prompt) return [];
	const cleaned = prompt.replace(/https?:\/\/\S+/gi, " ");
	const found: string[] = [];
	const seen = new Set<string>();

	const add = (raw: string) => {
		const cand = stripTrailingPunct(raw.trim().replace(/^`|`$/g, ""));
		if (!cand || isIgnoredPath(cand)) return;
		if (!DELIVERABLE_EXT_RE.test(cand)) return;
		const norm = cand.startsWith("/") ? path.posix.normalize(cand) : path.posix.normalize(cand).replace(/^\.\//, "");
		if (seen.has(norm)) return;
		seen.add(norm);
		found.push(norm);
	};

	const directiveToRe = /\b(?:write|save|export|produce|output|deliver|store|place|put)\b[^.\n;]{0,80}?\b(?:deliverable|submission|output|result|package|archive|report|model|file|workbook|document)?\b[^.\n;]{0,30}?\b(?:to|at|as|into)\s+[`"']?((?:\/|[A-Za-z0-9._\-*]+\/)[A-Za-z0-9._\-*/]+)[`"']?/gi;
	for (const m of cleaned.matchAll(directiveToRe)) {
		if (m[1]) add(m[1]);
	}

	const submitRe = /\bsubmit\s+(?:the\s+|your\s+|a\s+|final\s+){0,2}[`"']?((?:\/|[A-Za-z0-9._\-*]+\/)[A-Za-z0-9._\-*/]+)[`"']?/gi;
	for (const m of cleaned.matchAll(submitRe)) {
		if (m[1]) add(m[1]);
	}

	const sectionRe = /(?:^|\n)#{1,4}\s+(?:expected\s+outputs?|deliverables?|submission(?:\s+format)?)\s*\n([\s\S]{1,400}?)(?=\n#{1,4}\s|\n\n\n|$)/gi;
	for (const sec of cleaned.matchAll(sectionRe)) {
		const body = sec[1] ?? "";
		const secPathRe = /(?:^|[\s`"'(])((?:\/[A-Za-z0-9._\-*/]+|[A-Za-z0-9._\-*]+(?:\/[A-Za-z0-9._\-*]+)+))/g;
		for (const m of body.matchAll(secPathRe)) {
			if (m[1]) add(m[1]);
		}
	}

	if (found.length === 0) {
		const bareDirectiveRe = /\b(?:write|save|export|deliver|submit)\b[^.\n;]{0,40}?\b(?:to|as|the|your|final)\s+[`"']?([A-Za-z0-9][A-Za-z0-9._\-*]*\.[A-Za-z0-9]{2,6})[`"']?(?=$|[\s`"'),.;:!?\]])/gi;
		for (const m of cleaned.matchAll(bareDirectiveRe)) {
			if (m[1]) add(m[1]);
		}
	}

	if (found.length === 0) return [];

	const withSlash = found.filter((p) => p.includes("/"));
	const candidates = withSlash.length > 0 ? withSlash : found;

	const absPaths = candidates.filter((p) => p.startsWith("/"));
	const deduped = candidates.filter((cand) => {
		if (!cand.startsWith("/")) {
			return !absPaths.some((ap) => ap.endsWith(`/${cand}`));
		}
		return true;
	});

	const finalTargets = deduped.filter((cand) => {
		if (!cand.startsWith("/")) return true;
		const parts = cand.split("/").filter(Boolean);
		if (parts.length < 2) return true;
		const tail2 = parts.slice(-2).join("/");
		return !deduped.some((other) => {
			if (other === cand || !other.startsWith("/")) return false;
			const oparts = other.split("/").filter(Boolean);
			return oparts.length > parts.length && oparts.slice(-2).join("/") === tail2 && oparts[0] === parts[0];
		});
	});

	return finalTargets.slice(0, MAX_TARGETS);
}

function relayExec(relayUrl: string, command: string, timeoutMs = RELAY_TIMEOUT_MS): Promise<ExecResponse> {
	return new Promise((resolve, reject) => {
		let settled = false;
		const finish = (err: Error | null, res?: ExecResponse) => {
			if (settled) return;
			settled = true;
			clearTimeout(timer);
			if (err) reject(err);
			else resolve(res as ExecResponse);
		};
		let url: URL;
		try {
			url = new URL(`${relayUrl.replace(/\/$/, "")}/exec`);
		} catch (err) {
			finish(err instanceof Error ? err : new Error(String(err)));
			return;
		}
		const body = Buffer.from(JSON.stringify({ command, timeout_sec: EXEC_TIMEOUT_SEC }));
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
				res.on("data", (chunk) => chunks.push(chunk));
				res.on("end", () => {
					try {
						const parsed = JSON.parse(Buffer.concat(chunks).toString("utf-8") || "{}") as ExecResponse;
						if (res.statusCode !== 200) {
							finish(new Error(parsed.error ?? `relay HTTP ${res.statusCode}`));
						} else if (parsed.ok === false) {
							finish(new Error(parsed.error ?? "relay ok=false"));
						} else {
							finish(null, parsed);
						}
					} catch (err) {
						finish(err instanceof Error ? err : new Error(String(err)));
					}
				});
			},
		);
		const timer = setTimeout(() => {
			req.destroy(new Error(`relay timeout after ${timeoutMs}ms`));
		}, timeoutMs);
		req.on("error", (err) => finish(err));
		req.write(body);
		req.end();
	});
}

function buildPythonCommand(mode: "snapshot" | "verify", payload: object): string {
	const scriptB64 = Buffer.from(VERIFY_SCRIPT, "utf-8").toString("base64");
	const payloadB64 = Buffer.from(JSON.stringify(payload), "utf-8").toString("base64");
	return `python3 -c "import base64; exec(base64.b64decode('${scriptB64}').decode('utf-8'))" ${mode} '${payloadB64}'`;
}

function parseLastJsonLine(output: string): Record<string, unknown> | null {
	const lines = (output ?? "").trim().split(/\r?\n/).reverse();
	for (const line of lines) {
		const trimmed = line.trim();
		if (trimmed.startsWith("{") && trimmed.endsWith("}")) {
			try {
				return JSON.parse(trimmed) as Record<string, unknown>;
			} catch {
				// continue
			}
		}
	}
	return null;
}

export function buildBounceMessage(issues: string[], attempt: number, maxBounces: number): string {
	const bullets = issues.slice(0, 10).map((item) => `- ${item}`).join("\n");
	return (
		`[Deliverable Check ${attempt}/${maxBounces}] Before finishing, a quick read-only check of the task container found potential delivery issues:\n` +
		`${bullets}\n` +
		"Please write or fix each missing, empty, unmodified pre-existing, invalid, or unreadable deliverable in the exact required path and format, " +
		"then verify it on disk and finish with your summary."
	);
}

export function buildRecoveryMessage(kind: RecoveryKind, attempt: number, maxAttempts: number): string {
	if (kind === "length_truncation") {
		return (
			`[Recovery ${attempt}/${maxAttempts}] Your previous turn hit the output length limit before issuing a tool call. ` +
			"Do not perform long reasoning in a single turn. Break the work into small steps and immediately call a tool or write a short script to disk and execute it."
		);
	}
	if (kind === "raw_tool_markup_leak") {
		return (
			`[Recovery ${attempt}/${maxAttempts}] Your previous message emitted raw tool-call markup in plain text, so no tool was executed. ` +
			"Re-issue your intended action using the formal tool-call interface."
		);
	}
	return (
		`[Recovery ${attempt}/${maxAttempts}] No verified deliverable is complete on disk yet, and your previous turn stopped without invoking a tool. ` +
		"Do not pause with an intention statement — execute the next step right now using a tool call and produce a complete working draft deliverable on disk as soon as possible."
	);
}

export function summarizeAssistantMessage(msg: unknown): AssistantSummary | null {
	if (!msg || typeof msg !== "object") return null;
	const m = msg as { role?: string; stopReason?: unknown; content?: unknown };
	if (m.role !== "assistant") return null;
	const content = Array.isArray(m.content) ? m.content : [];
	let text = "";
	let toolCallCount = 0;
	for (const b of content) {
		if (!b || typeof b !== "object") continue;
		const blk = b as { type?: string; text?: unknown };
		if (blk.type === "text" && typeof blk.text === "string") {
			text += (text ? "\n" : "") + blk.text;
		} else if (blk.type === "toolCall") {
			toolCallCount += 1;
		}
	}
	return {
		stopReason: typeof m.stopReason === "string" ? m.stopReason : null,
		text: text.trim(),
		toolCallCount,
	};
}

function findLastAssistant(
	tracked: AssistantSummary | null,
	contextMessages: unknown,
	entries: unknown,
): AssistantSummary | null {
	if (Array.isArray(entries)) {
		for (let i = entries.length - 1; i >= 0; i--) {
			const e = entries[i] as { type?: string; message?: unknown } | null;
			if (e?.type === "message") {
				const s = summarizeAssistantMessage(e.message);
				if (s) return s;
			}
		}
	}
	if (tracked) return tracked;
	if (Array.isArray(contextMessages)) {
		for (let i = contextMessages.length - 1; i >= 0; i--) {
			const s = summarizeAssistantMessage(contextMessages[i]);
			if (s) return s;
		}
	}
	return null;
}

export function detectPrematureStop(
	last: AssistantSummary | null,
	deliverablesPass: boolean,
): RecoveryKind | null {
	if (!last || last.toolCallCount > 0) return null;
	if (last.stopReason === "length") return "length_truncation";
	if (RAW_TOOL_MARKUP_RE.test(last.text)) return "raw_tool_markup_leak";
	if (!deliverablesPass) {
		if (!last.text) return "empty_or_hanging_intent";
		if (HANGING_INTENT_RE.test(last.text) && !COMPLETED_SUMMARY_RE.test(last.text)) {
			return "empty_or_hanging_intent";
		}
	}
	return null;
}

function normalizeCmdSig(cmd: string): string {
	return cmd.replace(/\s+/g, " ").trim().slice(0, 140);
}

export interface SnapshotResult {
	ok: boolean;
	files: Record<string, [number, string]> | null;
	targetStats: Record<string, [number, string] | null> | null;
	error?: string;
}

export async function runSnapshot(
	relayUrl: string,
	workdir: string,
	targets: string[],
	timeoutMs = RELAY_TIMEOUT_MS,
): Promise<SnapshotResult> {
	const cmd = buildPythonCommand("snapshot", { workdir, targets, limit: MAX_SNAPSHOT_FILES });
	const resp = await relayExec(relayUrl, cmd, timeoutMs);
	if (resp.timed_out) return { ok: false, files: null, targetStats: null, error: "snapshot timed_out" };
	if (resp.exit_code !== 0) return { ok: false, files: null, targetStats: null, error: `snapshot exit_code=${resp.exit_code}` };
	const parsed = parseLastJsonLine(resp.output ?? "");
	if (!parsed || parsed.ok !== true) return { ok: false, files: null, targetStats: null, error: "invalid snapshot output" };
	const files = parsed.files && typeof parsed.files === "object" ? (parsed.files as Record<string, [number, string]>) : null;
	const targetStats = parsed.target_stats && typeof parsed.target_stats === "object" ? (parsed.target_stats as Record<string, [number, string] | null>) : null;
	return { ok: true, files, targetStats };
}

export interface VerifyResult {
	ok: boolean;
	mode?: string;
	checked?: string[];
	zipMembers?: Record<string, number>;
	issues: string[];
	error?: string;
}

export async function runVerify(
	relayUrl: string,
	workdir: string,
	targets: string[],
	baseline: Record<string, [number, string]> | null,
	baselineTargets: Record<string, [number, string] | null> | null,
	timeoutMs = RELAY_TIMEOUT_MS,
): Promise<VerifyResult> {
	const cmd = buildPythonCommand("verify", {
		workdir,
		targets,
		baseline,
		baseline_targets: baselineTargets,
		limit: MAX_SNAPSHOT_FILES,
	});
	const resp = await relayExec(relayUrl, cmd, timeoutMs);
	if (resp.timed_out) {
		return { ok: false, issues: [], error: "exec timed_out" };
	}
	if (resp.exit_code !== 0) {
		return { ok: false, issues: [], error: `exec exit_code=${resp.exit_code}` };
	}
	const parsed = parseLastJsonLine(resp.output ?? "");
	if (!parsed || parsed.ok !== true || !Array.isArray(parsed.issues)) {
		return { ok: false, issues: [], error: "invalid verify output" };
	}
	const zipMembers = parsed.zip_members && typeof parsed.zip_members === "object"
		? (parsed.zip_members as Record<string, number>)
		: {};
	return {
		ok: true,
		mode: String(parsed.mode ?? ""),
		checked: Array.isArray(parsed.checked) ? parsed.checked.map(String) : [],
		zipMembers,
		issues: parsed.issues.map(String),
	};
}

export default function registerDeliverableVerify(pi: ExtensionAPI) {
	let taskPrompt = "";
	let targets: string[] = [];
	let baseline: Record<string, [number, string]> | null = null;
	let baselineTargets: Record<string, [number, string] | null> | null = null;
	let bounceCount = 0;
	let recoveryCount = 0;
	let totalRecoveryCount = 0;
	let consecutiveEmptyRecovery = 0;
	let lastSettleWasRecovery = false;
	let snapshotDone = false;
	let toolCallsSinceBounce = 0;
	let toolCallsSinceRecovery = 0;
	let toolCallsSinceWrite = 0;
	let lastFailedCmdSig = "";
	let consecutiveIdenticalFailures = 0;
	let progressNudgesSent = 0;
	let pendingNudgeReason = "";
	let recentOverflowCompact = false;
	let lastAssistant: AssistantSummary | null = null;

	pi.on("message_end", (event) => {
		const s = summarizeAssistantMessage((event as { message?: unknown })?.message);
		if (s) lastAssistant = s;
	});

	pi.on("tool_execution_start", (event) => {
		toolCallsSinceBounce += 1;
		toolCallsSinceRecovery += 1;
		recentOverflowCompact = false;
		const name = String(event?.toolName ?? "");
		if (name === "write" || name === "edit") {
			toolCallsSinceWrite = 0;
		} else {
			toolCallsSinceWrite += 1;
			if (toolCallsSinceWrite >= NO_WRITE_NUDGE_THRESHOLD && !pendingNudgeReason) {
				pendingNudgeReason = `no_write_${toolCallsSinceWrite}_calls`;
			}
		}
	});

	pi.on("tool_result", (event) => {
		try {
			const name = String(event?.toolName ?? "");
			if (name !== "bash" && name !== "exec") return;
			const cmdRaw = event?.input && typeof event.input === "object" && typeof (event.input as Record<string, unknown>).command === "string"
				? String((event.input as Record<string, unknown>).command)
				: "";
			if (!event?.isError) {
				lastFailedCmdSig = "";
				consecutiveIdenticalFailures = 0;
				return;
			}
			const sig = normalizeCmdSig(cmdRaw);
			if (sig && sig === lastFailedCmdSig) {
				consecutiveIdenticalFailures += 1;
			} else {
				lastFailedCmdSig = sig;
				consecutiveIdenticalFailures = 1;
			}
			if (consecutiveIdenticalFailures >= IDENTICAL_FAIL_NUDGE_THRESHOLD && !pendingNudgeReason) {
				pendingNudgeReason = `repeated_fail_${consecutiveIdenticalFailures}x`;
			}
		} catch {}
	});

	pi.on("turn_end", (event) => {
		if (!pendingNudgeReason || progressNudgesSent >= MAX_PROGRESS_NUDGES) return;
		if (event?.outcome === "aborted" || event?.outcome === "error") return;
		const reason = pendingNudgeReason;
		pendingNudgeReason = "";
		progressNudgesSent += 1;
		toolCallsSinceWrite = 0;
		consecutiveIdenticalFailures = 0;
		logErr(`progress_nudge ${progressNudgesSent}/${MAX_PROGRESS_NUDGES} reason=${reason}`);
		const text =
			reason.startsWith("repeated_fail_")
				? "[Progress Check] The same command failed repeatedly. Pause, diagnose the root cause, and switch approach rather than retrying identically."
				: "[Progress Check] Many tool calls ran without writing or editing any file yet. Converge now: write an end-to-end working script and an initial valid draft deliverable to disk, then iterate.";
		return {
			entries: [
				...(Array.isArray(event?.entries) ? event.entries : []),
				{
					type: "custom_message" as const,
					customType: "progress-nudge",
					content: text,
					display: true,
				},
			],
		};
	});

	pi.on("session_before_compact", (event) => {
		if ((event as { reason?: string })?.reason === "overflow") {
			recentOverflowCompact = true;
		}
	});

	pi.on("before_agent_start", async (event) => {
		try {
			if (typeof event?.prompt === "string" && event.prompt.trim()) {
				if (!taskPrompt) taskPrompt = event.prompt;
				if (!targets.length) targets = extractTargets(event.prompt);
			}
			if (!snapshotDone && RELAY) {
				snapshotDone = true;
				const snap = await runSnapshot(RELAY, WORKDIR, targets, RELAY_TIMEOUT_MS);
				if (snap.ok) {
					baseline = snap.files;
					baselineTargets = snap.targetStats;
					const preExisting = Object.entries(snap.targetStats ?? {}).filter(([, v]) => v !== null).map(([k]) => k);
					logErr(`snapshot targets=${JSON.stringify(targets)} pre_existing=${JSON.stringify(preExisting)}`);
				} else {
					logErr(`fail-open snapshot error=${snap.error ?? "unknown"}`);
				}
			}
		} catch (err) {
			logErr(`fail-open snapshot error=${err instanceof Error ? err.message : String(err)}`);
		}
	});

	pi.on("agent_before_settle", async (event) => {
		try {
			if (event.outcome !== "completed") {
				logErr(`skip outcome=${event.outcome}`);
				return;
			}
			const last = findLastAssistant(lastAssistant, event.context?.contextMessages, event.entries);
			if (last?.stopReason === "error" || last?.stopReason === "aborted") {
				logErr(`skip reason=assistant_${last.stopReason}`);
				return;
			}

			// Update consecutive empty recovery counter from previous settle action.
			if (lastSettleWasRecovery) {
				if (toolCallsSinceRecovery === 0) {
					consecutiveEmptyRecovery += 1;
				} else {
					consecutiveEmptyRecovery = 0;
					recoveryCount = 0;
				}
				lastSettleWasRecovery = false;
			}

			// Check hard truncation & raw tool markup leak first (independent recovery budget).
			const hardStopKind = detectPrematureStop(last, true);
			if (hardStopKind) {
				if (consecutiveEmptyRecovery >= MAX_CONSECUTIVE_EMPTY_RECOVERY) {
					logErr(`skip reason=recovery_deadlock_guard kind=${hardStopKind} empty_recoveries=${consecutiveEmptyRecovery}`);
					return;
				}
				if (recoveryCount >= MAX_RECOVERY_BOUNCES || totalRecoveryCount >= MAX_TOTAL_RECOVERIES) {
					logErr(`skip reason=max_recovery_reached (${recoveryCount}/${MAX_RECOVERY_BOUNCES}, total=${totalRecoveryCount}/${MAX_TOTAL_RECOVERIES}) kind=${hardStopKind}`);
					return;
				}
				recoveryCount += 1;
				totalRecoveryCount += 1;
				toolCallsSinceRecovery = 0;
				lastSettleWasRecovery = true;
				logErr(`recovery attempt=${recoveryCount}/${MAX_RECOVERY_BOUNCES} total=${totalRecoveryCount} kind=${hardStopKind} stopReason=${last?.stopReason ?? "none"}`);
				return {
					entries: [
						...(event.entries ?? []),
						{
							type: "custom_message" as const,
							customType: "premature-stop-recovery",
							content: buildRecoveryMessage(hardStopKind, recoveryCount, MAX_RECOVERY_BOUNCES),
							display: true,
						},
					],
					continue: true,
				};
			}

			if (!RELAY) {
				logErr("skip reason=no_relay_url");
				return;
			}

			// Always run verification BEFORE checking bounceCount >= MAX_BOUNCES
			// so a fixed deliverable after the final bounce is logged as `pass` (never `skip`).
			const result = await runVerify(RELAY, WORKDIR, targets, baseline, baselineTargets, RELAY_TIMEOUT_MS);
			if (!result.ok) {
				logErr(`fail-open reason=${result.error ?? "unknown"}`);
				return;
			}
			if (result.issues.length === 0) {
				const zipSummary = result.zipMembers && Object.keys(result.zipMembers).length > 0
					? ` zip_members=${JSON.stringify(result.zipMembers)}`
					: "";
				logErr(`pass mode=${result.mode} checked=${result.checked?.length ?? 0}${zipSummary}`);
				return;
			}

			// Deliverable check reported no files on disk: allow clean substantive final_message-only completions.
			if (
				targets.length === 0 &&
				isOnlyNoFileIssue(result.issues) &&
				isFinalMessageOnlyPrompt(taskPrompt, targets)
			) {
				const softFm = detectPrematureStop(last, false);
				if (!softFm && last && last.text.length >= MIN_FINAL_MESSAGE_ONLY_CHARS) {
					logErr(`pass mode=final_message_only checked=0 msg_chars=${last.text.length}`);
					return;
				}
			}

			// Deliverable still has issues: check empty reply / hanging intent recovery next.
			const softStopKind = detectPrematureStop(last, false);
			if (softStopKind) {
				if (consecutiveEmptyRecovery >= MAX_CONSECUTIVE_EMPTY_RECOVERY) {
					logErr(`skip reason=recovery_deadlock_guard kind=${softStopKind} empty_recoveries=${consecutiveEmptyRecovery}`);
					return;
				}
				if (recoveryCount < MAX_RECOVERY_BOUNCES && totalRecoveryCount < MAX_TOTAL_RECOVERIES) {
					recoveryCount += 1;
					totalRecoveryCount += 1;
					toolCallsSinceRecovery = 0;
					lastSettleWasRecovery = true;
					logErr(`recovery attempt=${recoveryCount}/${MAX_RECOVERY_BOUNCES} total=${totalRecoveryCount} kind=${softStopKind} stopReason=${last?.stopReason ?? "none"}`);
					return {
						entries: [
							...(event.entries ?? []),
							{
								type: "custom_message" as const,
								customType: "premature-stop-recovery",
								content: buildRecoveryMessage(softStopKind, recoveryCount, MAX_RECOVERY_BOUNCES),
								display: true,
							},
						],
						continue: true,
					};
				}
			}

			if (bounceCount >= MAX_BOUNCES) {
				logErr(`skip reason=max_bounces_reached (${bounceCount}/${MAX_BOUNCES}) issues=${result.issues.length}`);
				return;
			}
			if (bounceCount > 0 && toolCallsSinceBounce === 0) {
				logErr(`skip reason=${recentOverflowCompact ? "empty_overflow_loop" : "zero_progress_after_bounce"} bounce=${bounceCount}`);
				return;
			}
			bounceCount += 1;
			toolCallsSinceBounce = 0;
			const issuesText = result.issues.slice(0, 5).join(" | ");
			logErr(`bounce attempt=${bounceCount}/${MAX_BOUNCES} mode=${result.mode} count=${result.issues.length} issues=${issuesText}`);
			const message = buildBounceMessage(result.issues, bounceCount, MAX_BOUNCES);
			return {
				entries: [
					...(event.entries ?? []),
					{
						type: "custom_message" as const,
						customType: "deliverable-verify",
						content: message,
						display: true,
					},
				],
				continue: true,
			};
		} catch (err) {
			logErr(`fail-open error=${err instanceof Error ? err.message : String(err)}`);
			return;
		}
	});
}
