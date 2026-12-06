#!/usr/bin/env node
// 讲解 PPT：slides 文件（HTML 正文）→ 每页 1920×1080 PNG → 整页贴进 .pptx。
// 右下角挖一个透明的洞放人像，逐页查溢出，另出 4 列总览图和逐页预览。用法见 --help。
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import {
  SCRIPTS_DIR, FONT_STACK, UserError, args, cleanOld, contactSheet, escapeHtml, fontWarning, keepOrWrite, launchBrowser,
  loadContent, loadKatex, need, outDir, pad2, report, run, safeName, usedFonts,
} from './lib/common.mjs';
import { checkLayout } from './lib/checks.mjs';
import { draw } from './lib/draw.mjs';

const USAGE = `用法：node deck_build.mjs --slides 我的讲解.slides.mjs [选项]

  --slides <文件>  页面内容，写法见 examples/deck/ 里的两份
  --out <目录>     输出目录，默认在当前目录建「<文件名>_PPT」
  --only <页>      只重渲染某几页，例如 3,5-7（不重打 pptx 和总览）
  --no-hole        不挖人像洞

产物：png/ 逐页图（人像洞是透明的）、.pptx、总览.png、逐页预览.md`;

// 人像洞默认位置，来自作者录讲解时用的版面。可以在 slides 文件的 meta.hole 里改。
const HOLE = { x: 1515, y: 535, w: 385, h: 430, r: 40 };
// 放别人片段的页面：讲解页的位置整块挖空，片段从下面露出来；人像的位置换成出处卡
const CLIP = { x: 20, y: 14, w: 1458, h: 951, r: 16 };

function pickPages(text, total) {
  const set = new Set();
  for (const part of text.replace(/，/g, ',').split(',')) {
    const [a, b = a] = part.trim().split('-').map(Number);
    if (!a || !b) throw new UserError(`--only 写得不对：${text}`);
    for (let i = a; i <= b; i++) if (i >= 1 && i <= total) set.add(i - 1);
  }
  return set;
}

