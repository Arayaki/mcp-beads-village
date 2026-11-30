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

function insideOrSame(child, parent, platform) {
  const norm = (x) => (platform === 'win32' ? x.toLowerCase() : x);
  const sep = platform === 'win32' ? '\\' : '/';
  const c = norm(child), r = norm(parent);
  return c === r || c.startsWith(r.endsWith(sep) ? r : r + sep);
}

/**
 * PATH directories the repo can write to: anything under the CWD, and any
 * `node_modules/.bin` (npx prepends `<cwd>/node_modules/.bin` and those of all
 * parents to PATH). Skipped unless the CWD is the user's home itself.
 */
function repoControlled(dir, cwd, home, platform) {
  const winPath = platform === 'win32' ? path.win32 : path.posix;
  if (/(^|[\\/])node_modules[\\/]\.bin$/i.test(dir)) return true;
  if (!cwd || (home && winPath.resolve(cwd) === winPath.resolve(home))) return false;
  let real = dir;
  try { real = fs.realpathSync(dir); } catch (e) { /* missing dir: nothing to find there */ }
  let realCwd = cwd;
  try { realCwd = fs.realpathSync(cwd); } catch (e) { /* keep as given */ }
  return insideOrSame(real, realCwd, platform) || insideOrSame(winPath.resolve(dir), winPath.resolve(cwd), platform);
}

/**
 * Absolute path of `name` found on PATH, or null. Relative and empty PATH
 * entries, and directories the repo controls (see repoControlled), are ignored.
 * opts.cwd / opts.home override process.cwd() / os.homedir() (tests).
 */
function findExecutable(name, env = process.env, platform = process.platform, opts = {}) {
  const winPath = platform === 'win32' ? path.win32 : path.posix;
  const cwd = opts.cwd === undefined ? process.cwd() : opts.cwd;
  const home = opts.home === undefined ? os.homedir() : opts.home;
  const exts = platform === 'win32'
    ? [...(env.PATHEXT || '.COM;.EXE;.BAT;.CMD').split(';').filter(Boolean), '']
    : [''];
  const delim = platform === 'win32' ? ';' : ':';
  for (const raw of pathValue(env, platform).split(delim)) {
    const dir = platform === 'win32' ? raw.replace(/^"(.*)"$/, '$1') : raw;
    if (!dir || !winPath.isAbsolute(dir) || repoControlled(dir, cwd, home, platform)) continue;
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
    const exe = findExecutable(name, env, platform);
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

module.exports = { MIN_PYTHON, findExecutable, findPython, needsShell, runArgv, safePythonPath };
