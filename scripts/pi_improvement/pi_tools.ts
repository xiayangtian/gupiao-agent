import { Type } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import path from "node:path";

import { registerImprovementTools } from "./pi_tools_core.mjs";

function readTrustedContext() {
  const root = process.env.PI_IMPROVEMENT_ROOT;
  const roundNumber = Number(process.env.PI_IMPROVEMENT_ROUND);
  const pythonExecutable = process.env.PI_IMPROVEMENT_PYTHON;
  const gitExecutable = process.env.PI_IMPROVEMENT_GIT;
  const validationScript = process.env.PI_IMPROVEMENT_VALIDATION_SCRIPT;
  if (
    !root ||
    !path.isAbsolute(root) ||
    !Number.isInteger(roundNumber) ||
    roundNumber < 1 ||
    roundNumber > 5 ||
    !pythonExecutable ||
    !path.isAbsolute(pythonExecutable) ||
    !gitExecutable ||
    !path.isAbsolute(gitExecutable) ||
    !validationScript ||
    !path.isAbsolute(validationScript)
  ) {
    throw new Error("Pi improvement controller context is missing or invalid");
  }

  let protectedPaths: unknown = [];
  const rawProtectedPaths = process.env.PI_IMPROVEMENT_PROTECTED_PATHS;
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
    pythonExecutable: path.resolve(pythonExecutable),
    gitExecutable: path.resolve(gitExecutable),
    validationScript: path.resolve(validationScript),
    protectedPaths: Object.freeze([...protectedPaths]),
  });
}

export default function improvementToolsExtension(pi: ExtensionAPI) {
  registerImprovementTools(pi, readTrustedContext(), Type);
}