run(async () => {
  const opt = args({ slides: { type: 'string' }, out: { type: 'string' }, only: { type: 'string' }, 'no-hole': { type: 'boolean' } }, USAGE);
  if (!opt.slides) throw new UserError(`要用 --slides 指定页面内容。\n\n${USAGE}`);
  const file = path.resolve(opt.slides);

  // 公式按需加载：没写公式就不要求装 KaTeX
  const source = fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : '';
  const katex = /\btex(Block)?\s*\(/.test(source) ? await loadKatex() : null;
  const img = (src, { h, alt = '' } = {}) => {
    const full = path.resolve(path.dirname(file), src);
    if (!fs.existsSync(full)) throw new UserError(`图片不存在：${full}`);
    return `<img src="${pathToFileURL(full).href}" alt="${escapeHtml(alt)}"${h ? ` style="height:${h}px"` : ''}>`;
  };
  const deck = await loadContent(file, { tex: katex?.inline, texBlock: katex?.block, img, draw });
  const slides = deck?.slides?.map?.((s) => (s.clip ? { title: `原视频片段 · ${s.clip.author ?? ''}`, ...s } : s));
  if (!Array.isArray(slides) || !slides.length) throw new UserError('slides 文件要默认导出 { meta, slides: [...] }，slides 不能为空。');
  const meta = { brand: '', episode: '', chapters: [], ...deck.meta };
  const hole = opt['no-hole'] || meta.hole === null ? null : { ...HOLE, ...meta.hole };
  const colors = { bg: '#121211', fg: '#f0efec', accent: '#e8c547', ...meta.colors };

  const base = safeName(path.basename(file).replace(/(\.slides)?\.(mjs|json)$/i, ''));
  const out = outDir(opt.out, path.join(process.cwd(), `${base}_PPT`));
  const pngDir = path.join(out, 'png');
  const htmlDir = path.join(out, 'html');
  fs.mkdirSync(pngDir, { recursive: true });
  fs.mkdirSync(htmlDir, { recursive: true });

  const theme = fs.readFileSync(path.join(SCRIPTS_DIR, 'deck_theme.css'), 'utf8');
  const credit = (c) => {
    if (!c.author || !c.title) throw new UserError('放片段的页面要写清出处：clip: { author, title }。');
    return `<div class="clip"><div class="tag">原视频片段</div><div class="who">${c.author}</div><div class="what">${c.title}</div>${[c.from, c.time].filter(Boolean).map((x) => `<div class="src">${x}</div>`).join('')}</div>`;
  };
  const page = (s) => {
    const cur = typeof s.ch === 'string' ? meta.chapters.indexOf(s.ch) : s.ch ?? -1;
    if (typeof s.ch === 'string' && cur < 0) throw new UserError(`「${s.title}」的章节「${s.ch}」不在 meta.chapters 里。`);
    return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
${katex ? `<link rel="stylesheet" href="${katex.cssHref}">` : ''}
<style>:root{--font:${FONT_STACK};--bg:${colors.bg};--fg:${colors.fg};--accent:${colors.accent}}
${theme}${meta.css ?? ''}</style></head><body>
<div class="panel">${s.clip ? '' : `<div class="title">${s.title}</div><div class="body">${s.body}</div>`}</div>
<div class="side"><div class="brand">${meta.brand}</div><div class="ep">${meta.episode}</div>
<div class="chs">${meta.chapters.map((c, i) => `<div class="${i === cur ? 'on' : ''}"><i></i>${c}</div>`).join('')}</div>
${s.sub ? `<div class="sub">${s.sub}</div>` : ''}</div>${s.clip ? credit(s.clip) : ''}</body></html>`;
  };

  const { default: sharp } = await need('sharp', '挖人像洞和拼图用');
  const cut = (h) => Buffer.from(`<svg width="1920" height="1080"><rect x="${h.x}" y="${h.y}" width="${h.w}" height="${h.h}" rx="${h.r}" fill="#fff"/></svg>`);
  const wanted = opt.only ? pickPages(opt.only, slides.length) : null;
  const issues = [];
  const files = [];
  const fonts = new Set();
  const browser = await launchBrowser();
  try {
    const pg = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
    for (const [i, s] of slides.entries()) {
      const name = `${pad2(i + 1)}_${safeName(s.id ?? `P${i + 1}`)}`;
      const png = path.join(pngDir, `${name}.png`);
      files.push(png);
      if (wanted && !wanted.has(i)) continue;
      const html = path.join(htmlDir, `${name}.html`);
      fs.writeFileSync(html, page(s), 'utf8');
      await pg.goto(pathToFileURL(html).href, { waitUntil: 'load' });
      await pg.evaluate(() => document.fonts.ready);
      const gap = s.clip ? (opt['no-hole'] ? null : CLIP) : hole;
      const found = await pg.evaluate(checkLayout, { area: '.body', also: ['.title', '.brand', '.clip .who'], minFont: 22, clear: gap });
      issues.push(...found.map((t) => `第 ${i + 1} 页「${s.title}」：${t}`));
      (await usedFonts(pg, 40)).forEach((f) => fonts.add(f));
      const shot = await pg.screenshot({ type: 'png' });
      const layers = gap ? [{ input: cut(gap), blend: 'dest-out' }] : [];
      await sharp(shot).ensureAlpha().composite(layers).png().toFile(png);
    }
  } finally {
    await browser.close();
  }
  issues.push(...(katex?.errors ?? []).map((e) => `公式写错了：${e}`));
  console.log(`逐页图：${pngDir}（${wanted ? `重渲染 ${wanted.size} 页` : `${files.length} 页`}）`);

  if (!wanted) {

    const { default: PptxGenJS } = await need('pptxgenjs', '打 pptx 用');
    const pptx = new PptxGenJS();
    pptx.layout = 'LAYOUT_WIDE';
    pptx.title = [meta.brand, meta.episode].filter(Boolean).join(' · ');
    files.forEach((f, i) => {
      const sl = pptx.addSlide();
      sl.background = { color: colors.bg.replace('#', '') };
      sl.addImage({ path: f, x: 0, y: 0, w: 13.333, h: 7.5, altText: String(slides[i].title).replace(/<[^>]+>/g, '') });
      if (slides[i].notes) sl.addNotes(String(slides[i].notes).trim());
    });
    const pptxPath = path.join(out, `${base}.pptx`);
    await pptx.writeFile({ fileName: pptxPath });
    await contactSheet(files, path.join(out, '总览.png'), { cols: 4, w: 480, h: 270, gap: 6 });
    const rows = slides.map((s, i) => `### 第 ${i + 1} 页 · ${String(s.title).replace(/<[^>]+>/g, '')}\n\n![](png/${encodeURIComponent(path.basename(files[i]))})\n`);
    // 只清上一版自己出的、这一版没有的页面
    const names = files.map((f) => path.basename(f));
    cleanOld(pngDir, names).forEach((f) => console.log(`清掉上一版多出来的页面：${f}`));
    fs.writeFileSync(path.join(pngDir, '清单.json'), `${JSON.stringify({ cards: names.map((file) => ({ file })) }, null, 2)}\n`, 'utf8');
    keepOrWrite(path.join(out, '逐页预览.md'), `# ${pptx.title || base} · 逐页预览\n\n共 ${files.length} 页，导出于 ${new Date().toLocaleDateString('sv-SE')}。\n\n${rows.join('\n')}`);
    console.log(`PPT：${pptxPath}\n总览：${path.join(out, '总览.png')}`);
  }
  console.log(`用到的字体：${[...fonts].join('、') || '没查到'}`);
  const fw = fontWarning([...fonts]);
  if (fw) console.log(`提醒：${fw}`);
  if (report(issues, '没有溢出、压字和过小的字。内容对不对，打开总览图自己看一遍')) process.exitCode = 2;
});
