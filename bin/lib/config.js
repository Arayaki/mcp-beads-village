'use strict';
/**
 * Safe merge of one entry into a user's JSON config (audit D-04).
 *
 * The old code treated an unparsable file as `{}` and wrote it back, which
 * destroyed JSONC files and anything with a stray comma. Rules now:
 *  - a file we cannot parse, or whose shape we would have to overwrite, is a
 *    ConfigError and nothing is written;
 *  - an existing file is copied to `<file>.bak-<timestamp>` first;
 *  - the write goes to a temp file in the same folder, then `rename`;
 *  - a symlinked config is written through the link, not replaced by a file.
 */

const fs = require('fs');
const path = require('path');

class ConfigError extends Error {}

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

/** Merge `source` into `target`; refuse to replace a non-object user value with an object. */
function deepMerge(target, source, where = '') {
  const result = { ...target };
  for (const key of Object.keys(source)) {
    const here = where ? `${where}.${key}` : key;
    const cur = target[key];
    if (isPlainObject(source[key])) {
      if (cur !== undefined && cur !== null && !isPlainObject(cur)) {
        throw new ConfigError(`"${here}" is not an object in the existing file; refusing to replace it`);
      }
      result[key] = deepMerge(isPlainObject(cur) ? cur : {}, source[key], here);
    } else {
      result[key] = source[key];
    }
  }
  return result;
}

function stamp(now) {
  return now.toISOString().replace(/[-:]/g, '').replace(/\..*$/, '').replace('T', '-');
}

/** Copy to `<file>.bak-<stamp>[-n]`, never over an existing backup. */
function copyBackup(real, suffix) {
  for (let n = 0; n < 100; n++) {
    const dest = `${real}.bak-${suffix}${n ? `-${n}` : ''}`;
    try {
      fs.copyFileSync(real, dest, fs.constants.COPYFILE_EXCL);
      return dest;
    } catch (e) {
      if (e.code !== 'EEXIST') throw e;
    }
  }
  throw new ConfigError(`too many backups next to ${real}`);
}

/** Resolve the file we will really write; symlinks are followed, odd types refused. */
function resolveTarget(file, confineTo) {
  let lst;
  try { lst = fs.lstatSync(file); } catch (e) {
    if (e.code === 'ENOENT') return { real: file, exists: false };
    throw new ConfigError(`cannot read ${file}: ${e.message}`);
  }
  let real = file;
  if (lst.isSymbolicLink()) {
    try { real = fs.realpathSync(file); } catch (e) {
      throw new ConfigError(`${file} is a broken symlink`);
    }
  }
  if (confineTo && real !== file) {
    const root = fs.realpathSync(confineTo);
    if (real !== root && !real.startsWith(root + path.sep)) {
      throw new ConfigError(`${file} is a symlink to ${real}, outside ${root}; refusing to write through it`);
    }
  }
  const st = fs.statSync(real);
  if (!st.isFile()) throw new ConfigError(`${real} is not a regular file`);
  return { real, exists: true, mode: st.mode & 0o777 };
}

function readObject(real) {
  const raw = fs.readFileSync(real, 'utf8').replace(/^\uFEFF/, '');
  if (raw.trim() === '') return {};
  let data;
  try { data = JSON.parse(raw); } catch (e) {
    throw new ConfigError(`${real} is not valid JSON (${e.message}). Comments and trailing commas are not supported`);
  }
  if (!isPlainObject(data)) throw new ConfigError(`${real} does not contain a JSON object`);
  return data;
}

/**
 * Merge `patch` into the JSON file. Returns {path, backup, changed}.
 * opts.confineTo: a symlinked file must resolve inside this dir (use it for
 * files that live in a repo, where the link may have been planted).
 * Throws ConfigError before touching anything when the file cannot be merged safely.
 */
function mergeJsonFile(file, patch, opts = {}) {
  const now = opts.now || new Date();
  const t = resolveTarget(file, opts.confineTo);
  const existing = t.exists ? readObject(t.real) : {};
  const merged = deepMerge(existing, patch);
  const text = JSON.stringify(merged, null, 2) + '\n';
  if (t.exists && JSON.stringify(existing) === JSON.stringify(merged)) {
    return { path: t.real, backup: null, changed: false };
  }

  fs.mkdirSync(path.dirname(t.real), { recursive: true });
  let backup = null;
  if (t.exists) {
    backup = copyBackup(t.real, stamp(now));
  }

  const tmp = path.join(path.dirname(t.real), `.${path.basename(t.real)}.${process.pid}.tmp`);
  let fd;
  let created = false;
  try {
    fd = fs.openSync(tmp, 'wx', t.exists ? t.mode : 0o644);
    created = true;
    if (t.exists) fs.fchmodSync(fd, t.mode);
    fs.writeSync(fd, text);
    fs.fsyncSync(fd);
    fs.closeSync(fd);
    fd = undefined;
    fs.renameSync(tmp, t.real);
  } catch (e) {
    if (fd !== undefined) { try { fs.closeSync(fd); } catch (_) { /* ignore */ } }
    if (created) { try { fs.unlinkSync(tmp); } catch (_) { /* ignore */ } }
    throw e;
  }
  return { path: t.real, backup, changed: true };
}

module.exports = { ConfigError, deepMerge, mergeJsonFile };
