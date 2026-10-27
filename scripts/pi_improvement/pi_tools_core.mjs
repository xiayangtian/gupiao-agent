import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

import { PathPolicyError, resolveRepoPath } from "./repo_path_guard.mjs";

export const TOOL_NAMES = Object.freeze([
  "repo_list",
  "repo_search",
  "repo_read",
  "repo_edit",
  "repo_write",
  "run_validation",
  "submit_round_report",
]);

const MAX_READ_BYTES = 24 * 1024;
const MAX_READ_FILE_BYTES = 4 * 1024 * 1024;
const MAX_READ_LINES = 250;
const MAX_EDIT_FILE_BYTES = 320 * 1024;
const MAX_WRITE_BYTES = 128 * 1024;
const MAX_SEARCH_FILE_BYTES = 256 * 1024;
const MAX_SEARCH_FILES = 2000;
const MAX_SEARCH_HITS = 50;
const MAX_SEARCH_OUTPUT_BYTES = 16 * 1024;
const MAX_LIST_ENTRIES = 80;
const MAX_LIST_OUTPUT_BYTES = 16 * 1024;
const MAX_LIST_DEPTH = 12;
const MAX_TEST_PATHS = 20;
const MAX_VALIDATION_OUTPUT_BYTES = 12 * 1024;
const MAX_TOOL_RESULT_BYTES = 30 * 1024;
const dec = new TextDecoder("utf-8", { fatal: true });

export function readTrustedContext(environment = process.env) {
  const root = environment.PI_IMPROVEMENT_ROOT;
  const roundNumber = Number(environment.PI_IMPROVEMENT_ROUND);
  const maxRounds = Number(environment.PI_IMPROVEMENT_MAX_ROUNDS);
  const pythonExecutable = environment.PI_IMPROVEMENT_PYTHON;
  const gitExecutable = environment.PI_IMPROVEMENT_GIT;
  const validationScript = environment.PI_IMPROVEMENT_VALIDATION_SCRIPT;
  if (
    typeof root !== "string" || !path.isAbsolute(root) ||
    !Number.isInteger(roundNumber) || roundNumber < 1 ||
    !Number.isInteger(maxRounds) || maxRounds < 1 ||
    typeof pythonExecutable !== "string" || !path.isAbsolute(pythonExecutable) ||
    typeof gitExecutable !== "string" || !path.isAbsolute(gitExecutable) ||
    typeof validationScript !== "string" || !path.isAbsolute(validationScript)
  ) {
    throw new Error("Pi improvement controller context is missing or invalid");
  }

  let protectedPaths = [];
  const rawProtectedPaths = environment.PI_IMPROVEMENT_PROTECTED_PATHS;
  if (rawProtectedPaths) {
    try {
      protectedPaths = JSON.parse(rawProtectedPaths);
    } catch {
      throw new Error("Pi improvement protected path policy is invalid");
    }
  }
  if (!Array.isArray(protectedPaths) || protectedPaths.some((item) => typeof item !== "string" || item.length === 0)) {
    throw new Error("Pi improvement protected path policy is invalid");
  }

  return Object.freeze({
    root: path.resolve(root),
    roundNumber,
    maxRounds,
    pythonExecutable: path.resolve(pythonExecutable),
    gitExecutable: path.resolve(gitExecutable),
    validationScript: path.resolve(validationScript),
    protectedPaths: Object.freeze([...protectedPaths]),
  });
}

function textResult(text, details = undefined, extra = {}) {
  return { content: [{ type: "text", text }], details, ...extra };
}

function decodeUtf8(buffer) {
  try {
    return dec.decode(buffer);
  } catch {
    throw new Error("file content is not valid UTF-8");
  }
}

function safeRelative(root, absolute) {
  return path.relative(root, absolute).split(path.sep).join("/") || ".";
}

