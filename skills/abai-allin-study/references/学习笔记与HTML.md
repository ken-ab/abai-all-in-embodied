# 学习笔记与 HTML / PDF

笔记内容怎么写见 [精读之后](精读之后.md)。这里讲怎么把写好的 Markdown 变成一个能直接发给别人看的文件。

## 1. 交什么

| 文件 | 用途 |
|---|---|
| `笔记.md` | 底稿。以后改都改这份 |
| `笔记.html` | 给人看的版本。图片、公式、样式都在一个文件里，手机上能直接打开 |
| `笔记.pdf` | 打印或者存档。A4，带页码和书签 |

- HTML 和 PDF 都从同一份 Markdown 渲染，不单独改。发现错了改 Markdown，再渲染一遍。
- 笔记第一次整理好，给用户看的是 HTML，聊天里只列这期的关键词和短提纲，不把全文再贴一遍。
- 用户已经认可过某份笔记的章节和排版时，照那份来。分发已经确认过的原文时，内容、图表和顺序都不动。
- 笔记要脱离视频也能读懂。实拍图、截图、图表放在对应的解释旁边，带图注和出处。

## 2. 装一次依赖

脚本用 Node.js 20.9 以上，加五个 npm 包：marked、KaTeX、Playwright、sharp、PptxGenJS。版本写在 [scripts/package.json](../scripts/package.json) 里。装到用户目录，skill 目录不动。PptxGenJS 是 abai-allin-video 做讲解 PPT 用的，两个 skill 共用一份，装一次就行。

**装之前先看本机有没有。** 运行 `node --version`；包可能已经装在别的项目里，那就把含 `node_modules` 的那个目录写进环境变量 `ALLIN_DEPS`，不用再装。

Mac（终端）：

```bash
brew install node        # 已经有 Node 就跳过
mkdir -p ~/.allin
cp <skill 目录>/scripts/package.json ~/.allin/
cd ~/.allin && npm install
```

Windows（PowerShell）：

```powershell
winget install OpenJS.NodeJS.LTS      # 已经有 Node 就跳过，装完重开一个窗口
New-Item -ItemType Directory -Force "$HOME\.allin" | Out-Null
Copy-Item "<skill 目录>\scripts\package.json" "$HOME\.allin\"
Set-Location "$HOME\.allin"; npm install
```

浏览器不用另装：脚本依次找 Edge、Chrome、Playwright 自带的 Chromium。三个都没有时，在 `~/.allin` 里运行 `npx playwright install chromium`。要指定某个浏览器，把可执行文件路径写进 `ALLIN_BROWSER`。

看 PDF 分页的小工具是 Python 的：`python -m pip install pypdfium2 pillow`。不装也行，自己打开 PDF 翻。

装好以后在 skill 目录跑一次测试，缺什么会直接说：

```bash
node --test tests/smoke.test.mjs
```

## 3. 渲染

```bash
node <skill 目录>/scripts/note_build.mjs --in 笔记.md --toc --shots
python <skill 目录>/scripts/pdf_preview.py 笔记.pdf
```

默认输出在笔记旁边。`--toc` 给网页加目录，`--shots` 存一份手机宽度的截图，`--no-pdf` 只出 HTML。全部参数用 `--help` 看。

脚本会自己查这些，有问题就列出来并返回非 0：

- 公式写错、图片路径不对；
- 手机宽度下页面左右溢出；
- 公式或表格比 A4 还宽。

它查不了分页好不好看、图画得对不对，也不查模板里没填的【】，交付前自己搜一遍。所以渲染完要真的打开 PDF 总览和手机截图看一遍，再交给用户。

## 4. Markdown 里怎么写

| 要什么 | 怎么写 |
|---|---|
| 公式 | 行内 `$Q(x,a)$` 或 `\(Q(x,a)\)`；独占一行 `$$…$$` 或 `\[…\]` |
| 卡片 | 引用块第一个字用 🙋 ✅ 💡 ⚠️ 📌 📖，见 [精读之后](精读之后.md) 第 4 节 |
| 带图注的图 | 标准的 Markdown 图片写法，单独占一段：感叹号、`[图 1　图注]`、`(figs/01.svg)` 连着写。方括号里的字就是图注 |
| 直接写 SVG | 整块 `<svg>…</svg>` 放进正文，里面可以有空行 |
| 加粗后面直接跟中文 | `**问题。**后面`，脚本已经处理，能正常加粗 |

- 图片用相对路径。Obsidian 的 `![[…]]` 只有它自己认识，要换成上面的写法，脚本会提醒。
- 指向自己电脑文件的链接，别人点不开，脚本会列出来。
- 宽的示意图在手机上会变成左右滑动，不会缩成一团。

## 5. 配图

示意图自己画成 SVG：放大不糊，改字方便，也没有版权问题。

- 白底，中文黑体，灰色箭头，圆角框。字体写成 `'PingFang SC','Hiragino Sans GB','Microsoft YaHei','Noto Sans CJK SC',sans-serif`，三个系统都能显示。
- 同一种颜色全篇一个意思。比如蓝色表示冻结的模块，橙色表示正在训练的模块，虚线框表示只在训练时出现。在第一张图的图注里说明。
- 一张图讲一件事。图里的字不小于正文的八成大。
- 框和框里的字放进同一个 `<g class="bx">`，检查时就能查出字比框宽。
- 示意图标「示意」，自己编的数字标「假设」。真实数据的图要能说出数据从哪来。

画完一批就批量转成 PNG，逐张打开看：

```bash
node <skill 目录>/scripts/svg_to_png.mjs --in figs --out figs_png
```

它会查字有没有超出画布、压在一起、比框还宽。箭头指错、漏画一条线，只能靠眼睛。

## 6. 常见问题

| 现象 | 怎么办 |
|---|---|
| 没找到 npm 包 | 按第 2 节装；或者设 `ALLIN_DEPS` |
| 图里是方块字 | 这台电脑缺中文字体。Linux 装 `fonts-noto-cjk`。脚本会打印实际用到的字体 |
| `$5` 和 `$10` 被当成公式 | 一般不会；真撞上了写成 `\$5` |
| 表格被切成两页 | 8 行以内的表整张挪到下一页；更长的会跨页并重复表头 |
| HTML 有 400 KB 以上 | 正常，公式字体嵌在里面。没公式的笔记会小很多 |
| 报了一句看不懂的意外错误 | 设环境变量 `ALLIN_DEBUG=1` 再跑，看完整的报错 |
