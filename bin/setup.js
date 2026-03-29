#!/usr/bin/env node
/**
 * Beads Village Setup Wizard
 *
 * Interactive setup: install backend (br/bd), configure IDE (Claude Code/OpenCode),
 * install workflow skill, and initialize workspace.
 *
 * Usage: npx beads-village --setup
 */

const { execSync, spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const readline = require('readline');
const os = require('os');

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
function createRL() {
  return readline.createInterface({ input: process.stdin, output: process.stdout });
}

function ask(rl, question, defaultVal) {
  const suffix = defaultVal ? ` ${C.dim}[${defaultVal}]${C.reset}` : '';
  return new Promise(resolve => {
    rl.question(`  ${question}${suffix}: `, answer => {
      resolve(answer.trim() || defaultVal || '');
    });
  });
}

function askChoice(rl, question, options, defaultIdx = 0) {
  return new Promise(resolve => {
    log('');
    log(`  ${C.bold}${question}${C.reset}`);
    options.forEach((opt, i) => {
      const marker = i === defaultIdx ? `${C.cyan}→${C.reset}` : ' ';
      const def = i === defaultIdx ? ` ${C.dim}(default)${C.reset}` : '';
      log(`  ${marker} ${i + 1}) ${opt.label}${def} ${C.dim}— ${opt.desc}${C.reset}`);
    });
    rl.question(`  Choice [${defaultIdx + 1}]: `, answer => {
      const idx = parseInt(answer, 10) - 1;
      resolve(options[isNaN(idx) || idx < 0 || idx >= options.length ? defaultIdx : idx].value);
    });
  });
}

// ── Utilities ──────────────────────────────────────────────────────────────────
const isWindows = process.platform === 'win32';

function commandExists(cmd) {
  try {
    const check = isWindows ? `where ${cmd}` : `which ${cmd}`;
    execSync(check, { stdio: 'pipe' });
    return true;
  } catch { return false; }
}

function run(cmd, opts = {}) {
  try {
    return execSync(cmd, { stdio: 'inherit', ...opts });
  } catch (e) {
    return null;
  }
}

function mergeJSON(filePath, patch) {
  let existing = {};
  if (fs.existsSync(filePath)) {
    try { existing = JSON.parse(fs.readFileSync(filePath, 'utf8')); } catch {}
  }
  const merged = deepMerge(existing, patch);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, JSON.stringify(merged, null, 2) + '\n', 'utf8');
}

function deepMerge(target, source) {
  const result = { ...target };
  for (const key of Object.keys(source)) {
    if (source[key] && typeof source[key] === 'object' && !Array.isArray(source[key])
        && target[key] && typeof target[key] === 'object' && !Array.isArray(target[key])) {
      result[key] = deepMerge(target[key], source[key]);
    } else {
      result[key] = source[key];
    }
  }
  return result;
}

function copyDirSync(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name);
    const destPath = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      copyDirSync(srcPath, destPath);
    } else {
      fs.copyFileSync(srcPath, destPath);
    }
  }
}

