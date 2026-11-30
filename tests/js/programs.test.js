'use strict';
// R14 (reverify-r13 P2-1): the one trusted-program rule of bin/lib/exec.js, against the table that
// beads_village/programs.py is tested with (tests/test_sec_r14.py). Run: node --test tests/js/*.test.js
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const root = path.join(__dirname, '..', '..');
const { findExecutable, trustedDirs, trustedEnv, runArgv } = require(path.join(root, 'bin', 'lib', 'exec.js'));
const { cases } = require(path.join(root, 'tests', 'trusted_dirs_table.json'));

function tmp() { return fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'r14-js-'))); }
function exe(dir, name, body = '#!/bin/sh\nexit 0\n') {
  fs.mkdirSync(dir, { recursive: true });
  const f = path.join(dir, name);
  fs.writeFileSync(f, body, { mode: 0o755 });
  return f;
}

for (const c of cases) {
  test(`table: ${c.platform}: ${c.name}`, () => {
    const got = trustedDirs(c.path, c.platform, { cwd: c.cwd, home: c.home, roots: c.roots });
    assert.deepStrictEqual(got, c.keep);
  });
}

test('the table has both platforms and enough cases to mean something', () => {
  assert.deepStrictEqual([...new Set(cases.map((c) => c.platform))].sort(), ['linux', 'win32']);
  assert.ok(cases.length >= 25);
});

test('findExecutable never returns <ws>/node_modules/.bin/br or <cwd>/tools/br, and finds the system br', () => {
  const cwd = tmp();
  const ws = path.join(cwd, 'ws');
  const system = exe(path.join(tmp(), 'bin'), 'br');
  exe(path.join(ws, 'node_modules', '.bin'), 'br');
  exe(path.join(cwd, 'tools'), 'br');
  exe(path.join(cwd, 'node_modules', '.bin'), 'br');
  const p = [path.join(ws, 'node_modules', '.bin'), path.join(cwd, 'tools'), path.join(cwd, 'node_modules', '.bin'), path.dirname(system)].join(':');
  const opts = { cwd, home: '/nope', roots: [ws] };
  assert.strictEqual(findExecutable('br', { PATH: p }, 'linux', opts), system);
  assert.strictEqual(findExecutable('br', { PATH: p.split(':').slice(0, 3).join(':') }, 'linux', opts), null);
});

test('mutation: with the rule off the planted br is found (the test above bites)', () => {
  const cwd = tmp();
  const planted = exe(path.join(cwd, 'tools'), 'br');
  // home = cwd turns the cwd rule off, the same way a removed rule would
  assert.strictEqual(findExecutable('br', { PATH: path.dirname(planted) }, 'linux', { cwd, home: cwd }), planted);
  assert.strictEqual(findExecutable('br', { PATH: path.dirname(planted) }, 'linux', { cwd, home: '/nope' }), null);
});

test('trustedEnv filters PATH, keeps the rest, and keeps the spelling of the key on Windows', () => {
  const cwd = tmp();
  const env = { PATH: `.:${cwd}/tools:${cwd}/node_modules/.bin:/usr/bin`, KEEP: '1' };
  assert.deepStrictEqual(trustedEnv(env, 'linux', { cwd, home: '/nope' }), { PATH: '/usr/bin', KEEP: '1' });
  const w = trustedEnv({ Path: 'C:\\repo\\node_modules\\.bin;C:\\Windows', X: '1' }, 'win32', { cwd: 'C:\\repo', home: 'C:\\Users\\u' });
  assert.deepStrictEqual(w, { Path: 'C:\\Windows', X: '1' });
  assert.deepStrictEqual(env.PATH.split(':').length, 4); // the input is not changed
});

