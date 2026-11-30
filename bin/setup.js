#!/usr/bin/env node
/**
 * Beads Village Setup Wizard
 *
 * Interactive setup: install br (beads_rust), configure IDE (Claude Code/OpenCode),
 * install workflow skill, and initialize workspace.
 *
 * Usage: npx beads-village --setup [--yes]
 *   --yes   answer every confirmation with its default "go ahead" choice
 *           (br install: the first verified method; pip: yes). Still never
 *           overwrites a config file it cannot parse.
 *
 * Safety rules (audit D-01, D-03..D-07): nothing is piped to a shell, every
 * child process gets an argv array, programs are resolved to absolute paths
 * outside the CWD, installs are pinned, and config files are backed up and
 * written atomically (see bin/lib/).
 */

const fs = require('fs');
const path = require('path');
const readline = require('readline');
const os = require('os');
const { findExecutable, findPython, needsShell, runArgv } = require('./lib/exec.js');
const { ConfigError, mergeJsonFile } = require('./lib/config.js');
const br = require('./lib/br-install.js');

const PKG_VERSION = require('../package.json').version;
// Pinned: every written config starts exactly this release, not "latest" (D-05).
const NPX_PACKAGE = `beads-village@${PKG_VERSION}`;
// Same range as pyproject.toml (tests/test_sec_l4.py keeps them equal).
const TEXTUAL_SPEC = 'textual>=0.40.0,<9';

// ── ANSI colors (no deps) ──────────────────────────────────────────────────────
const C = {
  reset: '\x1b[0m',
  bold: '\x1b[1m',
  dim: '\x1b[2m',
  green: '\x1b[32m',
  yellow: '\x1b[33m',
  cyan: '\x1b[36m',
  red: '\x1b[31m',
};

function log(msg) { console.log(msg); }
function ok(msg)  { log(`${C.green}  ✓${C.reset} ${msg}`); }
function warn(msg){ log(`${C.yellow}  ⚠${C.reset} ${msg}`); }
function err(msg) { log(`${C.red}  ✗${C.reset} ${msg}`); }
function info(msg){ log(`${C.cyan}  ▸${C.reset} ${msg}`); }

// ── Prompts ────────────────────────────────────────────────────────────────────
// Lines are queued, so piped answers are not lost, and a closed stdin answers
// every later question with "" (the default) instead of hanging.
function createPrompter(input = process.stdin, output = process.stdout) {
  const rl = readline.createInterface({ input, output });
  const queue = [];
  let waiter = null;
  let closed = false;
  rl.on('line', (line) => {
    if (waiter) { const w = waiter; waiter = null; w(line); } else queue.push(line);
  });
  rl.on('close', () => {
    closed = true;
    if (waiter) { const w = waiter; waiter = null; w(''); }
  });
  return {
    close: () => rl.close(),
    line(text) {
      if (queue.length || closed) {
        output.write(`${text}\n`);
        return Promise.resolve(queue.length ? queue.shift() : '');
      }
      rl.setPrompt(text);
      rl.prompt();
      return new Promise((resolve) => { waiter = resolve; });
    },
  };
}

async function askChoice(p, question, options, defaultIdx = 0) {
  log('');
  log(`  ${C.bold}${question}${C.reset}`);
  options.forEach((opt, i) => {
    const marker = i === defaultIdx ? `${C.cyan}→${C.reset}` : ' ';
    const def = i === defaultIdx ? ` ${C.dim}(default)${C.reset}` : '';
    log(`  ${marker} ${i + 1}) ${opt.label}${def} ${C.dim}— ${opt.desc}${C.reset}`);
  });
  const answer = await p.line(`  Choice [${defaultIdx + 1}]: `);
  const idx = parseInt(answer, 10) - 1;
  return options[isNaN(idx) || idx < 0 || idx >= options.length ? defaultIdx : idx].value;
}

