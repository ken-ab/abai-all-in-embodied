// 几个脚本共用的小工具：找依赖、开浏览器、读文件、报错、检查输出目录。
// abai-allin-study 和 abai-allin-video 各带一份，内容要一样，改了一边就拷到另一边（tools/check_release.py 会查）。
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

export const SCRIPTS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const SKILL_DIR = path.resolve(SCRIPTS_DIR, '..');
export const DEPS_HOME = path.join(os.homedir(), '.allin');

// 三个系统的中文字体都写上，不打包字体文件
export const FONT_STACK = '"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC","Noto Sans SC",sans-serif,"Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji"';
export const MONO_STACK = 'Menlo,Consolas,"DejaVu Sans Mono",monospace';
const CJK_FONT = /PingFang|Hiragino|YaHei|雅黑|Noto Sans (CJK|SC)|Noto Serif (CJK|SC)|Source Han|思源|SimSun|SimHei|宋体|黑体|DengXian|等线|WenQuanYi|Heiti|Songti|STHeiti|Droid Sans Fallback/i;

/** 用户能看懂的错误：只打印中文说明，不打印调用栈。 */
export class UserError extends Error {}

export function run(main) {
  main().catch((err) => {
    if (err instanceof UserError) {
      console.error(`\n出错了：${err.message}`);
    } else {
      console.error(`\n意外错误：${err.message.split('\n')[0]}`);
      if (process.env.ALLIN_DEBUG) console.error(err.stack);
      else console.error('设环境变量 ALLIN_DEBUG=1 再跑一次，可以看到完整的调用栈。');
    }
    process.exit(1);
  });
}

export function args(options, usage) {
  let parsed;
  try {
    parsed = parseArgs({ options: { ...options, help: { type: 'boolean', short: 'h' } }, allowPositionals: false });
  } catch (err) {
    throw new UserError(`参数不对：${err.message}\n\n${usage}`);
  }
  if (parsed.values.help) {
    console.log(usage);
    process.exit(0);
  }
  return parsed.values;
}

// ---------- 依赖 ----------

function* ancestors(dir) {
  for (let d = path.resolve(dir); ; d = path.dirname(d)) {
    yield d;
    if (path.dirname(d) === d) return;
  }
}

/** 依次找：ALLIN_DEPS、脚本目录、当前目录（含上级）、~/.allin、NODE_PATH。 */
function depRoots() {
  const split = (v) => (v ? v.split(path.delimiter).filter(Boolean) : []);
  const asRoot = (d) => (path.basename(d) === 'node_modules' ? path.dirname(d) : d);
  return [
    ...split(process.env.ALLIN_DEPS).map(asRoot),
    ...ancestors(SCRIPTS_DIR),
    ...ancestors(process.cwd()),
    DEPS_HOME,
    ...split(process.env.NODE_PATH).map(asRoot),
  ];
}

export function findPackage(name) {
  for (const root of depRoots()) {
    const dir = path.join(root, 'node_modules', name);
    if (fs.existsSync(path.join(dir, 'package.json'))) return { root, dir };
  }
  return null;
}

export function installHint() {
  const win = process.platform === 'win32';
  const pkg = path.join(SCRIPTS_DIR, 'package.json');
  return win
    ? `在 PowerShell 里装一次就行（装到用户目录，不动 skill 目录）：\n`
      + `  New-Item -ItemType Directory -Force "$HOME\\.allin" | Out-Null\n`
      + `  Copy-Item "${pkg}" "$HOME\\.allin\\"\n`
      + `  Set-Location "$HOME\\.allin"; npm install`
    : `在终端里装一次就行（装到用户目录，不动 skill 目录）：\n`
      + `  mkdir -p ~/.allin && cp "${pkg}" ~/.allin/ && cd ~/.allin && npm install`;
}

export async function need(name, why = '') {
  const found = findPackage(name);
  if (!found) {
    throw new UserError(`没找到 npm 包 ${name}${why ? `（${why}）` : ''}。\n${installHint()}\n`
      + '已经在别处装过的话，把那个含 node_modules 的目录写进环境变量 ALLIN_DEPS。');
  }
  const req = createRequire(pathToFileURL(path.join(found.root, 'noop.js')));
  return import(pathToFileURL(req.resolve(name)).href);
}

