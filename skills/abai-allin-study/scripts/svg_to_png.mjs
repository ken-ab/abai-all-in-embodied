#!/usr/bin/env node
// 把一个目录里的 SVG 配图批量转成 PNG，顺便查字有没有出框、压在一起。用法见 --help。
import fs from 'node:fs';
import path from 'node:path';
import {
  FONT_STACK, UserError, args, contactSheet, launchBrowser, outDir, readText, report, run,
} from './lib/common.mjs';
import { checkLayout } from './lib/checks.mjs';

const USAGE = `用法：node svg_to_png.mjs --in 配图目录 [--out 输出目录] [--width 1200]

画完一批图就跑一次，再打开 PNG 和总览.png 逐张看。
检查项：字超出画布、字和字压在一起、字比自己的框宽（框和字要放在 <g class="bx"> 里）。`;

run(async () => {
  const opt = args({ in: { type: 'string' }, out: { type: 'string' }, width: { type: 'string', default: '1200' } }, USAGE);
  if (!opt.in) throw new UserError(`要用 --in 指定配图目录。\n\n${USAGE}`);
  const dir = path.resolve(opt.in);
  const files = fs.existsSync(dir) ? fs.readdirSync(dir).filter((f) => /\.svg$/i.test(f)).sort() : [];
  if (!files.length) throw new UserError(`${dir} 里没有 SVG。`);
  const width = Number(opt.width) || 1200;
  const out = outDir(opt.out, path.join(dir, 'png'));
  const issues = [];
  const pngs = [];
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width, height: 800 } });
    for (const f of files) {
      const svg = readText(path.join(dir, f)).replace(/<\?xml[^>]*\?>|<!DOCTYPE[^>]*>/g, '');
      await page.setContent(`<style>body{margin:0;font-family:${FONT_STACK}}body>svg{display:block;width:100vw;height:auto}</style>${svg}`);
      issues.push(...(await page.evaluate(checkLayout, { area: 'nothing' })).map((t) => `${f}：${t}`));
      const png = path.join(out, f.replace(/\.svg$/i, '.png'));
      await page.locator('body > svg').first().screenshot({ path: png });
      pngs.push(png);
    }
  } finally {
    await browser.close();
  }
  await contactSheet(pngs, path.join(out, '总览.png'), { cols: 3, w: 560, h: 360, gap: 12, background: '#ffffff' });
  console.log(`转了 ${pngs.length} 张：${out}`);
  if (report(issues, '没有字出框或压在一起')) process.exitCode = 2;
});