/** y/N question. `yes` mode answers true without asking. */
async function confirm(p, yes, question, defaultYes) {
  if (yes) return true;
  const answer = (await p.line(`  ${question} ${C.dim}[${defaultYes ? 'Y/n' : 'y/N'}]${C.reset}: `)).trim().toLowerCase();
  if (answer === '') return defaultYes;
  return answer === 'y' || answer === 'yes';
}

// ── Utilities ──────────────────────────────────────────────────────────────────
const isWindows = process.platform === 'win32';

function copyDirSync(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name);
    const destPath = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      copyDirSync(srcPath, destPath);
    } else if (entry.isFile()) {
      fs.copyFileSync(srcPath, destPath);
    }
  }
}

function isSymlink(p) {
  try { return fs.lstatSync(p).isSymbolicLink(); } catch (e) { return false; }
}

/** Run a located program without a shell. Returns true on exit code 0. */
function runOk(file, args, opts = {}) {
  if (needsShell(file)) return false;
  const r = runArgv(file, args, { stdio: 'pipe', ...opts });
  return r.status === 0;
}

function showSnippet(snippet) {
  log('');
  log('    Add this by hand:');
  JSON.stringify(snippet, null, 2).split('\n').forEach((l) => log(`      ${l}`));
  log('');
}

// ── Main ───────────────────────────────────────────────────────────────────────
async function installBackend(p, yes) {
  const bash = isWindows ? null : findExecutable('bash');
  const cargo = findExecutable('cargo');
  const d = br.describe();
  const manual = () => {
    warn(`br not installed. To install ${br.BR_VERSION} yourself:`);
    if (!isWindows) d.manual.forEach((l) => log(`    ${l}`));
    log(`    or: ${d.cargo}   (needs Rust: https://rustup.rs)`);
  };

  const options = [];
  if (bash) options.push({ label: `Verified installer ${br.BR_VERSION}`, desc: `runs:\n      ${d.script}`, value: 'script' });
  if (cargo) options.push({ label: `cargo install ${br.BR_VERSION}`, desc: `runs: ${d.cargo}`, value: 'cargo' });
  if (!options.length) { manual(); return; }
  options.push({ label: 'Skip', desc: 'print the commands, install br yourself', value: 'skip' });

  info(`br (beads_rust) is not installed. Pinned release: ${br.BR_VERSION} (${br.BR_COMMIT.slice(0, 12)})`);
  const choice = yes ? options[0].value : await askChoice(p, 'Install br now?', options, options.length - 1);
  if (choice === 'skip') { manual(); return; }

  let done = false;
  try {
    done = choice === 'script'
      ? await br.installWithScript({ bash })
      : br.installWithCargo(cargo);
  } catch (e) {
    err(`br install stopped: ${e.message}`);
  }
  if (findExecutable('br')) {
    ok('br installed successfully');
  } else if (done) {
    warn('br was installed but is not on PATH. The installer default is ~/.local/bin: add it to PATH');
  } else {
    manual();
  }
}

