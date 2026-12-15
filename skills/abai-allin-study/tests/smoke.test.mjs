// 冒烟测试：用 examples/ 里的示例把几个脚本真跑一遍，检查产物的尺寸、页数和报错方式。
// 运行：node --test tests/smoke.test.mjs      （在 skill 根目录）
// 缺依赖或没有浏览器时跳过，并说明原因。产物写在系统临时目录，跑完就删。
// 想留下来看：设环境变量 ALLIN_KEEP=<目录>。
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, describe, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const SKILL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const script = (name) => path.join(SKILL, 'scripts', name);
const example = (...p) => path.join(SKILL, 'examples', ...p);
const { findPackage, launchBrowser } = await import('../scripts/lib/common.mjs');

const keep = process.env.ALLIN_KEEP;
const tmp = keep ? path.resolve(keep) : fs.mkdtempSync(path.join(os.tmpdir(), 'abai-allin-study-'));
fs.mkdirSync(tmp, { recursive: true });
after(() => { if (!keep) fs.rmSync(tmp, { recursive: true, force: true }); });

const missing = ['katex', 'marked', 'playwright', 'sharp'].filter((n) => !findPackage(n));
let skip = missing.length ? `没装 npm 包：${missing.join('、')}。装法见 references/学习笔记与HTML.md` : false;
if (!skip) {
  try { await (await launchBrowser()).close(); } catch (err) { skip = err.message.split('\n')[0]; }
}

function node(name, args, cwd = tmp) {
  const r = spawnSync(process.execPath, [script(name), ...args], { cwd, encoding: 'utf8', timeout: 180000 });
  return { code: r.status, out: `${r.stdout}${r.stderr}` };
}
const list = (dir, re) => fs.readdirSync(dir).filter((f) => re.test(f)).sort();
const write = (name, text) => { const f = path.join(tmp, name); fs.writeFileSync(f, text, 'utf8'); return f; };

describe('笔记转 HTML 和 PDF', { skip }, () => {
  test('示例笔记：单文件、公式、卡片、图、页数', () => {
    const out = path.join(tmp, 'note');
    const r = node('note_build.mjs', ['--in', example('rlt-note', 'RLT要点笔记.md'), '--out', out, '--toc']);
    assert.equal(r.code, 0, r.out);
    const html = fs.readFileSync(path.join(out, 'RLT要点笔记.html'), 'utf8');
    assert.ok(!/(src|href)="(?!data:|https?:|#)/.test(html), '还有没嵌进来的本地文件');
    assert.ok(!/ZZHOLD|ZZCODE|\$\$/.test(html), '有残留的占位符或公式');
    assert.ok(html.includes('class="katex'), '公式没渲染');
    for (const c of ['q', 'eg', 'warn', 'sum', 'guide']) assert.ok(html.includes(`<blockquote class="${c}">`), `缺少 ${c} 卡片`);
    assert.ok(html.includes('<div class="ans">'), '疑问卡里的答案没上色');
    assert.equal((html.match(/<figure/g) || []).length, 2);
    const pdf = fs.readFileSync(path.join(out, 'RLT要点笔记.pdf'), 'latin1');
    assert.ok(pdf.startsWith('%PDF-'));
    const pages = (pdf.match(/\/Type\s*\/Page[^s]/g) || []).length;
    assert.ok(pages >= 4 && pages <= 7, `页数 ${pages} 不对劲`);
  });

  test('容易出错的写法', () => {
    const md = write('边角.md', [
      '# 边角', '', '价格 $5 和 $10 不是公式。代码里的 `$x$` 也不是。', '', '**问题。**后面直接跟字。', '',
      '> 💡 引用里的公式', '>', '> $$', '> a^2+b^2=c^2', '> $$', '', '| 量 | 式子 |', '|---|---|', '| 绝对值 | $|x|$ |', '',
      '```python', 'cost = "$a$ **b**"', '```', '', '<svg viewBox="0 0 400 100" width="400" height="100">', '', '<text x="10" y="50">图</text>', '', '</svg>', '',
    ].join('\n'));
    const r = node('note_build.mjs', ['--in', md, '--no-pdf']);
    assert.equal(r.code, 0, r.out);
    const html = fs.readFileSync(path.join(tmp, '边角.html'), 'utf8');
    assert.ok(html.includes('价格 $5 和 $10 不是公式'));
    assert.ok(html.includes('<code>$x$</code>'));
    assert.ok(html.includes('<strong>问题。</strong>后面'));
    assert.ok(html.includes('$a$ **b**'));
    assert.ok(/<figure class="wide"><div class="scroll"><svg/.test(html), '内嵌 SVG 没包成图');
    assert.match(r.out, /公式 2 处/);
  });

  test('图片丢了、公式写错，要报出来并返回非 0', () => {
    const md = write('坏的.md', '# 坏的\n\n![图](没有这张.png)\n\n$\\frac{1$\n');
    const r = node('note_build.mjs', ['--in', md, '--no-pdf']);
    assert.equal(r.code, 2, r.out);
    assert.match(r.out, /图片不存在/);
    assert.match(r.out, /公式写错了/);
  });

  test('不往 skill 目录里写', () => {
    const r = node('note_build.mjs', ['--in', example('rlt-note', 'RLT要点笔记.md'), '--out', path.join(SKILL, 'out')]);
    assert.equal(r.code, 1);
    assert.match(r.out, /产物不写进 skill 目录/);
    assert.ok(!fs.existsSync(path.join(SKILL, 'out')));
  });
});

describe('配图', { skip }, () => {
  test('配图转 PNG', () => {
    const out = path.join(tmp, 'svg');
    const r = node('svg_to_png.mjs', ['--in', example('rlt-note', 'figs'), '--out', out]);
    assert.equal(r.code, 0, r.out);
    assert.equal(list(out, /^\d.*\.png$/).length, 2);
  });
});

test('没装依赖时给中文提示，不抛调用栈', () => {
  const env = { ...process.env, ALLIN_DEPS: '', NODE_PATH: '', HOME: tmp, USERPROFILE: tmp };
  // 把脚本拷到临时目录再跑，免得找到真装了的包
  const lone = path.join(tmp, '单独拷出来', 'scripts');
  fs.cpSync(path.join(SKILL, 'scripts'), lone, { recursive: true, filter: (p) => !p.includes('node_modules') });
  const md = write('a.md', '# a\n\n正文\n');
  const r = spawnSync(process.execPath, [path.join(lone, 'note_build.mjs'), '--in', md, '--no-pdf'], { cwd: tmp, encoding: 'utf8', env });
  const out = `${r.stdout}${r.stderr}`;
  if (r.status === 0) return; // 上级目录里正好装过
  assert.match(out, /没找到 npm 包/);
  assert.match(out, /npm install/);
  assert.ok(!/\n\s+at /.test(out), '抛了调用栈');
});