// ---------- KaTeX ----------

/** 返回 { inline, block, cssHref, cssInline() }。KaTeX 从用户装的 npm 包里取，不随 skill 分发。 */
export async function loadKatex() {
  const { default: katex } = await need('katex', '渲染公式用');
  const dist = path.join(findPackage('katex').dir, 'dist');
  const errors = [];
  const render = (tex, displayMode) => {
    try {
      return katex.renderToString(tex.trim(), { displayMode, throwOnError: true, strict: false });
    } catch (err) {
      errors.push(`${tex.trim().slice(0, 60)} → ${err.message.split('\n')[0]}`);
      return katex.renderToString(tex.trim(), { displayMode, throwOnError: false, strict: false });
    }
  };
  return {
    errors,
    inline: (tex) => render(tex, false),
    block: (tex) => render(tex, true),
    cssHref: pathToFileURL(path.join(dist, 'katex.min.css')).href,
    cssInline() {
      const css = fs.readFileSync(path.join(dist, 'katex.min.css'), 'utf8');
      // 只嵌 woff2，去掉 woff 和 ttf 两种备选，单文件也能离线打开
      return css
        .replace(/url\(([^)]+\.woff2)\)/g, (_, p) => `url(data:font/woff2;base64,${fs.readFileSync(path.join(dist, p)).toString('base64')})`)
        .replace(/,\s*url\([^)]+\.(?:woff|ttf)\)\s*format\("[^"]+"\)/g, '');
    },
  };
}

// ---------- 浏览器 ----------

/** 依次试 Edge、Chrome、Playwright 自带的 Chromium。ALLIN_BROWSER 可以指定可执行文件。 */
export async function launchBrowser() {
  const pw = await need('playwright', '开浏览器渲染用');
  const chromium = pw.chromium ?? pw.default?.chromium;
  const custom = process.env.ALLIN_BROWSER;
  const tries = custom
    ? [[`ALLIN_BROWSER 指定的 ${custom}`, { executablePath: custom }]]
    : [['Microsoft Edge', { channel: 'msedge' }], ['Google Chrome', { channel: 'chrome' }], ['Playwright 自带的 Chromium', {}]];
  for (const [label, opt] of tries) {
    try {
      const browser = await chromium.launch(opt);
      console.log(`浏览器：${label} ${browser.version()}`);
      return browser;
    } catch { /* 换下一个 */ }
  }
  throw new UserError(`没有能用的浏览器。试过：${tries.map((t) => t[0]).join('、')}。\n`
    + '装 Edge 或 Chrome 都行；不想装就在装依赖的目录里运行 npx playwright install chromium。');
}

/** 页面里实际用到的字体名。用来发现「这台电脑没有中文字体」这类问题。 */
export async function usedFonts(page, limit = 80) {
  const names = new Set();
  try {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('DOM.enable');
    await cdp.send('CSS.enable');
    const { root } = await cdp.send('DOM.getDocument', { depth: 0 });
    const { nodeIds } = await cdp.send('DOM.querySelectorAll', { nodeId: root.nodeId, selector: 'h1,h2,h3,p,li,td,th,div,text,figcaption' });
    const step = Math.max(1, Math.floor(nodeIds.length / limit));
    for (let i = 0; i < nodeIds.length; i += step) {
      const { fonts } = await cdp.send('CSS.getPlatformFontsForNode', { nodeId: nodeIds[i] });
      fonts.forEach((f) => names.add(f.familyName));
    }
    await cdp.detach();
  } catch { /* 查不到就算了，不影响出图 */ }
  return [...names].filter((n) => !/^KaTeX/.test(n));
}

export function fontWarning(names) {
  if (!names.length || names.some((n) => CJK_FONT.test(n))) return '';
  return `没看到常见的中文字体（实际用到：${names.join('、')}）。看一眼图里有没有方块字；Linux 可以装 fonts-noto-cjk。`;
}

// ---------- 文件 ----------

export function readText(file, what = '文件') {
  if (!file) throw new UserError(`缺少${what}的路径。`);
  if (!fs.existsSync(file)) throw new UserError(`找不到${what}：${path.resolve(file)}`);
  return fs.readFileSync(file, 'utf8').replace(/^﻿/, '').replace(/\r\n/g, '\n');
}