async function run() {
  const yes = process.argv.includes('--yes') || process.argv.includes('-y');

  log('');
  log(`${C.bold}${C.cyan}  ╔══════════════════════════════════╗${C.reset}`);
  log(`${C.bold}${C.cyan}  ║     Beads Village Setup Wizard   ║${C.reset}`);
  log(`${C.bold}${C.cyan}  ╚══════════════════════════════════╝${C.reset}`);
  log('');

  // ── Prerequisites ──
  if (!findExecutable('git')) {
    err('git is not installed. Please install git first.');
    process.exitCode = 1;
    return;
  }
  ok('git found');

  const p = createPrompter();

  try {
    // ── Backend (br / beads_rust) ──
    const backend = 'br';
    log('');
    if (findExecutable(backend)) {
      ok('br already installed');
    } else {
      await installBackend(p, yes);
    }

    // ── IDE ──
    const ide = await askChoice(p, 'Which IDE to configure?', [
      { label: 'Claude Code', desc: 'Config via .mcp.json or global settings', value: 'claude-code' },
      { label: 'OpenCode',    desc: 'Config via ~/.config/opencode/config.json', value: 'opencode' },
    ], 0);

    // ── Scope ──
    const scope = await askChoice(p, 'Install scope?', [
      { label: 'Project', desc: `Use current directory: ${process.cwd()}`, value: 'project' },
      { label: 'Global',  desc: 'Available in all projects', value: 'global' },
    ], 0);

    const absWorkspace = process.cwd();
    const defaultAgent = ide === 'claude-code' ? 'claude-code' : 'opencode';

    log('');
    info('Configuring...');

    // ── Write IDE config ──
    const mcpEntry = {
      command: 'npx',
      args: ['-y', NPX_PACKAGE],
      env: { BEADS_AGENT: defaultAgent },
    };

    if (scope === 'project') {
      mcpEntry.env.BEADS_WS = absWorkspace;
    }

    const writeConfig = async (file, patch, confineTo) => {
      if (!(await confirm(p, yes, `Update ${file}? (a backup is kept)`, true))) {
        warn(`Skipped ${file}`);
        showSnippet(patch);
        return;
      }
      let r;
      try {
        r = mergeJsonFile(file, patch, { confineTo });
      } catch (e) {
        if (e instanceof ConfigError) showSnippet(patch);
        throw e;
      }
      if (!r.changed) ok(`${r.path} already up to date`);
      else ok(`Config → ${r.path}${r.backup ? ` (backup: ${r.backup})` : ''}`);
    };

    if (ide === 'claude-code') {
      const claudeScope = scope === 'project' ? 'project' : 'user';
      const claude = findExecutable('claude');
      const envArgs = [];
      for (const [k, v] of Object.entries(mcpEntry.env)) envArgs.push('-e', `${k}=${v}`);
      let registered = false;

      if (claude && !needsShell(claude)) {
        // Remove existing entry first (ignore errors if not present)
        runOk(claude, ['mcp', 'remove', 'beads-village', '-s', claudeScope], { cwd: absWorkspace });
        registered = runOk(claude,
          ['mcp', 'add', ...envArgs, '-s', claudeScope, 'beads-village', '--', 'npx', '-y', NPX_PACKAGE],
          { cwd: absWorkspace });
        if (registered) ok(`Claude Code MCP registered (scope: ${claudeScope})`);
        else warn('claude mcp add failed');
      }

      if (!registered) {
        if (scope === 'project') {
          await writeConfig(path.join(absWorkspace, '.mcp.json'), { mcpServers: { 'beads-village': mcpEntry } }, absWorkspace);
        } else {
          // ~/.claude/settings.json is not read for MCP servers; ~/.claude.json is owned by Claude Code.
          warn('Could not register the global server with the claude CLI. Run this yourself:');
          const quoted = envArgs.map((a) => (a === '-e' ? a : `'${a}'`)).join(' ');
          log(`    claude mcp add ${quoted} -s user beads-village -- npx -y ${NPX_PACKAGE}`);
        }
      }
    } else {
      // OpenCode is always global (~/.config/opencode/config.json)
      const configPath = path.join(os.homedir(), '.config', 'opencode', 'config.json');
      const ocEntry = {
        type: 'local',
        command: ['npx', '-y', NPX_PACKAGE],
        environment: mcpEntry.env || {},
      };
      await writeConfig(configPath, { mcp: { 'beads-village': ocEntry } });
    }

    // ── Install skill ──
    const skillSrc = path.join(__dirname, '..', 'skills', 'beads-village');
    const skillDests = [];
    // Always install for the chosen IDE
    if (ide === 'claude-code') {
      skillDests.push(path.join(os.homedir(), '.claude', 'skills', 'beads-village'));
    } else {
      skillDests.push(path.join(os.homedir(), '.config', 'opencode', 'skills', 'beads-village'));
    }

    if (fs.existsSync(skillSrc)) {
      for (const dest of skillDests) {
        if (isSymlink(dest)) {
          warn(`${dest} is a symlink — not touching it`);
        } else if (await confirm(p, yes, `Install workflow skill to ${dest}${fs.existsSync(dest) ? ' (overwrites files with the same name)' : ''}?`, true)) {
          copyDirSync(skillSrc, dest);
          ok(`Workflow skill → ${dest}`);
        }
      }
    } else {
      warn('Skill files not found in package — skipping skill install');
    }

    // ── Optional Python dependency (dashboard only) ──
    log('');
    const python = findPython({ cwd: os.tmpdir() });
    if (!python) {
      warn(`Python 3.10+ not found — install it, then: python3 -m pip install '${TEXTUAL_SPEC}'`);
    } else {
      const pipArgs = ['-I', '-m', 'pip', 'install', '--quiet', TEXTUAL_SPEC];
      info(`Optional dashboard dependency (village_tui). Would run: ${python.exe} ${pipArgs.map((a) => (/[<>]/.test(a) ? `'${a}'` : a)).join(' ')}`);
      if (await confirm(p, yes, 'Install textual with pip now?', yes)) {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'beads-village-pip-'));
        try {
          if (runOk(python.exe, pipArgs, { cwd: dir })) ok('Python dependency installed (textual)');
          else warn(`Could not install textual. Run manually if needed: python3 -m pip install '${TEXTUAL_SPEC}'`);
        } finally {
          fs.rmSync(dir, { recursive: true, force: true });
        }
      }
    }

    // ── Init workspace (project scope only) ──
    if (scope === 'project') {
      const beadsDir = path.join(absWorkspace, '.beads');
      const brExe = findExecutable(backend);
      if (!fs.existsSync(beadsDir)) {
        if (!brExe) {
          warn(`${backend} is not installed — run "${backend} init" in your project once it is`);
        } else {
          info(`Initializing workspace with ${backend}...`);
          runArgv(brExe, ['init'], { cwd: absWorkspace, stdio: 'inherit' });
          if (fs.existsSync(beadsDir)) {
            ok('Workspace initialized');
          } else {
            warn(`${backend} init did not create .beads/ — run "${backend} init" manually in your project`);
          }
        }
      } else {
        ok('.beads/ already exists — skipping init');
      }
    } else {
      info(`Run "${backend} init" in each project to initialize beads`);
    }

    // ── Summary ──
    log('');
    log(`${C.bold}${C.green}  ╔══════════════════════════════════╗${C.reset}`);
    log(`${C.bold}${C.green}  ║          Setup Complete!         ║${C.reset}`);
    log(`${C.bold}${C.green}  ╚══════════════════════════════════╝${C.reset}`);
    log('');
    log(`  ${C.bold}Backend:${C.reset}   ${backend}`);
    log(`  ${C.bold}IDE:${C.reset}       ${ide}`);
    log(`  ${C.bold}Scope:${C.reset}     ${scope}${scope === 'project' ? ` (${absWorkspace})` : ''}`);
    log(`  ${C.bold}Server:${C.reset}    ${NPX_PACKAGE} (pinned; re-run --setup to upgrade)`);
    log(`  ${C.bold}Skill:${C.reset}     ${skillDests[0]}`);
    log('');
    log(`  ${C.dim}Next: Restart your IDE to activate beads-village MCP server.${C.reset}`);
    log('');
  } finally {
    p.close();
  }
}

function main() {
  return run().catch((e) => {
    if (e instanceof ConfigError) {
      err(`${e.message}`);
      log('  The config file was not changed. Fix it (or move it away) and run setup again.');
    } else {
      err(e.message);
    }
    process.exit(1);
  });
}

module.exports = { main, NPX_PACKAGE, TEXTUAL_SPEC };

if (require.main === module) main();
