'use strict';
// R16 (reverify-r15 P3-4): a CWD that holds the tools removes them, and the error says which directory and why.
// Run: node --test tests/js/*.test.js
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const root = path.join(__dirname, '..', '..');
const { findExecutable, whyMissing } = require(path.join(root, 'bin', 'lib', 'exec.js'));

function tmp() { return fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'r16-js-'))); }
function exe(dir, name, body = '#!/bin/sh\nexit 0\n') {
  fs.mkdirSync(dir, { recursive: true });
  const f = path.join(dir, name);
  fs.writeFileSync(f, body, { mode: 0o755 });
  return f;
}

test('whyMissing names the directory and the current directory', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  exe(path.join(cwd, 'bin'), 'python3');
  const opts = { cwd, home: '/nope' };
  const env = { PATH: path.join(cwd, 'bin') };
  assert.strictEqual(findExecutable('python3', env, 'linux', opts), null); // the rule is not weakened
  const why = whyMissing(['python3', 'python'], env, 'linux', opts);
  assert.ok(why.includes(path.join(cwd, 'bin')) && why.includes('current directory') && why.includes(cwd), why);
});

test('whyMissing names the workspace and a node_modules/.bin', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  const ws = tmp();
  exe(path.join(ws, 'tools'), 'br');
  assert.match(whyMissing(['br'], { PATH: path.join(ws, 'tools') }, 'linux', { cwd, home: '/nope', roots: [ws] }), /workspace/);
  exe(path.join(cwd, 'node_modules', '.bin'), 'br');
  assert.match(whyMissing(['br'], { PATH: path.join(cwd, 'node_modules', '.bin') }, 'linux', { cwd: tmp(), home: '/nope' }), /node_modules\/\.bin/);
});

test('whyMissing is empty when nothing was dropped, when the file is not executable, and for a name that is nowhere', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  assert.strictEqual(whyMissing(['br'], { PATH: tmp() }, 'linux', { cwd, home: '/nope' }), '');
  fs.mkdirSync(path.join(cwd, 'bin'));
  fs.writeFileSync(path.join(cwd, 'bin', 'br'), 'x', { mode: 0o644 });
  assert.strictEqual(whyMissing(['br'], { PATH: path.join(cwd, 'bin') }, 'linux', { cwd, home: '/nope' }), '');
});

test('whyMissing shows a hostile directory name without control characters', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  exe(path.join(cwd, 'b\x1b[2Jin'), 'br');
  const why = whyMissing(['br'], { PATH: path.join(cwd, 'b\x1b[2Jin') }, 'linux', { cwd, home: '/nope' });
  assert.ok(why && !/[\x00-\x1f\x7f]/.test(why), JSON.stringify(why));
});

test('the launcher started in a directory that holds python says where python is and why it is not used', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  const shim = exe(path.join(cwd, 'bin'), 'python3', '#!/bin/sh\necho "3 12"\n');
  const r = spawnSync(process.execPath, [path.join(root, 'bin', 'beads-village.js')], {
    cwd, env: { PATH: path.dirname(shim), HOME: tmp() }, input: '', timeout: 30000, encoding: 'utf8',
  });
  assert.strictEqual(r.status, 1, r.stderr);
  assert.ok(r.stderr.includes('Python 3.10+ not found'), r.stderr);
  assert.ok(r.stderr.includes(path.dirname(shim)) && r.stderr.includes('current directory'), r.stderr);
});

test('the launcher with no python anywhere keeps the plain message', { skip: process.platform === 'win32' }, () => {
  const r = spawnSync(process.execPath, [path.join(root, 'bin', 'beads-village.js')], {
    cwd: tmp(), env: { PATH: tmp(), HOME: tmp() }, input: '', timeout: 30000, encoding: 'utf8',
  });
  assert.strictEqual(r.status, 1);
  assert.ok(r.stderr.includes('Python 3.10+ not found') && !r.stderr.includes('current directory'), r.stderr);
});

test('whyMissing shows bidi and zero-width characters in a directory name as ? and names no br command (R17 P3-2)', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  for (const name of ['u\u202eexe.gnp', 'z\u200bw', 'p\u2066q']) {
    exe(path.join(cwd, name), 'br');
    const why = whyMissing(['br'], { PATH: path.join(cwd, name) }, 'linux', { cwd, home: '/nope' });
    assert.ok(why && !/[\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/.test(why), JSON.stringify(why));
  }
  exe(path.join(cwd, 'q`br sync --force`'), 'br');
  const why = whyMissing(['br'], { PATH: path.join(cwd, 'q`br sync --force`') }, 'linux', { cwd, home: '/nope' });
  assert.ok(why && !why.includes('sync --force'), JSON.stringify(why));
});

test('whyMissing does not take a legitimate directory for a br command and keeps the tail of a long one (R18 break P3-4)', { skip: process.platform === 'win32' }, () => {
  const cwd = tmp();
  const hooks = path.join(cwd, 'git--force-hooks');
  exe(hooks, 'br');
  const why = whyMissing(['br'], { PATH: hooks }, 'linux', { cwd, home: '/nope' });
  assert.ok(why.includes('git--force-hooks'), why);
  const odd = path.join(cwd, 'a\u061cb\u{e0041}c');
  exe(odd, 'br');
  const why2 = whyMissing(['br'], { PATH: odd }, 'linux', { cwd, home: '/nope' });
  assert.ok(why2 && !/[\u061c\u{e0041}]/u.test(why2), why2);
});
