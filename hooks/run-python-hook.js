#!/usr/bin/env node
"use strict";

const { spawnSync } = require("child_process");
const fs = require("fs");
const path = require("path");

// Files each hook script actually checks. validate-schema.py only looks at
// these extensions (its VALID_EXTENSIONS; a test asserts the two lists are
// equal), so for any other file the launcher exits 0 here instead of paying one
// or two Python start-ups on every Edit/Write. Scripts not listed always run.
const HOOK_EXTENSIONS = {
  "validate-schema.py": [".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".php", ".ejs"],
};

// The only exit codes a hook script speaks: 0 pass, 1 could not run, 2 block.
const HOOK_EXIT_CODES = new Set([0, 1, 2]);

function stripWrappingQuotes(value) {
  return value.replace(/^["']|["']$/g, "");
}

function pythonCandidates() {
  const candidates = [];
  if (process.env.CLAUDE_SEO_PYTHON) {
    candidates.push({
      label: "CLAUDE_SEO_PYTHON",
      exe: stripWrappingQuotes(process.env.CLAUDE_SEO_PYTHON),
      args: [],
    });
  }
  candidates.push(
    { label: "py -3", exe: "py", args: ["-3"] },
    { label: "python3", exe: "python3", args: [] },
    { label: "python", exe: "python", args: [] },
  );
  return candidates;
}

function isStoreStubOutput(text) {
  return /Microsoft Store|WindowsApps|App execution alias|was not found/i.test(text);
}

function probe(candidate) {
  const script = "import sys; print(sys.executable); print(sys.version.split()[0])";
  const result = spawnSync(candidate.exe, [...candidate.args, "-c", script], {
    encoding: "utf8",
  });
  // Only stderr is searched for the Store-stub text: a genuine Store Python
  // prints an executable path under WindowsApps on stdout and must be accepted.
  return (
    result.status === 0 &&
    Boolean((result.stdout || "").trim()) &&
    !isStoreStubOutput(result.stderr || "")
  );
}

function filePathFromStdin() {
  // Claude Code delivers the tool event as JSON on stdin. When the edited
  // file path is not passed as an argv (manual settings.json wiring), read
  // it from stdin's tool_input.file_path. Returns null when unavailable.
  // A console stdin never reaches EOF: reading it would hang the hook.
  if (process.stdin.isTTY) return null;
  try {
    const raw = fs.readFileSync(0, "utf8");
    if (!raw || !raw.trim()) return null;
    const event = JSON.parse(raw);
    const fp = event && event.tool_input && event.tool_input.file_path;
    return typeof fp === "string" && fp ? fp : null;
  } catch (_e) {
    return null;
  }
}

function isFile(candidate) {
  try {
    return fs.statSync(candidate).isFile();
  } catch (_e) {
    return false;
  }
}

// The launcher could not do its job: say why on stderr and exit 1, which
// Claude Code shows in the transcript without blocking the edit. It used to
// exit 0 here, so a miswired hook passed every edit while checking nothing.
function failLoud(message) {
  console.error(`Claude SEO hook: ${message}`);
  process.exit(1);
}

function main() {
  const [, , hookScript, ...argvArgs] = process.argv;
  if (!hookScript) {
    failLoud("no hook script argument; the hook is miswired and checked nothing.");
  }
  // Checked here, not left to Python: its "can't open file" exits 2, which
  // Claude Code would read as a block of the edit.
  if (!isFile(hookScript)) {
    failLoud(`hook script not found: ${hookScript}; nothing was checked.`);
  }

  // Prefer an explicit argv file path (plugin mode); otherwise fall back to
  // the stdin event payload (manual user-settings.json mode). A "${...}"
  // template that reached us unsubstituted is not a path. stdin is read only
  // when argv carries no path at all, so an argv call never waits on it.
  let target = argvArgs.find((arg) => arg && !arg.includes("${"));
  // The fast path below may skip Python only for a path we can vouch for. An
  // argv token that is not a file goes to Python, which resolves it the same
  // way and fails loud if it cannot (it used to exit 0 here, unchecked).
  let vouched = Boolean(target) && isFile(target);
  if (!target) {
    target = filePathFromStdin();
    if (!target) {
      failLoud("no file path in argv or in stdin tool_input.file_path; nothing was checked.");
    }
    vouched = true;
  }

  // x.html::$DATA is how NTFS spells x.html: judge the real file name.
  const realName = target.replace(/::\$DATA$/i, "").toLowerCase();
  const extensions = HOOK_EXTENSIONS[path.basename(hookScript)];
  if (vouched && extensions && !extensions.some((ext) => realName.endsWith(ext))) {
    process.exit(0);
  }

  for (const candidate of pythonCandidates()) {
    if (!probe(candidate)) {
      continue;
    }
    // -I: isolated mode, so PYTHONINSPECT, PYTHONPATH and the like in the
    // user's environment cannot change the exit code or shadow the stdlib.
    // -X utf8: on Windows the child would otherwise inherit a cp1252 stdout
    // and hit UnicodeEncodeError on the emoji of the blocking message, exiting
    // 1 instead of 2, so the gate blocked nothing.
    const result = spawnSync(
      candidate.exe,
      [...candidate.args, "-I", "-X", "utf8", hookScript, target],
      { stdio: "inherit" },
    );
    if (result.error) {
      continue;
    }
    if (HOOK_EXIT_CODES.has(result.status)) {
      process.exit(result.status);
    }
    const how = result.status === null ? `was killed (${result.signal})` : `exited ${result.status}`;
    failLoud(`${path.basename(hookScript)} ${how} without a verdict; nothing was checked.`);
  }

  console.error(
    "Claude SEO hook could not find Python. Tried CLAUDE_SEO_PYTHON, py -3, python3, python.",
  );
  process.exit(1);
}

try {
  main();
} catch (err) {
  failLoud(`launcher error (${err && err.message ? err.message : err}); nothing was checked.`);
}
