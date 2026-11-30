'use strict';
/**
 * Resolve and run executables without a shell and without the current
 * directory (audit D-03, D-06, D-07).
 *
 * Why: a bare `python` or `claude` is looked up by the OS. On Windows libuv
 * searches the CWD first, so a hostile repo can plant `python.exe` in it. We
 * walk PATH ourselves, take only absolute entries, and spawn the absolute
 * path with an argv array. Nothing here builds a shell string.
 */

const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const MIN_PYTHON = [3, 10];

function pathValue(env, platform) {
  if (platform !== 'win32') return env.PATH || '';
  const key = Object.keys(env).find((k) => k.toLowerCase() === 'path');
  return key ? env[key] || '' : '';
}

// The one rule for where a program may come from (R14, reverify-r13 P2-1; audit B-1, D-02). Python holds
// the same rule in beads_village/programs.py; tests/trusted_dirs_table.json is the table both are tested
// against. A PATH directory is dropped when it is empty or relative, a node_modules/.bin (npx and npm exec
// put <cwd>/node_modules/.bin and those of every parent first), or inside a directory the repo controls:
// the CWD and the workspace, after resolving symlinks. A "repo directory" that is the user's home, contains
// it, or is a filesystem root is not one: a client started from ~ or / has no repo there.
//
// shortcut: names are compared as text after realpath; a case-insensitive file system that spells a
// directory in another case than the CWD (macOS) is not folded. Upgrade when someone hits it.
const WIN_ABS = /^(?:[A-Za-z]:[\\/]|[\\/]{2}[^\\/]+[\\/][^\\/]+)/;
const NODE_BIN = /(^|[\\/])node_modules[\\/]\.bin$/i;

function flavor(platform) { return platform === 'win32' ? path.win32 : path.posix; }

function isAbsolutePath(d, platform) {
  return platform === 'win32' ? WIN_ABS.test(d) : d.startsWith('/');
}

/** `p` as one comparable spelling: separators folded, `..` resolved, no trailing separator, lower case on Windows. */
function norm(p, platform) {
  const fl = flavor(platform);
  let n = fl.normalize(p);
  while (/[\\/]$/.test(n) && fl.dirname(n) !== n) n = n.slice(0, -1);
  return platform === 'win32' ? n.toLowerCase() : n;
}

/** realpath when the file system is the one this process runs on, else the same as norm(). */
function real(p, platform) {
  if (platform === process.platform) {
    try { return norm(fs.realpathSync(p), platform); } catch (e) { /* missing: nothing to find there */ }
  }
  return norm(p, platform);
}

function inside(child, parent, platform) {
  const sep = platform === 'win32' ? '\\' : '/';
  return child === parent || child.startsWith(parent.endsWith(sep) ? parent : parent + sep);
}

function repoRoots(roots, home, platform) {
  const fl = flavor(platform);
  const h = home && isAbsolutePath(home, platform) ? [norm(home, platform), real(home, platform)] : [];
  const out = [];
  for (const r of roots) {
    if (!r || !isAbsolutePath(r, platform)) continue;
    for (const s of new Set([norm(r, platform), real(r, platform)])) {
      if (fl.dirname(s) === s || h.some((x) => inside(x, s, platform))) continue;
      out.push(s);
    }
  }
  return out;
}

/**
 * The directories of `pathValue` a program may be taken from.
 * opts: cwd (default process.cwd()), roots (the workspace and other repo directories), home (default os.homedir()).
 */
function trustedDirs(pathValue, platform = process.platform, opts = {}) {
  const cwd = opts.cwd === undefined ? process.cwd() : opts.cwd;
  const home = opts.home === undefined ? os.homedir() : opts.home;
  const repo = repoRoots([cwd, ...(opts.roots || [])], home, platform);
  const delim = platform === 'win32' ? ';' : ':';
  const kept = [];
  for (const raw of pathValue.split(delim)) {
    const d = platform === 'win32' ? raw.replace(/^"(.*)"$/, '$1') : raw;
    if (!d || d.includes('\0') || !isAbsolutePath(d, platform)) continue;
    const lexical = norm(d, platform);
    const r = real(d, platform);
    if (NODE_BIN.test(lexical) || NODE_BIN.test(r)) continue;
    if (repo.some((x) => inside(lexical, x, platform) || inside(r, x, platform))) continue;
    kept.push(d);
  }
  return kept;
}