function truncateUtf8(text, maxBytes) {
  const bytes = Buffer.from(text, "utf8");
  if (bytes.length <= maxBytes) return { text, truncated: false };
  let end = Math.max(0, maxBytes - 3);
  while (end > 0) {
    try {
      return { text: `${new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, end))}…`, truncated: true };
    } catch {
      end -= 1;
    }
  }
  return { text: "…", truncated: true };
}

function resolvePath(context, requested, operation) {
  return resolveRepoPath(context.root, requested, operation, context.protectedPaths);
}

function assertContext(context) {
  if (!context || typeof context.root !== "string" || !path.isAbsolute(context.root)) {
    throw new Error("controller supplied an invalid worktree root");
  }
  if (
    !Number.isInteger(context.maxRounds) || context.maxRounds < 1 ||
    !Number.isInteger(context.roundNumber) || context.roundNumber < 1 ||
    context.roundNumber > context.maxRounds
  ) {
    throw new Error("controller supplied an invalid round number");
  }
  if (typeof context.pythonExecutable !== "string" || !path.isAbsolute(context.pythonExecutable)) {
    throw new Error("controller supplied an invalid Python executable");
  }
  if (typeof context.gitExecutable !== "string" || !path.isAbsolute(context.gitExecutable)) {
    throw new Error("controller supplied an invalid Git executable");
  }
  if (typeof context.validationScript !== "string" || !path.isAbsolute(context.validationScript)) {
    throw new Error("controller supplied an invalid validation script");
  }
  if (!Array.isArray(context.protectedPaths) || context.protectedPaths.some((item) => typeof item !== "string" || item.length === 0)) {
    throw new Error("controller supplied an invalid protected path policy");
  }
  let realRoot;
  try {
    realRoot = fs.realpathSync.native(context.root);
  } catch {
    throw new Error("controller supplied an inaccessible worktree root");
  }
  if (!fs.statSync(realRoot).isDirectory()) throw new Error("controller supplied a non-directory worktree root");
  try {
    if (!fs.statSync(context.gitExecutable).isFile()) throw new Error();
    fs.accessSync(context.gitExecutable, fs.constants.X_OK);
  } catch {
    throw new Error("controller supplied an unavailable Git executable");
  }
  return Object.freeze({
    ...context,
    root: realRoot,
    pythonExecutable: path.resolve(context.pythonExecutable),
    gitExecutable: path.resolve(context.gitExecutable),
    validationScript: path.resolve(context.validationScript),
    protectedPaths: Object.freeze([...context.protectedPaths]),
  });
}