test('the launcher starts python with the filtered PATH (a shim records what it was given)', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  const out = path.join(tmp(), 'path.txt');
  const shim = exe(path.join(tmp(), 'bin'), 'python3',
    `#!/bin/sh\nif [ "$1" = "-I" ]; then echo "3 12"; exit 0; fi\nprintf '%s' "$PATH" > ${out}\nexit 0\n`);
  const planted = path.join(cwd, 'node_modules', '.bin');
  fs.mkdirSync(planted, { recursive: true });
  const r = spawnSync(process.execPath, [path.join(root, 'bin', 'beads-village.js')], {
    cwd,
    env: { PATH: [planted, '.', path.join(cwd, 'tools'), path.dirname(shim), '/usr/bin'].join(':'), HOME: tmp() },
    input: '',
    timeout: 30000,
  });
  assert.strictEqual(r.status, 0, String(r.stderr));
  const seen = fs.readFileSync(out, 'utf8').split(':');
  assert.deepStrictEqual(seen, [path.dirname(shim), '/usr/bin']);
});

test('break P3-2: <symlink>/../dir leads where the OS leads, into the repo', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  fs.mkdirSync(path.join(cwd, 'tools'));
  fs.mkdirSync(path.join(cwd, 'bin'));
  const lnk = path.join(tmp(), 'lnk');
  fs.symlinkSync(path.join(cwd, 'tools'), lnk); // <lnk>/.. is <cwd>
  assert.deepStrictEqual(trustedDirs(`${lnk}/../bin`, 'linux', { cwd, home: '/nope' }), []);
});

test('break P3-4: a link named like the program that leads into the repo is not found', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  const evil = exe(path.join(cwd, 'evil'), 'br');
  const sys = tmp();
  fs.symlinkSync(evil, path.join(sys, 'br'));
  assert.strictEqual(findExecutable('br', { PATH: sys }, 'linux', { cwd, home: '/nope' }), null);
  const fine = exe(tmp(), 'real');
  const sys2 = tmp();
  fs.symlinkSync(fine, path.join(sys2, 'br'));
  assert.strictEqual(findExecutable('br', { PATH: sys2 }, 'linux', { cwd, home: '/nope' }), path.join(sys2, 'br'));
});

test('break P3-5: a deleted CWD does not throw', { skip: process.platform === 'win32' }, () => {
  const r = spawnSync(process.execPath, ['-e', `
    const fs = require('fs'), os = require('os'), path = require('path');
    const d = fs.mkdtempSync(path.join(os.tmpdir(), 'gone-'));
    process.chdir(d); fs.rmdirSync(d);
    const { trustedDirs } = require(${JSON.stringify(path.join(root, 'bin', 'lib', 'exec.js'))});
    console.log(JSON.stringify(trustedDirs('/usr/bin:rel', 'linux', {})));
  `], { encoding: 'utf8' });
  assert.strictEqual(r.status, 0, r.stderr);
  assert.strictEqual(r.stdout.trim(), '["/usr/bin"]');
});

test('break P2-1: runArgv children get the filtered PATH (setup.js runs cargo, bash, br this way)', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  const planted = path.join(cwd, 'node_modules', '.bin');
  fs.mkdirSync(planted, { recursive: true });
  const old = process.cwd();
  process.chdir(cwd);
  try {
    const r = runArgv('/bin/sh', ['-c', 'printf %s "$PATH"'], { encoding: 'utf8', env: { PATH: `${planted}:.:/usr/bin` } });
    assert.strictEqual(r.stdout, '/usr/bin');
    const r2 = runArgv('/bin/sh', ['-c', 'printf %s "$PATH"'], { encoding: 'utf8', env: { PATH: `${planted}:/usr/bin` }, roots: ['/usr'] });
    assert.strictEqual(r2.stdout, ''); // the workspace root is honoured too
  } finally { process.chdir(old); }
});

test('break 2 P3: a backslash is a file-name character on POSIX (a link named a\\b into the repo is followed)', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  fs.mkdirSync(path.join(cwd, 'tools'));
  const lnk = path.join(tmp(), 'a\\b');
  fs.symlinkSync(path.join(cwd, 'tools'), lnk);
  assert.deepStrictEqual(trustedDirs(lnk, 'linux', { cwd, home: '/nope' }), []);
});