/**
 * `env` with PATH reduced to trustedDirs (the key keeps its spelling: `Path` on Windows). Every child
 * process is started with this, so none of them finds a repo-planted program (R14 P2-1).
 */
function trustedEnv(env = process.env, platform = process.platform, opts = {}) {
  const out = { ...env };
  const key = platform === 'win32' ? Object.keys(out).find((k) => k.toLowerCase() === 'path') || 'PATH' : 'PATH';
  out[key] = trustedDirs(pathValue(env, platform), platform, opts).join(platform === 'win32' ? ';' : ':');
  return out;
}

/**
 * Absolute path of `name` found on PATH, or null. Only directories trustedDirs keeps are searched.
 * opts.cwd / opts.home / opts.roots override process.cwd() / os.homedir() (tests).
 */
function findExecutable(name, env = process.env, platform = process.platform, opts = {}) {
  const winPath = flavor(platform);
  const exts = platform === 'win32'
    ? [...(env.PATHEXT || '.COM;.EXE;.BAT;.CMD').split(';').filter(Boolean), '']
    : [''];
  for (const dir of trustedDirs(pathValue(env, platform), platform, opts)) {
    for (const ext of exts) {
      const candidate = winPath.join(dir, name + ext);
      try {
        if (!fs.statSync(candidate).isFile()) continue;
        if (platform !== 'win32') fs.accessSync(candidate, fs.constants.X_OK);
        return candidate;
      } catch (e) { /* not here */ }
    }
  }
  return null;
}

/** Node refuses to spawn .cmd/.bat without a shell, and a shell is what we avoid. */
function needsShell(file, platform = process.platform) {
  return platform === 'win32' && /\.(cmd|bat)$/i.test(file);
}

/** Run `file` with argv; returns the spawnSync result (status null on failure). */
function runArgv(file, args, opts = {}) {
  return spawnSync(file, args, { shell: false, windowsHide: true, ...opts });
}

const PROBE = 'import sys; print(sys.version_info[0], sys.version_info[1])';

/**
 * First python on PATH that is >= 3.10, as {exe, version}. `-I` keeps the probe
 * from importing anything out of the CWD. Returns null when none qualifies.
 */
function findPython(opts = {}) {
  const env = opts.env || process.env;
  const platform = opts.platform || process.platform;
  const cwd = opts.cwd || os.tmpdir();
  const names = platform === 'win32' ? ['python', 'python3', 'py'] : ['python3', 'python'];
  for (const name of names) {
    const exe = findExecutable(name, env, platform, { roots: [env.BEADS_WS] });
    if (!exe || needsShell(exe, platform)) continue;
    const r = runArgv(exe, ['-I', '-c', PROBE], { cwd, env, encoding: 'utf8', timeout: 15000 });
    if (r.status !== 0 || typeof r.stdout !== 'string') continue;
    const m = /^(\d+) (\d+)\s*$/.exec(r.stdout);
    if (!m) continue;
    const version = [Number(m[1]), Number(m[2])];
    if (version[0] > MIN_PYTHON[0] || (version[0] === MIN_PYTHON[0] && version[1] >= MIN_PYTHON[1])) {
      return { exe, version };
    }
  }
  return null;
}

/** PYTHONPATH with relative and empty entries removed (an empty entry means the CWD). */
function safePythonPath(value, platform = process.platform) {
  const delim = platform === 'win32' ? ';' : ':';
  const isAbs = platform === 'win32' ? path.win32.isAbsolute : path.posix.isAbsolute;
  return (value || '').split(delim).filter((p) => p && isAbs(p)).join(delim);
}

module.exports = { MIN_PYTHON, findExecutable, findPython, needsShell, runArgv, safePythonPath, trustedDirs, trustedEnv };
