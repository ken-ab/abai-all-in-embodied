#!/usr/bin/env node
// 学习笔记 .md → 单文件 .html → A4 .pdf。
// 公式用 KaTeX，图片和样式全部嵌进 HTML，卡片按行首表情上色。用法见 --help。
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import {
  SCRIPTS_DIR, FONT_STACK, MONO_STACK, SKILL_DIR, UserError, args, dataUri, escapeHtml, fontWarning,
  launchBrowser, loadKatex, need, outDir, pad2, readText, report, run, safeName, usedFonts,
} from './lib/common.mjs';
import { checkNote } from './lib/checks.mjs';

const USAGE = `用法：node note_build.mjs --in 学习笔记.md [选项]

  --in <文件>      笔记的 Markdown
  --out <目录>     输出目录，默认和笔记放在一起
  --name <名字>    输出文件名，默认和笔记同名
  --title <标题>   网页标题，默认用笔记里的一级标题
  --toc            在开头加一个目录（只在网页里显示，PDF 用书签）
  --no-pdf         只出 HTML
  --shots          另存手机宽度的分段截图，方便检查

公式写法：行内 $...$ 或 \\(...\\)，独占一行 $$...$$ 或 \\[...\\]。
卡片写法：引用块第一个字是 🙋 ❓（疑问）✅（答案）💡（例子）⚠️（易错）📌（小结）📖（导读）。`;

const CARD = { '🙋': 'q', '❓': 'q', '✅': 'a', '💡': 'eg', '⚠️': 'warn', '⚠': 'warn', '📌': 'sum', '📖': 'guide' };
const CARD_RE = '🙋|❓|✅|💡|⚠️|⚠|📌|📖';