const MIME = { '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp', '.svg': 'image/svg+xml', '.avif': 'image/avif' };

export function dataUri(file) {
  const mime = MIME[path.extname(file).toLowerCase()];
  if (!mime) throw new UserError(`不认识的图片格式：${file}`);
  return `data:${mime};base64,${fs.readFileSync(file).toString('base64')}`;
}

/** 读 .mjs 或 .json 内容文件。.mjs 的默认导出可以是对象，也可以是接收工具函数的函数。 */
export async function loadContent(file, helpers = {}) {
  const full = path.resolve(file ?? '');
  if (!file || !fs.existsSync(full)) throw new UserError(`找不到内容文件：${full}`);
  if (/\.json$/i.test(full)) {
    try { return JSON.parse(readText(full)); } catch (err) { throw new UserError(`${path.basename(full)} 不是合法的 JSON：${err.message}`); }
  }
  let mod;
  try {
    mod = await import(`${pathToFileURL(full).href}?t=${fs.statSync(full).mtimeMs}`);
  } catch (err) {
    throw new UserError(`${path.basename(full)} 读不进来，先检查括号、引号和逗号：${err.message}`);
  }
  return typeof mod.default === 'function' ? mod.default(helpers) : mod.default;
}

/** 输出目录不能落在 skill 目录里。 */
export function outDir(out, fallback) {
  const dir = path.resolve(out ?? fallback);
  const rel = path.relative(SKILL_DIR, dir);
  if (rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))) {
    throw new UserError('产物不写进 skill 目录。用 --out 指定你自己的项目目录。');
  }
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

export const pad2 = (n) => String(n).padStart(2, '0');
export const escapeHtml = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
export const safeName = (s) => String(s).trim().replace(/[\\/:*?"<>|\s]+/g, '_').slice(0, 60) || 'untitled';

/** 把多张图拼成一张总览。 */
export async function contactSheet(files, out, { cols = 4, w, h, gap = 0, background = '#4a4a46' }) {
  const { default: sharp } = await need('sharp', '拼总览图用');
  const rows = Math.ceil(files.length / cols);
  const tiles = await Promise.all(files.map(async (f, i) => ({
    input: await sharp(f).resize(w, h, { fit: 'contain', background }).png().toBuffer(),
    left: gap + (i % cols) * (w + gap),
    top: gap + Math.floor(i / cols) * (h + gap),
  })));
  await sharp({ create: { width: gap + cols * (w + gap), height: gap + rows * (h + gap), channels: 4, background } })
    .composite(tiles).png().toFile(out);
}

/** 打印检查结果。返回有没有问题。 */
export function report(issues, okText) {
  if (!issues.length) {
    console.log(`检查：${okText}`);
    return false;
  }
  console.log(`检查：发现 ${issues.length} 个问题`);
  issues.forEach((s) => console.log(`  - ${s}`));
  return true;
}

/** 清掉上一版自己出的图：名字只从同目录的 清单.json 里取，用户自己放的文件不碰。返回删了哪些。 */
export function cleanOld(dir, keep) {
  let old = [];
  try {
    old = JSON.parse(fs.readFileSync(path.join(dir, '清单.json'), 'utf8')).cards.map((c) => c.file);
  } catch {
    return [];
  }
  const gone = old.filter((f) => typeof f === 'string' && f === path.basename(f) && /^\d{2,}_.*\.png$/.test(f) && !keep.includes(f) && fs.existsSync(path.join(dir, f)));
  gone.forEach((f) => fs.rmSync(path.join(dir, f)));
  return gone;
}

/** 文字稿可能被人手工改过：已经有了、内容又不一样，就另存一份「新版」，不覆盖。 */
export function keepOrWrite(file, text) {
  const { dir, name, ext } = path.parse(file);
  const target = fs.existsSync(file) && fs.readFileSync(file, 'utf8') !== text ? path.join(dir, `${name}.新版${ext}`) : file;
  fs.writeFileSync(target, text, 'utf8');
  if (target !== file) console.log(`${path.basename(file)} 已经有了，可能改过，没有覆盖。这次的写在：${target}`);
  return target;
}