function compileIgnorePattern(pattern) {
  let value = pattern.trim();
  if (!value || value.startsWith("#")) return null;
  const negate = value.startsWith("!");
  if (negate) value = value.slice(1);
  if (!value) return null;
  const directoryOnly = value.endsWith("/");
  value = value.replace(/^\//, "").replace(/\/$/, "");
  const hasSlash = value.includes("/");
  let source = "";
  for (let index = 0; index < value.length; index += 1) {
    const char = value[index];
    if (char === "*" && value[index + 1] === "*") {
      source += ".*";
      index += 1;
    } else if (char === "*") {
      source += "[^/]*";
    } else if (char === "?") {
      source += "[^/]";
    } else {
      source += char.replace(/[|\\{}()[\]^$+?.]/g, "\\$&");
    }
  }
  const regex = hasSlash ? new RegExp(`^${source}(?:/.*)?$`) : new RegExp(`(?:^|/)${source}(?:/.*)?$`);
  return { regex, negate, directoryOnly };
}

function loadIgnoreRules(root, directory = root) {
  const relativeDirectory = safeRelative(root, directory);
  const ancestors = [root];
  let current = root;
  if (relativeDirectory !== ".") {
    for (const part of relativeDirectory.split("/")) {
      current = path.join(current, part);
      ancestors.push(current);
    }
  }

  const rules = [];
  for (const ancestor of ancestors) {
    const file = path.join(ancestor, ".gitignore");
    let entry;
    try {
      entry = fs.lstatSync(file);
    } catch (error) {
      if (error?.code === "ENOENT") continue;
      throw error;
    }
    if (entry.isSymbolicLink() || !entry.isFile()) throw new Error("repository .gitignore must be a regular file");
    const content = decodeUtf8(fs.readFileSync(file));
    const base = safeRelative(root, ancestor);
    for (const line of content.split(/\r?\n/)) {
      const rule = compileIgnorePattern(line);
      if (rule) rules.push({ ...rule, base: base === "." ? "" : base });
    }
  }
  return rules;
}

function isIgnored(relativePath, rules, isDirectory = false) {
  let ignored = false;
  for (const rule of rules) {
    let candidate = relativePath;
    if (rule.base) {
      if (relativePath !== rule.base && !relativePath.startsWith(`${rule.base}/`)) continue;
      candidate = relativePath === rule.base ? "." : relativePath.slice(rule.base.length + 1);
    }
    if (!candidate || candidate === ".") continue;
    if (rule.directoryOnly && !isDirectory) continue;
    if (rule.regex.test(candidate)) ignored = !rule.negate;
  }
  return ignored;
}

function listDirectory(context, requestedPath) {
  const directory = resolvePath(context, requestedPath || ".", "read");
  const stat = fs.statSync(directory);
  if (!stat.isDirectory()) throw new Error("repo_list path must be a directory");
  const rules = loadIgnoreRules(context.root, directory);
  const relativeDirectory = safeRelative(context.root, directory);
  if (relativeDirectory !== "." && isIgnored(relativeDirectory, rules, true)) {
    return textResult("(directory ignored)", { path: relativeDirectory });
  }
  const entries = fs.readdirSync(directory, { withFileTypes: true });
  const visible = [];
  for (const entry of entries) {
    const fullPath = path.join(directory, entry.name);
    const relative = safeRelative(context.root, fullPath);
    if (entry.isSymbolicLink() || isIgnored(relative, rules, entry.isDirectory())) continue;
    try {
      resolvePath(context, relative, "read");
    } catch (error) {
      if (error instanceof PathPolicyError) continue;
      throw error;
    }
    visible.push(`${entry.isDirectory() ? "${entry.name}/" : entry.name}`);
    if (visible.length >= MAX_LIST_ENTRIES) break;
  }
  const bounded = truncateUtf8(visible.join("\n") || "(no visible entries)", MAX_LIST_OUTPUT_BYTES);
  return textResult(bounded.text, {
    path: safeRelative(context.root, directory),
    truncated: bounded.truncated || visible.length >= MAX_LIST_ENTRIES,
  });
}

function assertNoSearchSymlinks(context, requestedPath) {
  const candidate = path.resolve(context.root, requestedPath || ".");
  const relative = path.relative(context.root, candidate);
  let current = context.root;
  for (const part of relative.split(path.sep).filter(Boolean)) {
    current = path.join(current, part);
    if (fs.lstatSync(current).isSymbolicLink()) {
      throw new Error("repo_search does not follow symbolic links");
    }
  }
}

function searchFiles(context, query, requestedPath) {
  if (typeof query !== "string" || query.length === 0 || query.length > 200) {
    throw new Error("query must contain between 1 and 200 characters");
  }
  const start = resolvePath(context, requestedPath || ".", "read");
  assertNoSearchSymlinks(context, requestedPath);
  const startStat = fs.statSync(start);
  if (!startStat.isDirectory() && !startStat.isFile()) {
    throw new Error("repo_search path must be a file or directory");
  }
  const relativeStart = safeRelative(context.root, start);
  const matches = [];
  const startRules = loadIgnoreRules(
    context.root,
    startStat.isDirectory() ? start : path.dirname(start),
  );
  if (relativeStart !== "." && isIgnored(relativeStart, startRules, startStat.isDirectory())) {
    const label = startStat.isDirectory() ? "directory" : "file";
    return textResult(`(${label} ignored)`, { inspectedFiles: 0, truncated: false });
  }
  let inspected = 0;

  function inspectFile(file, relative) {
    if (inspected >= MAX_SEARCH_FILES || matches.length >= MAX_SEARCH_HITS) return;
    try {
      resolvePath(context, relative, "read");
    } catch (error) {
      if (error instanceof PathPolicyError) return;
      throw error;
    }
    inspected += 1;
    let buffer;
    try {
      buffer = fs.readFileSync(file);
    } catch {
      return;
    }
    if (buffer.length > MAX_SEARCH_FILE_BYTES || buffer.includes(0)) return;
    let content;
    try {
      content = decodeUtf8(buffer);
    } catch {
      return;
    }
    const lines = content.split(/\r?\n/);
    for (let index = 0; index < lines.length; index += 1) {
      if (!lines[index].includes(query)) continue;
      matches.push(`${relative}:${index + 1}: ${lines[index].slice(0, 400)}`);
      if (matches.length >= MAX_SEARCH_HITS) break;
    }
  }

  function visit(directory, depth) {
    if (depth > MAX_LIST_DEPTH || inspected >= MAX_SEARCH_FILES || matches.length >= MAX_SEARCH_HITS) return;
    const rules = loadIgnoreRules(context.root, directory);
    let entries;
    try {
      entries = fs.readdirSync(directory, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (inspected >= MAX_SEARCH_FILES || matches.length >= MAX_SEARCH_HITS) break;
      const fullPath = path.join(directory, entry.name);
      const relative = safeRelative(context.root, fullPath);
      if (entry.isSymbolicLink() || isIgnored(relative, rules, entry.isDirectory())) continue;
      try {
        resolvePath(context, relative, "read");
      } catch (error) {
        if (error instanceof PathPolicyError) continue;
        throw error;
      }
      if (entry.isDirectory()) {
        visit(fullPath, depth + 1);
        continue;
      }
      if (entry.isFile()) inspectFile(fullPath, relative);
    }
  }

  if (startStat.isDirectory()) visit(start, 0);
  else inspectFile(start, relativeStart);
  const bounded = truncateUtf8(matches.join("\n") || "(no matches)", MAX_SEARCH_OUTPUT_BYTES);
  return textResult(bounded.text, {
    inspectedFiles: inspected,
    truncated: bounded.truncated || matches.length >= MAX_SEARCH_HITS,
  });
}

function readFile(context, requestedPath, requestedStartLine, requestedMaxLines) {
  const startLine = requestedStartLine === undefined ? 1 : requestedStartLine;
  const maxLines = requestedMaxLines === undefined ? MAX_READ_LINES : requestedMaxLines;
  if (!Number.isSafeInteger(startLine) || startLine < 1) throw new Error("start_line must be a positive integer");
  if (!Number.isSafeInteger(maxLines) || maxLines < 1 || maxLines > MAX_READ_LINES) {
    throw new Error(`max_lines must be an integer between 1 and ${MAX_READ_LINES}`);
  }

  const file = resolvePath(context, requestedPath, "read");
  const stat = fs.statSync(file);
  if (!stat.isFile()) throw new Error("repo_read path must be a file");
  if (stat.size > MAX_READ_FILE_BYTES) throw new Error(`file exceeds ${MAX_READ_FILE_BYTES} byte inspection limit`);
  const content = decodeUtf8(fs.readFileSync(file));
  if (requestedStartLine === undefined && requestedMaxLines === undefined && stat.size <= MAX_READ_BYTES) {
    if (Buffer.byteLength(JSON.stringify(content), "utf8") > MAX_TOOL_RESULT_BYTES) {
      throw new Error("encoded file content exceeds the Pi tool result limit");
    }
    return textResult(content, { path: safeRelative(context.root, file), bytes: stat.size, truncated: false });
  }

  const lines = content.split(/\r?\n/);
  if (content.endsWith("\n")) lines.pop();
  if (lines.length === 0) lines.push("");
  const totalLines = lines.length;
  if (startLine > totalLines) {
    const text = `start_line ${startLine} is beyond end of file (${totalLines} lines)`;
    return textResult(text, { path: safeRelative(context.root, file), bytes: stat.size, startLine, endLine: totalLines, totalLines, truncated: false });
  }

  const requestedEndLine = Math.min(startLine + maxLines - 1, totalLines);
  const bodyParts = [];
  let endLine = startLine - 1;
  let outputTruncated = false;
  let bodyBytes = 0;
  const bodyBudget = MAX_READ_BYTES - 128;
  for (let lineNumber = startLine; lineNumber <= requestedEndLine; lineNumber += 1) {
    const rendered = `${lineNumber}: ${lines[lineNumber - 1]}`;
    const separatorBytes = bodyParts.length ? 1 : 0;
    const renderedBytes = Buffer.byteLength(rendered, "utf8");
    if (bodyBytes + separatorBytes + renderedBytes > bodyBudget) {
      outputTruncated = true;
      if (bodyParts.length === 0) throw new Error("a single line exceeds the repo_read response budget");
      break;
    }
    bodyParts.push(rendered);
    bodyBytes += separatorBytes + renderedBytes;
    endLine = lineNumber;
  }

  let truncated = outputTruncated || endLine < totalLines;
  let text;
  while (bodyParts.length > 0) {
    const continuation = truncated ? ` (truncated; continue at start_line=${endLine + 1})` : "";
    text = `Lines ${startLine}-${endLine} of ${totalLines}${continuation}\n${bodyParts.join("\n")}`;
    if (Buffer.byteLength(JSON.stringify(text), "utf8") <= MAX_TOOL_RESULT_BYTES) break;
    if (bodyParts.length === 1) throw new Error("a single line exceeds the Pi tool result limit");
    bodyParts.pop();
    endLine -= 1;
    truncated = true;
  }
  if (!text || bodyParts.length === 0) throw new Error("repo_read could not produce a bounded line chunk");
  return textResult(text, {
    path: safeRelative(context.root, file),
    bytes: stat.size,
    startLine,
    endLine,
    totalLines,
    truncated,
    nextStartLine: truncated ? endLine + 1 : null,
  });
}

function isIgnoredByGit(context, relativePath) {
  const command = spawnSync(
    context.gitExecutable,
    ["-c", "core.fsmonitor=false", "check-ignore", "--no-index", "--quiet", "--", relativePath],
    { cwd: context.root, env: minimalEnvironment(context), shell: false, encoding: "utf8", timeout: 5000, maxBuffer: 16 * 1024 },
  );
  if (command.error) throw new Error("could not safely check Git ignore rules");
  if (command.status === 0) return true;
  if (command.status === 1) return false;
  throw new Error("Git ignore check failed; refusing to write the file");
}

function isTrackedByGit(context, relativePath) {
  const command = spawnSync(
    context.gitExecutable,
    ["-c", "core.fsmonitor=false", "ls-files", "--error-unmatch", "--", relativePath],
    { cwd: context.root, env: minimalEnvironment(context), shell: false, encoding: "utf8", timeout: 5000, maxBuffer: 16 * 1024 },
  );
  if (command.error) throw new Error("could not safely inspect the Git index");
  if (command.status === 0) return true;
  if (command.status === 1) return false;
  throw new Error("Git index check failed; refusing to write the file");
}

function minimalEnvironment(context) {
  return {
    PATH: path.dirname(context.gitExecutable),
    HOME: os.tmpdir(),
    TMPDIR: os.tmpdir(),
    LANG: "C.UTF-8",
    LC_ALL: "C.UTF-8",
    GIT_OPTIONAL_LOCKS: "0",
    GIT_CONFIG_GLOBAL: "/dev/null",
    GIT_CONFIG_NOSYSTEM: "1",
  };
}

function atomicWrite(context, requestedPath, content, allowCreate) {
  if (typeof content !== "string") throw new Error("file content must be a string");
  const data = Buffer.from(content, "utf8");
  const maxBytes = allowCreate ? MAX_WRITE_BYTES : MAX_EDIT_FILE_BYTES;
  const operation = allowCreate ? "write" : "edit";
  if (data.length > maxBytes) throw new Error(`file exceeds ${maxBytes} byte ${operation} limit`);
  if (decodeUtf8(data) !== content) throw new Error("file content contains invalid Unicode");
  const file = resolvePath(context, requestedPath, "write");
  const root = fs.realpathSync.native(context.root);
  const relative = safeRelative(root, file);
  const parent = path.dirname(file);
  if (!fs.statSync(parent).isDirectory()) throw new Error("parent path must be a directory");
  const exists = fs.existsSync(file);
  if (!exists && !allowCreate) throw new Error("repo_edit target does not exist");
  if (exists && !isTrackedByGit(context, relative) && isIgnoredByGit(context, relative)) {
    throw new Error("refusing to modify an ignored user file");
  }
  if (!exists && isIgnoredByGit(context, relative)) throw new Error("refusing to create a Git-ignored file");

  let mode = 0o600;
  if (exists) {
    const stat = fs.statSync(file);
    if (!stat.isFile()) throw new Error("write target must be a regular file");
    mode = stat.mode & 0o777;
  }
  const temporary = path.join(parent, `.${path.basename(file)}.${crypto.randomUUID()}.tmp`);
  let descriptor;
  try {
    descriptor = fs.openSync(temporary, "wx", mode);
    fs.writeFileSync(descriptor, data);
    fs.fsyncSync(descriptor);
    fs.closeSync(descriptor);
    descriptor = undefined;
    resolvePath(context, relative, "write");
    fs.renameSync(temporary, file);
    fs.chmodSync(file, mode);
  } catch (error) {
    if (descriptor !== undefined) fs.closeSync(descriptor);
    try {
      fs.unlinkSync(temporary);
    } catch {}
    throw error;
  }
  return textResult(`Wrote ${relative}`, { path: relative, bytes: data.length });
}

function editFile(context, requestedPath, oldText, newText) {
  if (typeof oldText !== "string" || oldText.length === 0 || typeof newText !== "string") {
    throw new Error("oldText must be non-empty and oldText/newText must be strings");
  }
  const file = resolvePath(context, requestedPath, "read");
  const stat = fs.statSync(file);
  if (!stat.isFile() || stat.size > MAX_EDIT_FILE_BYTES) throw new Error(`repo_edit target is not an editable text file (limit ${MAX_EDIT_FILE_BYTES} bytes)`);
  const content = decodeUtf8(fs.readFileSync(file));
  const first = content.indexOf(oldText);
  if (first < 0 || content.indexOf(oldText, first + 1) >= 0) {
    throw new Error("oldText must match exactly one occurrence");
  }
  const updated = content.slice(0, first) + newText + content.slice(first + oldText.length);
  return atomicWrite(context, requestedPath, updated, false);
}

function validateTestPaths(testPaths) {
  if (!Array.isArray(testPaths) || testPaths.length < 1 || testPaths.length > MAX_TEST_PATHS) {
    throw new Error(`test_paths must contain between 1 and ${MAX_TEST_PATHS} paths`);
  }
  for (const item of testPaths) {
    if (typeof item !== "string" || item.startsWith("-") || item.startsWith("/") || item.includes("\\") || item.split("/").includes("..") || !/^tests\/unit\/test_[A-Za-z0-9_.-]+\.py$/.test(item)) {
      throw new Error("run_validation accepts only tests/unit/test_*.py paths");
    }
  }
  return testPaths;
}

function runValidation(context, requestedPaths) {
  const testPaths = validateTestPaths(requestedPaths);
  const args = [context.validationScript, "--worktree", context.root];
  for (const testPath of testPaths) args.push("--test-path", testPath);
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "pi-improvement-validation-"));
  const env = {
    PATH: [...new Set([path.dirname(context.pythonExecutable), path.dirname(context.gitExecutable), path.dirname(process.execPath), "/usr/bin", "/bin"])].join(path.delimiter),
    HOME: home,
    TMPDIR: os.tmpdir(),
    LANG: "C.UTF-8",
    LC_ALL: "C.UTF-8",
    PYTHONNOUSERSITE: "1",
    PYTHONDONTWRITEBYTECODE: "1",
    GIT_OPTIONAL_LOCKS: "0",
  };
  try {
    const result = spawnSync(context.pythonExecutable, args, {
      cwd: context.root,
      env,
      shell: false,
      encoding: "utf8",
      timeout: 600_000,
      maxBuffer: 512 * 1024,
      windowsHide: true,
    });
    if (result.error) throw new Error("fixed offline validation command could not be executed");
    const output = truncateUtf8(`${result.stdout || ""}${result.stderr || ""}`, MAX_VALIDATION_OUTPUT_BYTES);
    const passed = result.status === 0;
    return textResult(
      `Validation ${passed ? "passed" : "failed"} (exit ${result.status ?? "unknown"})${result.signal ? `, signal ${result.signal}` : ""}${output.text ? `\n${output.text}` : ""}`,
      { passed, exitCode: result.status, signal: result.signal || null, testPaths, truncated: output.truncated },
      { isError: !passed },
    );
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
}

function validateRoundReport(params, roundNumber) {
  if (!params || typeof params !== "object" || Array.isArray(params)) throw new Error("round report must be an object");
  const { status, title, hypothesis, acceptance, summary, test_paths: testPaths } = params;
  if (!["improved", "no_issue", "blocked"].includes(status)) throw new Error("invalid round report status");
  for (const [name, value, maxLength] of [["title", title, 200], ["hypothesis", hypothesis, 1000], ["summary", summary, 3000]]) {
    if (typeof value !== "string" || value.trim().length === 0 || value.length > maxLength) {
      throw new Error(`${name} must be a non-empty string within its length limit`);
    }
  }
  if (!Array.isArray(acceptance) || acceptance.length > 12 || acceptance.some((item) => typeof item !== "string" || item.trim().length === 0 || item.length > 400)) {
    throw new Error("acceptance must contain at most 12 non-empty criteria");
  }
  const normalizedTests = testPaths === undefined || (status !== "improved" && Array.isArray(testPaths) && testPaths.length === 0)
    ? []
    : validateTestPaths(testPaths);
  if (status === "improved" && (acceptance.length === 0 || normalizedTests.length === 0)) {
    throw new Error("improved reports require acceptance criteria and test paths");
  }
  return {
    status,
    title: title.trim(),
    hypothesis: hypothesis.trim(),
    acceptance: [...acceptance].map((item) => item.trim()),
    summary: summary.trim(),
    test_paths: [...normalizedTests],
    round_number: roundNumber,
  };
}

function createSerializer() {
  let tail = Promise.resolve();
  return (operation) => (...args) => {
    const current = tail.then(() => operation(...args));
    tail = current.catch(() => undefined);
    return current;
  };
}

export function registerImprovementTools(pi, context, Type) {
  context = assertContext(context);
  if (
    !pi ||
    typeof pi.registerTool !== "function" ||
    typeof pi.setActiveTools !== "function" ||
    typeof pi.on !== "function"
  ) {
    throw new Error("Pi extension API is incomplete");
  }
  let submitted = false;
  const serialize = createSerializer();
  const runSerialized = (operation) => serialize(async (...args) => {
    if (submitted) throw new Error("round report already submitted; no further tool calls are allowed");
    return operation(...args);
  });

  const tool = (definition) => pi.registerTool({ ...definition, executionMode: "sequential" });

  tool({
    name: "repo_list",
    label: "List repository files",
    description: "List visible files in a repository-relative directory; protected and ignored paths are omitted.",
    parameters: Type.Object({ path: Type.Optional(Type.String({ description: "Repository-relative directory; defaults to the worktree root." })) }),
    execute: runSerialized(async (_id, params) => listDirectory(context, params.path)),
  });
  tool({
    name: "repo_search",
    label: "Search repository files",
    description: "Search bounded UTF-8 text in a repository-relative directory or one file, without invoking shell commands or traversing symlinks.",
    parameters: Type.Object({
      query: Type.String({ description: "Literal text to search for (1-200 characters)." }),
      path: Type.Optional(Type.String({ description: "Repository-relative starting directory or file; defaults to the worktree root." })),
    }),
    execute: runSerialized(async (_id, params) => searchFiles(context, params.query, params.path)),
  });
  tool({
    name: "repo_read",
    label: "Read repository file",
    description: "Read a UTF-8 file in bounded 1-based line chunks within the allowed worktree paths; use start_line to continue large files.",
    parameters: Type.Object({
      path: Type.String({ description: "Repository-relative file path." }),
      start_line: Type.Optional(Type.Integer({ minimum: 1, description: "1-based first line; defaults to 1." })),
      max_lines: Type.Optional(Type.Integer({ minimum: 1, maximum: MAX_READ_LINES, description: `Maximum lines in this response (1-${MAX_READ_LINES}); defaults to ${MAX_READ_LINES}.` })),
    }),
    execute: runSerialized(async (_id, params) => readFile(context, params.path, params.start_line, params.max_lines)),
  });
  tool({
    name: "repo_edit",
    label: "Edit repository file",
    description: `Replace one exact, unique text occurrence in a UTF-8 file up to ${MAX_EDIT_FILE_BYTES} bytes; repo_write remains limited to ${MAX_WRITE_BYTES} bytes.`,
    parameters: Type.Object({
      path: Type.String({ description: "Repository-relative file path." }),
      oldText: Type.String({ description: "Text that must occur exactly once." }),
      newText: Type.String({ description: "Replacement text." }),
    }),
    execute: runSerialized(async (_id, params) => editFile(context, params.path, params.oldText, params.newText)),
  });
  tool({
    name: "repo_write",
    label: "Write repository file",
    description: "Atomically write a bounded UTF-8 file in an existing, non-ignored repository directory.",
    parameters: Type.Object({
      path: Type.String({ description: "Repository-relative file path." }),
      content: Type.String({ description: "Complete UTF-8 file content." }),
    }),
    execute: runSerialized(async (_id, params) => atomicWrite(context, params.path, params.content, true)),
  });
  tool({
    name: "run_validation",
    label: "Run offline validation",
    description: "Run the fixed offline validation script on allowlisted unit tests; no command strings are accepted.",
    parameters: Type.Object({ test_paths: Type.Array(Type.String({ description: "Path under tests/unit/ named test_*.py." })) }),
    execute: runSerialized(async (_id, params) => runValidation(context, params.test_paths)),
  });
  tool({
    name: "submit_round_report",
    label: "Submit round report",
    description: "Submit one concise structured report and end this Pi round; do not include private reasoning.",
    parameters: Type.Object({
      status: Type.String({ description: "One of improved, no_issue, blocked." }),
      title: Type.String({ description: "Short report title." }),
      hypothesis: Type.String({ description: "Observable issue and its testable hypothesis." }),
      acceptance: Type.Array(Type.String({ description: "A measurable acceptance criterion." })),
      summary: Type.String({ description: "Concise change summary, not private reasoning." }),
      test_paths: Type.Array(Type.String({ description: "Suggested tests under tests/unit/." })),
    }),
    execute: runSerialized(async (_id, params) => {
      const report = validateRoundReport(params, context.roundNumber);
      submitted = true;
      return textResult("Structured round report accepted.", report, { terminate: true });
    }),
  });

  pi.on("session_start", () => {
    pi.setActiveTools([...TOOL_NAMES]);
  });
}
