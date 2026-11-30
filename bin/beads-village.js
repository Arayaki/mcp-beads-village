#!/usr/bin/env node
/**
 * Beads Village MCP Server - Cross-platform launcher
 *
 * Spawns the Python MCP server and forwards stdio.
 * Works on Windows, macOS, and Linux.
 *
 * Safety (audit D-02, D-07): the MCP client starts us with the project folder
 * as CWD, and that folder may be a hostile clone. So Python must never put
 * the CWD on sys.path (`-m` and `-c` both do), python is resolved to an
 * absolute path outside the CWD, and PYTHONPATH loses its relative entries.
 * The CWD is still the default workspace, passed explicitly as BEADS_WS.
 */

const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const { findPython, safePythonPath, trustedEnv, whyMissing } = require('./lib/exec.js');

// Handle --setup flag: run interactive setup wizard instead of MCP server
if (process.argv.includes('--setup')) {
    require('./setup.js').main();
    return;
}

const packageRoot = path.resolve(__dirname, '..');
const serverPath = path.join(packageRoot, 'beads_village', 'server.py');

if (!fs.existsSync(serverPath)) {
    console.error('Error: server.py not found at', serverPath);
    process.exit(1);
}

const python = findPython({ cwd: packageRoot });

if (!python) {
    console.error('Error: Python 3.10+ not found on PATH. Please install it');
    // a client started with a CWD that holds python: say which directory and why it was not used
    const why = whyMissing(process.platform === 'win32' ? ['python', 'python3', 'py'] : ['python3', 'python'], process.env, process.platform, { roots: [process.env.BEADS_WS] });
    if (why) console.error('  ' + why);
    console.error('  Windows: https://www.python.org/downloads/');
    console.error('  macOS:   brew install python3');
    console.error('  Linux:   apt install python3 / yum install python3');
    process.exit(1);
}

// Works on 3.10+ (`-P` needs 3.11). Drops the CWD entry, then puts the package first.
const BOOTSTRAP = [
    // Filter first: with -c, sys.path[0] is the CWD and even `import os` or
    // `import runpy` would load ./os.py or ./runpy.py from the repo (3.10 has
    // no frozen runpy; `sys` is built in and cannot be shadowed).
    'import sys',
    'root = sys.argv[1]',
    'sys.path[:] = [p for p in sys.path if p not in ("", ".")]',
    'sys.path.insert(0, root)',
    'import os, runpy',
    'sys.argv = [os.path.join(root, "beads_village", "server.py")]',
    'runpy.run_module("beads_village.server", run_name="__main__", alter_sys=True)',
].join('\n');

// PATH loses every directory the repo controls (relative entries, node_modules/.bin, anything under the CWD
// or BEADS_WS) before Python starts, so no child of the server finds a repo-planted br, bv or xterm (R14).
// Python applies the same rule again (beads_village/programs.py) for a server started without this launcher.
const env = trustedEnv({
    ...process.env,
    PYTHONUNBUFFERED: '1',
    PYTHONIOENCODING: 'utf-8'
}, process.platform, { roots: [process.env.BEADS_WS] });
const pythonPath = safePythonPath(process.env.PYTHONPATH);
if (pythonPath) env.PYTHONPATH = pythonPath; else delete env.PYTHONPATH;
if (!env.BEADS_WS) { try { env.BEADS_WS = process.cwd(); } catch (e) { /* deleted CWD: the server falls back to its own */ } }

const server = spawn(python.exe, ['-c', BOOTSTRAP, packageRoot], {
    stdio: ['pipe', 'pipe', 'inherit'],
    env,
    windowsHide: true
});

process.stdin.pipe(server.stdin);
server.stdout.pipe(process.stdout);

server.on('error', (err) => {
    console.error('Failed to start server:', err.message);
    process.exit(1);
});

server.on('close', (code) => {
    process.exit(code || 0);
});

process.on('SIGINT', () => {
    server.kill('SIGINT');
});

process.on('SIGTERM', () => {
    server.kill('SIGTERM');
});
