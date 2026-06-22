#!/usr/bin/env node
"use strict";

const { spawnSync } = require("child_process");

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
  const output = `${result.stdout || ""}\n${result.stderr || ""}`;
  return result.status === 0 && Boolean((result.stdout || "").trim()) && !isStoreStubOutput(output);
}

function filePathFromStdin() {
  // Claude Code delivers the tool event as JSON on stdin. When the edited
  // file path is not passed as an argv (manual settings.json wiring), read
  // it from stdin's tool_input.file_path. Returns null when unavailable.
  try {
    const raw = require("fs").readFileSync(0, "utf8");
    if (!raw || !raw.trim()) return null;
    const event = JSON.parse(raw);
    const fp = event && event.tool_input && event.tool_input.file_path;
    return typeof fp === "string" && fp ? fp : null;
  } catch (_e) {
    return null;
  }
}

function main() {
  const [, , hookScript, ...argvArgs] = process.argv;
  if (!hookScript) {
    process.exit(0);
  }

  // Prefer an explicit argv file path (plugin mode); otherwise fall back to
  // the stdin event payload (manual user-settings.json mode).
  let hookArgs = argvArgs;
  if (hookArgs.length === 0) {
    const fp = filePathFromStdin();
    if (!fp) {
      process.exit(0);
    }
    hookArgs = [fp];
  }

  for (const candidate of pythonCandidates()) {
    if (!probe(candidate)) {
      continue;
    }
    const result = spawnSync(candidate.exe, [...candidate.args, hookScript, ...hookArgs], {
      stdio: "inherit",
    });
    if (result.error) {
      continue;
    }
    process.exit(result.status === null ? 1 : result.status);
  }

  console.error(
    "Claude SEO hook could not find Python. Tried CLAUDE_SEO_PYTHON, py -3, python3, python.",
  );
  process.exit(1);
}

main();