/** md 文本 → { body, title, toc, warnings, errors, mathCount, figures } */
async function mdToHtml(source, mdDir, { withToc }) {
  const { marked } = await need('marked', '解析 Markdown 用');
  const warnings = [];
  const errors = [];
  const held = [];
  const hold = (html) => `ZZHOLD${held.push(html) - 1}ZZ`;

  let s = source.replace(/^---\n[\s\S]*?\n---\n/, ''); // 去掉文首的属性区
  if (/!\[\[[^\]]+\]\]/.test(s)) warnings.push('有 ![[…]] 这种双链图片，只有 Obsidian 认识。改成 ![图注](图片路径) 才会显示');

  // 代码先收起来，里面的 $ 和 ** 不是公式和加粗
  const code = [];
  const keep = (m) => `ZZCODE${code.push(m) - 1}ZZ`;
  s = s.replace(/^([ \t>]*)(`{3,}|~{3,})[\s\S]*?\n\1\2[^\n]*/gm, (m, lead) => lead + keep(m.slice(lead.length)));
  s = s.replace(/(`+)(?!`)[^\n]*?[^`]\1(?!`)/g, keep);

  // 内嵌 SVG 整块收起来，这样里面可以有空行
  s = s.replace(/<svg[\s\S]*?<\/svg>/g, hold);

  // 公式
  let katex = null;
  let mathCount = 0;
  if (/\$[^$\n]+\$|\$\$|\\\(|\\\[/.test(s)) katex = await loadKatex();
  const unquote = (t) => t.replace(/\n[ \t]*(?:>[ \t]?)+/g, '\n');
  const block = (_, t) => { mathCount++; return hold(`<span class="math-display">${katex.block(unquote(t))}</span>`); };
  const inline = (_, t) => { mathCount++; return hold(katex.inline(t)); };
  if (katex) {
    s = s.replace(/\\\[([\s\S]+?)\\\]/g, block).replace(/\$\$([\s\S]+?)\$\$/g, block);
    s = s.replace(/\\\(([\s\S]+?)\\\)/g, inline);
    // GitHub 要求 $ 前面有空格才认公式。全角标点后面的这个空格显示时去掉
    s = s.replace(/(?<=[，。、；：？！（「])[ ]+(?=\$(?!\s)[^$\n]+?(?<![\s\\])\$(?![\d$]))/g, '');
    s = s.replace(/(?<![\\$])\$(?!\s)([^$\n]+?)(?<![\s\\])\$(?![\d$])/g, inline);
    errors.push(...katex.errors.map((e) => `公式写错了：${e}`));
  }

  // 中文标点挨着 ** 时，标准 Markdown 不认加粗，这里直接换掉
  s = s.replace(/\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/ZZCODE(\d+)ZZ/g, (_, i) => code[+i]);

  let html = marked.parse(s, { gfm: true });
  html = html.replace(/<p>\s*ZZHOLD(\d+)ZZ\s*<\/p>/g, (m, i) => (held[+i].startsWith('<svg') ? `<figure>${held[+i]}</figure>` : m));
  for (let k = 0; k < 2; k++) html = html.replace(/ZZHOLD(\d+)ZZ/g, (_, i) => held[+i]);

  // 图片嵌进文件，图注取方括号里的字
  const embed = (src) => {
    if (/^data:/.test(src)) return src;
    if (/^https?:/.test(src)) { warnings.push(`外链图片没有嵌进来，断网时看不到：${src.slice(0, 80)}`); return src; }
    const raw = decodeURIComponent(src.replace(/&amp;/g, '&'));
    const file = path.resolve(mdDir, raw);
    if (!fs.existsSync(file)) { errors.push(`图片不存在：${raw}`); return src; }
    return dataUri(file);
  };
  html = html.replace(/<img([^>]*?)src="([^"]+)"/g, (_, pre, src) => `<img${pre}src="${embed(src)}"`);
  html = html.replace(/<p>\s*(<img[^>]*?alt="([^"]*)"[^>]*>)\s*<\/p>/g, (_, img, alt) => `<figure>${img}${alt ? `<figcaption>${alt}</figcaption>` : ''}</figure>`);
  // 很宽的示意图在手机上缩得看不清，改成可以左右滑
  const isWide = (svg) => {
    const [, , w, h] = (svg.match(/viewBox="([^"]+)"/)?.[1] ?? '').split(/[\s,]+/).map(Number);
    return w / h > 1.8;
  };
  html = html.replace(/<figure>\s*(<img src="data:image\/svg\+xml;base64,([^"]+)"[^>]*>|<svg[\s\S]*?<\/svg>)/g, (m, el, b64) => (
    isWide(b64 ? Buffer.from(b64, 'base64').toString('utf8') : el) ? `<figure class="wide"><div class="scroll">${el}</div>` : m));

  // 卡片
  html = html.replace(new RegExp(`<blockquote>\\s*<p>((?:<strong>)?\\s*)(${CARD_RE})`, 'g'), (_, lead, e) => `<blockquote class="${CARD[e]}"><p>${lead}${e}`);
  html = html.replace(/(<blockquote class="q">(?:(?!<\/blockquote>)[\s\S])*?)<p>((?:<strong>)?\s*)✅((?:(?!<\/blockquote>)[\s\S])*?)<\/blockquote>/g,
    (_, pre, lead, rest) => `${pre}<div class="ans"><p>${lead}✅${rest}</div></blockquote>`);

  // 短表格不跨页
  html = html.replace(/<table>[\s\S]*?<\/table>/g, (t) => `<div class="table-wrap${t.split('<tr>').length <= 9 ? ' short' : ''}">${t}</div>`);

  // 标题加锚点，顺便收目录
  const heads = [];
  html = html.replace(/<h([1-4])>([\s\S]*?)<\/h\1>/g, (_, lv, inner) => {
    const id = `s${heads.length + 1}`;
    heads.push({ lv: +lv, id, text: inner.replace(/<[^>]+>/g, '').trim() });
    return `<h${lv} id="${id}">${inner}</h${lv}>`;
  });
  const title = heads.find((h) => h.lv === 1)?.text;
  if (withToc) {
    const items = heads.filter((h) => h.lv === 2).map((h) => `<li><a href="#${h.id}">${h.text}</a></li>`).join('');
    const nav = `<nav class="toc"><ol>${items}</ol></nav>`;
    html = /<\/h1>/.test(html) ? html.replace('</h1>', `</h1>${nav}`) : nav + html;
  }

  for (const m of html.matchAll(/<a href="([^"#][^"]*)"/g)) {
    if (!/^(https?:|mailto:)/.test(m[1])) warnings.push(`本地链接发给别人会打不开：${decodeURIComponent(m[1])}`);
  }
  return { body: html, title, katex, mathCount, warnings, errors, figures: (html.match(/<figure/g) || []).length };
}

run(async () => {
  const opt = args({
    in: { type: 'string' }, out: { type: 'string' }, name: { type: 'string' }, title: { type: 'string' },
    toc: { type: 'boolean' }, 'no-pdf': { type: 'boolean' }, shots: { type: 'boolean' },
  }, USAGE);
  if (!opt.in) throw new UserError(`要用 --in 指定笔记。\n\n${USAGE}`);
  const mdPath = path.resolve(opt.in);
  const source = readText(mdPath, '笔记');
  const inSkill = !path.relative(SKILL_DIR, mdPath).startsWith('..') && !path.isAbsolute(path.relative(SKILL_DIR, mdPath));
  const out = outDir(opt.out, inSkill ? process.cwd() : path.dirname(mdPath));
  const name = safeName(opt.name ?? path.basename(mdPath, path.extname(mdPath)));

  const r = await mdToHtml(source, path.dirname(mdPath), { withToc: opt.toc });
  const css = fs.readFileSync(path.join(SCRIPTS_DIR, 'note_theme.css'), 'utf8');
  const title = opt.title ?? r.title ?? name;
  const html = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeHtml(title)}</title>
<style>:root{--font:${FONT_STACK};--mono:${MONO_STACK}}
${r.mathCount ? r.katex.cssInline() : ''}
${css}</style></head><body><main>
${r.body}
</main></body></html>
`;
  const htmlPath = path.join(out, `${name}.html`);
  fs.writeFileSync(htmlPath, html, 'utf8');
  console.log(`HTML：${htmlPath}（${(html.length / 1024).toFixed(0)} KB，图 ${r.figures} 张，公式 ${r.mathCount} 处）`);

  const browser = await launchBrowser();
  const issues = [...r.errors];
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
    await page.goto(pathToFileURL(htmlPath).href, { waitUntil: 'load' });
    await page.evaluate(() => document.fonts.ready);
    issues.push(...await page.evaluate(checkNote, '手机宽度'));
    if (opt.shots) {
      const dir = path.join(out, `${name}_手机截图`);
      fs.mkdirSync(dir, { recursive: true });
      const h = await page.evaluate(() => document.body.scrollHeight);
      for (let y = 0, i = 1; y < h; y += 1600, i++) {
        await page.screenshot({ path: path.join(dir, `${pad2(i)}.png`), fullPage: true, clip: { x: 0, y, width: 390, height: Math.min(1600, h - y) } });
      }
      console.log(`手机截图：${dir}`);
    }
    if (!opt['no-pdf']) {
      // 688 像素约等于 A4 去掉左右边距后的宽度
      await page.setViewportSize({ width: 688, height: 1000 });
      await page.emulateMedia({ media: 'print' });
      issues.push(...await page.evaluate(checkNote, 'A4 宽度'));
      const pdfPath = path.join(out, `${name}.pdf`);
      await page.pdf({
        path: pdfPath,
        format: 'A4',
        printBackground: true,
        outline: true,
        tagged: true,
        margin: { top: '16mm', bottom: '16mm', left: '14mm', right: '14mm' },
        displayHeaderFooter: true,
        headerTemplate: '<div></div>',
        footerTemplate: '<div style="font-size:8px;color:#888;width:100%;text-align:center;">第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</div>',
      });
      const pages = (fs.readFileSync(pdfPath, 'latin1').match(/\/Type\s*\/Page[^s]/g) || []).length;
      console.log(`PDF：${pdfPath}（${pages} 页）`);
    }
    const fonts = await usedFonts(page);
    console.log(`用到的字体：${fonts.join('、') || '没查到'}`);
    const fw = fontWarning(fonts);
    if (fw) r.warnings.push(fw);
  } finally {
    await browser.close();
  }
  r.warnings.forEach((w) => console.log(`提醒：${w}`));
  if (report(issues, '公式、图片和版面宽度没有问题。分页好不好看，要打开 PDF 看一遍')) process.exitCode = 2;
});