// ── Main ───────────────────────────────────────────────────────────────────────
async function main() {
  log('');
  log(`${C.bold}${C.cyan}  ╔══════════════════════════════════╗${C.reset}`);
  log(`${C.bold}${C.cyan}  ║     Beads Village Setup Wizard   ║${C.reset}`);
  log(`${C.bold}${C.cyan}  ╚══════════════════════════════════╝${C.reset}`);
  log('');

  // ── Prerequisites ──
  if (!commandExists('git')) {
    err('git is not installed. Please install git first.');
    process.exit(1);
  }
  ok('git found');

  const rl = createRL();

  try {
    // ── Backend ──
    const backend = await askChoice(rl, 'Which beads backend?', [
      { label: 'br (Rust)', desc: 'Lightweight, fast, no CGO needed', value: 'br' },
      { label: 'bd (Go)',   desc: 'Full-featured, needs CGO/C compiler', value: 'bd' },
    ], 0);

    log('');
    if (commandExists(backend)) {
      ok(`${backend} already installed`);
    } else {
      info(`Installing ${backend}...`);
      if (backend === 'br') {
        if (!isWindows) {
          const result = run('curl -fsSL "https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/main/install.sh" | bash');
          if (!result && commandExists('cargo')) {
            info('curl install failed, trying cargo...');
            run('cargo install --git https://github.com/Dicklesworthstone/beads_rust.git');
          } else if (!result) {
            warn('Auto-install failed. Install manually:');
            log(`    curl -fsSL "https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/main/install.sh" | bash`);
            log(`    OR: cargo install --git https://github.com/Dicklesworthstone/beads_rust.git`);
          }
        } else {
          if (commandExists('cargo')) {
            run('cargo install --git https://github.com/Dicklesworthstone/beads_rust.git');
          } else {
            warn('Please install br manually:');
            log('    Install Rust from https://rustup.rs then run:');
            log('    cargo install --git https://github.com/Dicklesworthstone/beads_rust.git');
          }
        }
      } else {
        const result = run('npm install -g @beads/bd');
        if (!result && commandExists('go')) {
          info('npm install failed, trying go install...');
          run('go install github.com/steveyegge/beads/cmd/bd@latest');
        } else if (!result) {
          warn('Auto-install failed. Install manually:');
          log('    npm install -g @beads/bd');
          log('    OR: go install github.com/steveyegge/beads/cmd/bd@latest');
        }
      }
      if (commandExists(backend)) {
        ok(`${backend} installed successfully`);
      }
    }

    // ── IDE ──
    const ide = await askChoice(rl, 'Which IDE to configure?', [
      { label: 'Claude Code', desc: 'Config via .mcp.json in project', value: 'claude-code' },
      { label: 'OpenCode',    desc: 'Config via ~/.config/opencode/config.json', value: 'opencode' },
    ], 0);

    // ── Workspace ──
    log('');
    const workspace = await ask(rl, 'Workspace path', process.cwd());
    const absWorkspace = path.resolve(workspace);

    // ── Agent name ──
    const defaultAgent = ide === 'claude-code' ? 'claude-code' : 'opencode';
    const agentName = await ask(rl, 'Agent name', defaultAgent);

    log('');
    info('Configuring...');

    // ── Write IDE config ──
    if (ide === 'claude-code') {
      const mcpPath = path.join(absWorkspace, '.mcp.json');
      mergeJSON(mcpPath, {
        mcpServers: {
          'beads-village': {
            command: 'npx',
            args: ['-y', 'beads-village'],
            env: {
              BEADS_AGENT: agentName,
              BEADS_WS: absWorkspace,
            },
          },
        },
      });
      ok(`Claude Code config written to ${mcpPath}`);
    } else {
      const configPath = path.join(os.homedir(), '.config', 'opencode', 'config.json');
      mergeJSON(configPath, {
        mcp: {
          'beads-village': {
            type: 'local',
            command: ['npx', '-y', 'beads-village'],
            env: {
              BEADS_AGENT: agentName,
              BEADS_WS: absWorkspace,
            },
          },
        },
      });
      ok(`OpenCode config written to ${configPath}`);
    }

    // ── Install skill ──
    const skillSrc = path.join(__dirname, '..', 'skills', 'beads-village-workflow');
    let skillDest;
    if (ide === 'claude-code') {
      skillDest = path.join(os.homedir(), '.claude', 'skills', 'beads-village-workflow');
    } else {
      skillDest = path.join(os.homedir(), '.config', 'opencode', 'skills', 'beads-village-workflow');
    }

    if (fs.existsSync(skillSrc)) {
      copyDirSync(skillSrc, skillDest);
      ok(`Workflow skill installed to ${skillDest}`);
    } else {
      warn('Skill files not found in package — skipping skill install');
    }

    // ── Init workspace ──
    const beadsDir = path.join(absWorkspace, '.beads');
    if (!fs.existsSync(beadsDir)) {
      info(`Initializing workspace with ${backend}...`);
      run(`${backend} init`, { cwd: absWorkspace });
      if (fs.existsSync(beadsDir)) {
        ok('Workspace initialized');
      } else {
        warn(`${backend} init did not create .beads/ — you may need to run it manually`);
      }
    } else {
      ok('.beads/ already exists — skipping init');
    }

    // ── Summary ──
    log('');
    log(`${C.bold}${C.green}  ╔══════════════════════════════════╗${C.reset}`);
    log(`${C.bold}${C.green}  ║          Setup Complete!         ║${C.reset}`);
    log(`${C.bold}${C.green}  ╚══════════════════════════════════╝${C.reset}`);
    log('');
    log(`  ${C.bold}Backend:${C.reset}   ${backend}`);
    log(`  ${C.bold}IDE:${C.reset}       ${ide}`);
    log(`  ${C.bold}Workspace:${C.reset} ${absWorkspace}`);
    log(`  ${C.bold}Agent:${C.reset}     ${agentName}`);
    log(`  ${C.bold}Skill:${C.reset}     ${skillDest}`);
    log('');
    log(`  ${C.dim}Next: Restart your IDE to activate beads-village MCP server.${C.reset}`);
    log('');

  } finally {
    rl.close();
  }
}

main().catch(e => {
  err(e.message);
  process.exit(1);
});
