// 讲解 PPT 的冒烟测试：用示例真出一份，检查尺寸、页数、人像洞和报错方式。
// 运行：node --test tests/deck.test.mjs      （在 skill 根目录）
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
const example = (name) => path.join(SKILL, 'examples', 'deck', `${name}.slides.mjs`);
const EXAMPLE = example('动作分块');
const { findPackage, launchBrowser, need } = await import('../scripts/lib/common.mjs');

const keep = process.env.ALLIN_KEEP;
const tmp = keep ? path.resolve(keep) : fs.mkdtempSync(path.join(os.tmpdir(), 'allin-deck-'));
fs.mkdirSync(tmp, { recursive: true });
after(() => { if (!keep) fs.rmSync(tmp, { recursive: true, force: true }); });

const missing = ['katex', 'playwright', 'pptxgenjs', 'sharp'].filter((n) => !findPackage(n));
let skip = missing.length ? `没装 npm 包：${missing.join('、')}。装法见 references/讲解PPT与讲稿.md 第 3 节` : false;
if (!skip) {
  try { await (await launchBrowser()).close(); } catch (err) { skip = err.message.split('\n')[0]; }
}

function deck(args, { scripts = path.join(SKILL, 'scripts'), env = process.env } = {}) {
  const r = spawnSync(process.execPath, [path.join(scripts, 'deck_build.mjs'), ...args], { cwd: tmp, encoding: 'utf8', timeout: 180000, env });
  return { code: r.status, out: `${r.stdout}${r.stderr}` };
}
const pngSize = (f) => { const b = fs.readFileSync(f); return [b.readUInt32BE(16), b.readUInt32BE(20)]; };

describe('讲解 PPT', { skip }, () => {
  test('示例 5 页：尺寸、人像洞、pptx 页数、总览', async () => {
    const out = path.join(tmp, 'deck');
    const r = deck(['--slides', EXAMPLE, '--out', out]);
    assert.equal(r.code, 0, r.out);
    const pngs = fs.readdirSync(path.join(out, 'png')).filter((f) => f.endsWith('.png'));
    assert.equal(pngs.length, 5);
    const { default: sharp } = await need('sharp');
    for (const f of pngs) {
      const file = path.join(out, 'png', f);
      assert.deepEqual(pngSize(file), [1920, 1080]);
      const { data } = await sharp(file).extract({ left: 1700, top: 750, width: 1, height: 1 }).raw().toBuffer({ resolveWithObject: true });
      assert.equal(data[3], 0, '人像洞不透明');
    }
    const zip = fs.readFileSync(path.join(out, '动作分块.pptx'), 'latin1');
    assert.equal(new Set(zip.match(/ppt\/slides\/slide\d+\.xml/g)).size, 5);
    assert.equal(pngSize(path.join(out, '总览.png'))[0], 4 * 480 + 5 * 6);
    assert.ok(fs.existsSync(path.join(out, '逐页预览.md')));
  });

  test('真录过的 π0.6 那份：15 页，不溢出，放片段的页面挖空讲解页', async () => {
    const out = path.join(tmp, 'pi06');
    const r = deck(['--slides', example('π0.6技术补充'), '--out', out]);
    assert.equal(r.code, 0, r.out);
    assert.equal(fs.readdirSync(path.join(out, 'png')).filter((f) => f.endsWith('.png')).length, 15);
    const { default: sharp } = await need('sharp');
    const alpha = async (left, top) => (await sharp(path.join(out, 'png', '02_clip_A1.png')).extract({ left, top, width: 1, height: 1 }).raw().toBuffer())[3];
    assert.equal(await alpha(700, 500), 0, '讲解页的位置要透明');
    assert.equal(await alpha(1700, 940), 255, '人像的位置是出处卡，不透明');
  });

  test('重跑只清自己上次出的页面，不碰用户的文件，不盖改过的预览', () => {
    const out = path.join(tmp, 'deck4');
    const f = path.join(tmp, '两页.slides.mjs');
    const write = (ids) => fs.writeFileSync(f, `export default () => ({ meta: { chapters: ['一'] }, slides: ${JSON.stringify(ids.map((id) => ({ id, ch: '一', title: id, body: '<div class="key">字</div>' })))} });`, 'utf8');
    write(['甲', '乙']);
    assert.equal(deck(['--slides', f, '--out', out]).code, 0);
    fs.writeFileSync(path.join(out, 'png', '01_我的照片.png'), 'mine');
    fs.writeFileSync(path.join(out, '逐页预览.md'), '我手改过的');
    write(['甲']);
    const r = deck(['--slides', f, '--out', out]);
    assert.equal(r.code, 0, r.out);
    assert.ok(!fs.existsSync(path.join(out, 'png', '02_乙.png')), '上一版多出来的页面应该清掉');
    assert.equal(fs.readFileSync(path.join(out, 'png', '01_我的照片.png'), 'utf8'), 'mine');
    assert.equal(fs.readFileSync(path.join(out, '逐页预览.md'), 'utf8'), '我手改过的');
    assert.ok(fs.existsSync(path.join(out, '逐页预览.新版.md')));
  });

  test('内容太多要报溢出', () => {
    const f = path.join(tmp, '太多.slides.mjs');
    fs.writeFileSync(f, `export default () => ({ meta: { chapters: ['一'] }, slides: [{ id: 'A', ch: '一', title: '太多', body: '<ul class="big">' + '<li>一行很长的内容一行很长的内容</li>'.repeat(20) + '</ul>' }] });`, 'utf8');
    const r = deck(['--slides', f, '--out', path.join(tmp, 'deck2')]);
    assert.equal(r.code, 2, r.out);
    assert.match(r.out, /超出版面/);
  });

  test('不往 skill 目录里写', () => {
    const r = deck(['--slides', EXAMPLE, '--out', path.join(SKILL, 'out')]);
    assert.equal(r.code, 1);
    assert.match(r.out, /产物不写进 skill 目录/);
    assert.ok(!fs.existsSync(path.join(SKILL, 'out')));
  });
});

test('没装依赖时给中文提示，不抛调用栈', () => {
  const env = { ...process.env, ALLIN_DEPS: '', NODE_PATH: '', HOME: tmp, USERPROFILE: tmp };
  // 把脚本拷到临时目录再跑，免得找到真装了的包
  const lone = path.join(tmp, '单独拷出来', 'scripts');
  fs.cpSync(path.join(SKILL, 'scripts'), lone, { recursive: true, filter: (p) => !p.includes('node_modules') });
  const r = deck(['--slides', EXAMPLE, '--out', path.join(tmp, 'deck3')], { scripts: lone, env });
  if (r.code === 0) return; // 上级目录里正好装过
  assert.match(r.out, /没找到 npm 包/);
  assert.match(r.out, /npm install/);
  assert.ok(!/\n\s+at /.test(r.out), '抛了调用栈');
});
