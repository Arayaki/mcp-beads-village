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
const WIN_ABS = /^[A-Za-z]:[\\/]/; // a drive path; a UNC share is a network place, not a trusted one
const WIN_VERBATIM = /^[\\/]{2}[?.][\\/]/; // \\?\C:\x and \\.\C:\x are C:\x
const NODE_BIN = /(^|[\\/])node_modules[\\/]\.bin$/i;

function safeCwd() { try { return process.cwd(); } catch (e) { return ''; } } // the CWD may have been deleted

function flavor(platform) { return platform === 'win32' ? path.win32 : path.posix; }

function isAbsolutePath(d, platform) {
  return platform === 'win32' ? WIN_ABS.test(d.replace(WIN_VERBATIM, '')) : d.startsWith('/');
}

/** `p` as one comparable spelling: separators folded, `..` resolved, no trailing separator, lower case on Windows. */
function norm(p, platform) {
  const fl = flavor(platform);
  let n;
  if (platform === 'win32') {
    // Windows drops trailing dots and spaces of a segment (`C:\repo.\tools` is `C:\repo\tools`)
    n = fl.normalize(p.replace(WIN_VERBATIM, '').split(/[\\/]/).map((x) => (x === '.' || x === '..' ? x : x.replace(/[. ]+$/, ''))).join('\\')).toLowerCase();
  } else {
    n = fl.normalize(p).replace(/^\/+/, '/');
  }
  const sep = platform === 'win32' ? /\\$/ : /\/$/;
  while (sep.test(n) && fl.dirname(n) !== n) n = n.slice(0, -1);
  return n;
}

/**
 * realpath, one component at a time like the OS does it: a `..` after a symlink leads out of the link's target,
 * not out of the link's parent (R14 break P3-2). Same as norm() when the file system is not this process's.
 */
function real(p, platform) {
  if (platform !== process.platform) return norm(p, platform);
  const fl = flavor(platform);
  const { root } = fl.parse(p);
  let cur = root;
  for (const comp of p.slice(root.length).split(platform === 'win32' ? /[\\/]+/ : /\/+/)) {
    if (!comp || comp === '.') continue;
    if (comp === '..') { cur = fl.dirname(cur); continue; }
    const cand = fl.join(cur, comp);
    try { cur = fs.realpathSync.native(cand); } catch (e) { cur = cand; }
  }
  return norm(cur, platform);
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
  const cwd = opts.cwd === undefined ? safeCwd() : opts.cwd;
  const home = opts.home === undefined ? os.homedir() : opts.home;
  const repo = repoRoots([cwd, ...(opts.roots || [])], home, platform);
  const delim = platform === 'win32' ? ';' : ':';
  const kept = [];
  for (const raw of pathValue.split(delim)) {
    const d = platform === 'win32' ? raw.replace(/^"(.*)"$/, '$1') : raw;
    if (!d || d.includes('\0') || !isAbsolutePath(d, platform)) continue;
    if (platform === 'win32' && d.replace(WIN_VERBATIM, '').slice(2).includes(':')) continue; // an alternate data stream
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
        // a link in a trusted directory that leads into the repo is the repo's program (R14 break P3-4)
        if (fs.lstatSync(candidate).isSymbolicLink() && trustedDirs(winPath.dirname(fs.realpathSync.native(candidate)), platform, opts).length === 0) continue;
        return candidate;
      } catch (e) { /* not here */ }
    }
  }
  return null;
}

/**
 * '' when no PATH entry trustedDirs dropped holds an executable called one of `names`. Else one sentence: where it
 * is and why it is not used. A client started with a CWD that holds the tools (/usr, /opt/homebrew) loses all of
 * them, and "not found" alone sends the user to install what is already there (R15 P3-4). The rule is not weakened.
 */
function whyMissing(names, env = process.env, platform = process.platform, opts = {}) {
  const winPath = flavor(platform);
  const cwd = opts.cwd === undefined ? safeCwd() : opts.cwd;
  const home = opts.home === undefined ? os.homedir() : opts.home;
  const exts = platform === 'win32' ? [...(env.PATHEXT || '.COM;.EXE;.BAT;.CMD').split(';').filter(Boolean), ''] : [''];
  const kept = new Set(trustedDirs(pathValue(env, platform), platform, opts));
  // a directory name shown in a message: no control, bidi or zero-width character, no backtick, bounded, no br command
  // (R17 P3-2; the same rule as `_plain` in beads_village/programs.py)
  const plain = (t) => {
    const s = String(t).replace(/[\x00-\x1f\x7f-\x9f\u00ad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\ufff9-\ufffb\uffa0\u{e0000}-\u{e007f}\u{e0100}-\u{e01ef}\u{110bd}\u{110cd}\u{13430}-\u{1343f}\u{1bca0}-\u{1bca3}\u{1d173}-\u{1d17a}]/gu, '?');
    if (/`\s*br\s|(?:^|\s)--(?:force|merge|import-only|flush-only|allow-stale|no-auto-import)(?=$|[\s=])/.test(s)) return `<a name of ${s.length} characters that reads like a br command>`;
    const q = s.replace(/`/g, "'");
    return q.length <= 200 ? q : '...' + q.slice(-197);
  };
  const where = [['the current directory', cwd], ...(opts.roots || []).map((r) => ['the workspace', r])];
  for (const raw of pathValue(env, platform).split(platform === 'win32' ? ';' : ':')) {
    const d = platform === 'win32' ? raw.replace(/^"(.*)"$/, '$1') : raw;
    if (!d || kept.has(d) || !isAbsolutePath(d, platform)) continue;
    const name = names.find((n) => exts.some((ext) => {
      try {
        const f = winPath.join(d, n + ext);
        if (!fs.statSync(f).isFile()) return false;
        if (platform !== 'win32') fs.accessSync(f, fs.constants.X_OK);
        return true;
      } catch (e) { return false; }
    }));
    if (!name) continue;
    const spelled = [norm(d, platform), real(d, platform)];
    for (const [label, r] of where) {
      if (r && repoRoots([r], home, platform).some((x) => spelled.some((s) => inside(s, x, platform)))) {
        return `\`${name}\` is in \`${plain(d)}\` on PATH, which is inside ${label} \`${plain(r)}\`, and a program inside the directory being served is never run. Start the client from the project folder, not from a directory that holds your tools.`;
      }
    }
    if (spelled.some((s) => NODE_BIN.test(s))) return `\`${name}\` is in \`${plain(d)}\` on PATH, a node_modules/.bin directory, and the programs a repo ships are never run.`;
  }
  return '';
}

/** Node refuses to spawn .cmd/.bat without a shell, and a shell is what we avoid. */
function needsShell(file, platform = process.platform) {
  return platform === 'win32' && /\.(cmd|bat)$/i.test(file);
}

/** Run `file` with argv; returns the spawnSync result (status null on failure). */
function runArgv(file, args, opts = {}) {
  // the child gets the PATH of trustedEnv, so a program it looks up by name is not the repo's (R14 break P2-1)
  const { roots, env, ...rest } = opts;
  return spawnSync(file, args, { shell: false, windowsHide: true, ...rest, env: trustedEnv(env || process.env, process.platform, { roots }) });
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

module.exports = { MIN_PYTHON, findExecutable, findPython, needsShell, runArgv, safePythonPath, trustedDirs, trustedEnv, whyMissing };
