import fs from "node:fs";
import path from "node:path";

const PROTECTED_COMPONENTS = new Set([
  ".git",
  ".worktrees",
  ".pytest_cache",
  ".mypy_cache",
  ".ruff_cache",
  ".cache",
  "data",
  "reports",
  "cache",
  "build",
  "dist",
  "node_modules",
]);
const PROTECTED_FILES = new Set([
  ".gitattributes",
  ".gitignore",
  ".gitmodules",
  "pi-improvement-report.md",
]);
const CONTROLLER_PATH = ["scripts", "pi_improvement"];

export class PathPolicyError extends Error {
  constructor(message) {
    super(message);
    this.name = "PathPolicyError";
  }
}

function isWithin(root, candidate) {
  const relative = path.relative(root, candidate);
  return relative === "" || (!relative.startsWith(`..${path.sep}`) && relative !== ".." && !path.isAbsolute(relative));
}

function protectedByBuiltInPolicy(root, candidate) {
  const relative = path.relative(root, candidate);
  if (!relative) return false;
  const parts = relative.split(path.sep).filter(Boolean);
  const lowered = parts.map((part) => part.toLowerCase());
  if (lowered.some((part) => PROTECTED_COMPONENTS.has(part) || part.startsWith(".env") || part === "agents.md")) {
    return true;
  }
  if (lowered.some((part) => PROTECTED_FILES.has(part))) return true;
  return lowered.length >= 2 && lowered[0] === CONTROLLER_PATH[0] && lowered[1] === CONTROLLER_PATH[1];
}

function protectedByAdditionalPaths(root, candidate, protectedPaths) {
  if (!Array.isArray(protectedPaths)) throw new PathPolicyError("protected path policy is invalid");
  for (const item of protectedPaths) {
    if (typeof item !== "string" || item.length === 0 || item.includes("\0")) {
      throw new PathPolicyError("protected path policy is invalid");
    }
    const resolved = path.isAbsolute(item) ? path.resolve(item) : path.resolve(root, item);
    if (isWithin(root, resolved) && isWithin(resolved, candidate)) return true;
  }
  return false;
}

function assertAllowed(root, candidate, protectedPaths) {
  if (!isWithin(root, candidate)) throw new PathPolicyError("path resolves outside the isolated worktree");
  if (protectedByBuiltInPolicy(root, candidate) || protectedByAdditionalPaths(root, candidate, protectedPaths)) {
    throw new PathPolicyError("path is protected by the improvement-loop policy");
  }
}

function realpath(candidate) {
  try {
    return fs.realpathSync.native(candidate);
  } catch (error) {
    throw new PathPolicyError("path does not resolve to an accessible repository entry");
  }
}

function nearestExistingParent(candidate) {
  let ancestor = candidate;
  while (true) {
    try {
      fs.lstatSync(ancestor);
      return ancestor;
    } catch (error) {
      if (error?.code !== "ENOENT" && error?.code !== "ENOTDIR") {
        throw new PathPolicyError("could not inspect the requested repository path");
      }
      const parent = path.dirname(ancestor);
      if (parent === ancestor) throw new PathPolicyError("no existing repository parent was found");
      ancestor = parent;
    }
  }
}

export function resolveRepoPath(root, requested, operation, protectedPaths = []) {
  if (operation !== "read" && operation !== "write") {
    throw new PathPolicyError("operation must be read or write");
  }
  if (typeof root !== "string" || root.length === 0 || typeof requested !== "string" || requested.length === 0) {
    throw new PathPolicyError("root and requested path must be non-empty strings");
  }
  if (requested.includes("\0") || requested.includes("\\") || path.isAbsolute(requested) || path.win32.isAbsolute(requested)) {
    throw new PathPolicyError("absolute or malformed paths are not allowed");
  }
  if (requested.split("/").includes("..")) throw new PathPolicyError("parent traversal is not allowed");

  const realRoot = realpath(root);
  let rootStat;
  try {
    rootStat = fs.statSync(realRoot);
  } catch {
    throw new PathPolicyError("worktree root is not accessible");
  }
  if (!rootStat.isDirectory()) throw new PathPolicyError("worktree root must be a directory");

  const lexicalCandidate = path.resolve(realRoot, requested);
  assertAllowed(realRoot, lexicalCandidate, protectedPaths);

  if (operation === "read") {
    const resolved = realpath(lexicalCandidate);
    assertAllowed(realRoot, resolved, protectedPaths);
    return resolved;
  }

  let entry;
  try {
    entry = fs.lstatSync(lexicalCandidate);
  } catch (error) {
    if (error?.code !== "ENOENT" && error?.code !== "ENOTDIR") {
      throw new PathPolicyError("could not inspect the requested repository path");
    }
  }
  if (entry) {
    const resolved = realpath(lexicalCandidate);
    assertAllowed(realRoot, resolved, protectedPaths);
    return resolved;
  }

  const parent = nearestExistingParent(path.dirname(lexicalCandidate));
  const realParent = realpath(parent);
  assertAllowed(realRoot, realParent, protectedPaths);
  let parentStat;
  try {
    parentStat = fs.statSync(realParent);
  } catch {
    throw new PathPolicyError("parent directory is not accessible");
  }
  if (!parentStat.isDirectory()) throw new PathPolicyError("parent path must be a directory");

  const resolved = path.resolve(realParent, path.relative(parent, lexicalCandidate));
  assertAllowed(realRoot, resolved, protectedPaths);
  return resolved;
}
