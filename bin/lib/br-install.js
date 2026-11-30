'use strict';
/**
 * Pinned, verified install of `br` (beads_rust) (audit D-01).
 *
 * The old wizard fetched a moving branch's install script and piped it to a
 * shell with no prompt. Now:
 *  - the version, commit and installer checksum are constants below;
 *  - the script is downloaded by node, its sha256 is checked, and only then it
 *    is written to a private temp folder and run (never piped to a shell);
 *  - the installer gets flags that stop it from installing `gum` with sudo,
 *    from adding skills and from editing rc files (we never pass --easy-mode);
 *  - cargo (if used) is pinned to the commit with --locked;
 *  - cargo runs in the user's home, never in the project (it reads
 *    `.cargo/config.toml` from the CWD upward and can run programs), and not
 *    in /tmp (another user could plant /tmp/.cargo/config.toml).
 *
 * shortcut: the checksum covers install.sh only. The script then downloads the
 * release binary and checks it against a .sha256 from the same release; that
 * trust in GitHub's release assets remains. Upgrade: pass --checksum <sha> per platform.
 *
 * Bumping br: change the version, commit and checksum together.
 * tests/test_sec_l4.py checks their format and that no `main` URL comes back.
 */

const crypto = require('crypto');
const fs = require('fs');
const https = require('https');
const os = require('os');
const path = require('path');
const { runArgv } = require('./exec.js');

const BR_VERSION = 'v0.7.6';
const BR_COMMIT = 'ad4212f562ca59864946b8620c1361f0933ee4a8';
// sha256 of install.sh at BR_COMMIT.
const BR_INSTALLER_SHA256 = '702b654f0740d648c9bbe9ae71f551e206fbdf223e25caa58aee00ec03c1ab9f';
const BR_REPO = 'https://github.com/Dicklesworthstone/beads_rust.git';
const BR_INSTALLER_URL =
  `https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/${BR_COMMIT}/install.sh`;

const INSTALLER_FLAGS = ['--version', BR_VERSION, '--no-gum', '--skip-skills'];
const CARGO_ARGS = ['install', '--git', BR_REPO, '--rev', BR_COMMIT, '--locked'];

function sha256(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

/** GET an https URL into a Buffer. 200 only, no redirects, size and time capped. */
function fetchBuffer(url, { maxBytes = 1 << 20, timeoutMs = 20000 } = {}) {
  return new Promise((resolve, reject) => {
    if (!/^https:\/\//.test(url)) return reject(new Error('only https URLs are allowed'));
    const req = https.get(url, { timeout: timeoutMs }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        return reject(new Error(`download failed: HTTP ${res.statusCode}`));
      }
      const chunks = [];
      let size = 0;
      res.on('data', (c) => {
        size += c.length;
        if (size > maxBytes) { req.destroy(new Error('download too large')); return; }
        chunks.push(c);
      });
      res.on('end', () => resolve(Buffer.concat(chunks)));
      res.on('error', reject);
    });
    req.on('timeout', () => req.destroy(new Error('download timed out')));
    req.on('error', reject);
  });
}

/** Download `url` and return it only if its sha256 equals `expected`. */
async function fetchVerified(url, expected, fetch = fetchBuffer) {
  const buf = await fetch(url);
  const got = sha256(buf);
  if (got !== String(expected).toLowerCase()) {
    throw new Error(`checksum mismatch for ${url}: expected ${expected}, got ${got}`);
  }
  return buf;
}

/** The exact commands we would run, as text for the prompt and for manual use. */
function describe() {
  return {
    script: `download ${BR_INSTALLER_URL}\n` +
      `      check sha256 = ${BR_INSTALLER_SHA256}\n` +
      `      bash <that file> ${INSTALLER_FLAGS.join(' ')}`,
    cargo: `cargo install --git ${BR_REPO} --rev ${BR_COMMIT} --locked`,
    // mktemp: a fixed /tmp name can be pre-created or swapped by another user.
    // macOS has no sha256sum: use `shasum -a 256 -c -` there.
    manual: [
      'd=$(mktemp -d)',
      `curl -fsSL -o "$d/install.sh" ${BR_INSTALLER_URL}`,
      `echo "${BR_INSTALLER_SHA256}  $d/install.sh" | sha256sum -c -`,
      `bash "$d/install.sh" ${INSTALLER_FLAGS.join(' ')}`,
    ],
  };
}

function withTempDir(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'beads-village-br-'));
  try { return fn(dir); } finally { fs.rmSync(dir, { recursive: true, force: true }); }
}

/** Verified installer script. `deps.fetch` and `deps.bash` exist so tests need no network or bash. */
async function installWithScript(deps = {}) {
  const buf = await fetchVerified(BR_INSTALLER_URL, BR_INSTALLER_SHA256, deps.fetch);
  const bash = deps.bash;
  if (!bash) throw new Error('bash not found');
  return withTempDir((dir) => {
    const script = path.join(dir, 'install.sh');
    fs.writeFileSync(script, buf, { mode: 0o600 });
    const r = runArgv(bash, [script, ...INSTALLER_FLAGS], { cwd: dir, stdio: 'inherit' });
    return r.status === 0;
  });
}

function installWithCargo(cargo) {
  const r = runArgv(cargo, CARGO_ARGS, { cwd: os.homedir(), stdio: 'inherit' });
  return r.status === 0;
}

module.exports = {
  BR_VERSION, BR_COMMIT, BR_INSTALLER_SHA256, BR_INSTALLER_URL, BR_REPO,
  INSTALLER_FLAGS, CARGO_ARGS,
  describe, fetchBuffer, fetchVerified, installWithScript, installWithCargo, withTempDir,
};
