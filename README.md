# 阿白 All In Embodied

**我是阿白，一个从零学具身智能的研究生。目前已经 All In 具身两个月了，完成了一个 RECAP + RLT 的精密插拔真机实验。这里是我平时读论文、做真机实验、剪视频用的三个 skill。**

看我的视频：[小红书](https://www.xiaohongshu.com/user/profile/62c02d7100000000190294a2) · 抖音扫下面的码，或者搜「阿白不是黑」 · 微信视频号搜「阿白不是黑」

| | 它能做什么 |
|---|---|
| 🎬 [阿白 All In Video](skills/abai-allin-video/SKILL.md) 剪视频 | ① 把一段口播或者一个想法丢进去，它先给一版方案；有了口播或录屏，它剪成片、做封面、做抖音小红书视频号的手机预览。② 要做技术讲解视频，它帮你做讲解 PPT |
| 🦾 [阿白 All In Lab](skills/abai-allin-lab/SKILL.md) 做实验 | 一个采集平台，采数据和模型推理都在这个网页上做：拖动示教、主从遥操作、模型推理时随时用手接管、逐条回看、调相机参数，手机扫码也能操作 |
| 📚 [阿白 All In Study](skills/abai-allin-study/SKILL.md) 学具身 | 我从零学具身这两个月的技术路线，每个阶段怎么学；从 VAE 讲到 π0.5 和强化学习的 [12 站](skills/abai-allin-study/course/README.md)，一节一节带你学；读完的论文整理成笔记 |

<p align="center"><img src="docs/assets/profiles.jpg" width="820" alt="左边是抖音主页：阿白不是黑，作品里有强化学习训成了 SFT、从零学具身 50 天、π0.5 技术补充；右上是小红书主页；右下是抖音码，打开抖音扫一扫"></p>

## 这三个 skill 怎么用

- **读论文、学习**，用阿白 All In Study
- **上真机**，用阿白 All In Lab 的采集、推理网站
- **录了口播要剪**，用阿白 All In Video

## 阿白 All In Video

最核心的是一份[剪辑方案模板](skills/abai-allin-video/references/剪辑方案模板.md)：开头怎么说、每隔多久换画面、哪种内容配哪种卡、字幕和声音的参数，还有一张「不要这样做」的表。关键的几条都写了是从哪一期返修或数据里来的。它自带 23 张能直接改的示例卡；你每定稿一期，它就把那一版的卡和排法收进你项目里的素材库，下一期先从里面挑。

<p align="center"><img src="docs/assets/cards.jpg" width="900" alt="自带的示例卡：计数格、曲线、多组对比表、提示词窗口、便利贴墙等"></p>

剪完的片子会放进抖音、视频号、小红书的手机界面里给你看，字幕和卡片有没有被平台的按钮挡住，一眼就知道。

<p align="center"><img src="docs/assets/mobile-preview.gif" width="720" alt="同一条视频在抖音、视频号、小红书手机界面里的样子"></p>

上面这条是仓库自带的示例，人物是画的。想先看看它能做什么，不用准备素材，在仓库文件夹里运行（用 `/plugin` 装的也要先把仓库下载下来）：

```sh
python -m pip install playwright
python skills/abai-allin-video/examples/demo/run_demo.py --out demo
```

两三分钟，从一段画出来的口播一路做到成片和手机预览。下面是它自动拼的抽帧总览：

<p align="center"><img src="docs/assets/contact-sheet.jpg" width="900" alt="示例成片每秒一帧的总览：竖框加大字、全屏真人、卡片模式"></p>

它还能做论文讲解：把笔记排成对着讲的 PPT，右下角留好人像的位置，录一遍再帮你改讲稿。我录过的 π0.5、π0.6 两期[每一页讲什么、讲多久](skills/abai-allin-video/examples/补充讲解/两期实录.md)写在里面，下面是 π0.6 那期的几页，能直接改成你自己的。

<p align="center"><img src="docs/assets/deck.jpg" width="900" alt="π0.6 讲解 PPT 的四页：四个概念对照表、七阶段训练、部署流程、稀疏奖励的局限，右下角是留给人像的位置"></p>

## 阿白 All In Lab

我自己在 reBot Arm B601-RS 上用的[采集平台](skills/abai-allin-lab/b601/README.md)：一个开在本机的网页，采数据和模型推理都在上面做。下面是现场采集页，左边是采集终端，右边是俯视和腕部两路相机的实时画面。

<p align="center"><img src="docs/assets/capture-page.png" width="900" alt="现场采集页：左边是采集终端，可以选拖动示教，点开始采集；右边是顶视和腕视两路相机的实时画面；右上角是手机、数据回看、现场采集、相机参数"></p>

平台里有这些：

- **三个页面**：现场采集、数据回看、相机参数
- **四种方式**：拖动示教、主从遥操作、模型推理（可接管）、模型推理（空跑，不上电）
- **手机也能用**：点右上角「手机」扫码，手机上是同一个页面
- **录之前自动检查**：每条开录前查起始位和相机亮度；录完按 Q，从臂自己回到起始位
- **逐条回看**：两路相机对着看，一帧一帧翻
- **接你自己的模型**：训好以后[把你自己的推理服务接上](skills/abai-allin-lab/b601/docs/接入推理服务.md)，模型来控制机械臂，做错了按 H 用手接过来，跑完数成功率
- **建自己的任务**：一条命令新建，每个任务一份配置

<p align="center"><img src="docs/assets/review-page.png" width="900" alt="数据回看页：俯视相机和腕部相机的录像并排，下面是播放、前一帧、后一帧和进度条"></p>

双击就能装好，自检没问题就能开始录。录下来的是标准的 LeRobot 数据集，拿去怎么训由你定。它不带训练代码和模型。上电之前先读[安全](skills/abai-allin-lab/b601/docs/安全.md)，这台臂断力就会往下掉。

## 阿白 All In Study

里面是我自己走过的[学习路线](skills/abai-allin-study/roadmap/README.md)：10 月到 12 月 1 日，8 个阶段，每个阶段学了什么、做了什么、卡在哪。先看八张图，想细看再读正文。

<p align="center">
<a href="skills/abai-allin-study/roadmap/README.md"><img src="skills/abai-allin-study/roadmap/图文/01-封面.jpg" width="32%" alt="学习路线图文的封面：从零学具身 50 天"></a>
<a href="skills/abai-allin-study/roadmap/README.md"><img src="skills/abai-allin-study/roadmap/图文/02-路线总图.jpg" width="32%" alt="路线总图：8 个阶段各花了几天"></a>
<a href="skills/abai-allin-study/roadmap/README.md"><img src="skills/abai-allin-study/roadmap/图文/07-真机8坑.jpg" width="32%" alt="真机 8 坑"></a>
</p>

想自己学的，有[从零看懂具身大模型的 12 站](skills/abai-allin-study/course/README.md)：VAE、Diffusion、Flow Matching、Rectified Flow，再到 π0、π0.5、RTC、RECAP、RLT。每一站都从上一站留下的问题讲起，有图、能拿笔算的例子、三道自测题，还有我当时真的问过和弄错过的问题。可以在 GitHub 上直接看，也可以让 AI 一节一节带你学，它会考你，记住你学到哪了。下面是第 3 站里的一张图：为什么训练时拉的是直线，走出来的路却会拐弯。

<p align="center"><img src="skills/abai-allin-study/course/figs/03-2-直线会相交，走出来的路不相交.svg" width="900" alt="左边：训练时噪声和动作之间的直线会互相穿过；右边：照网络学到的方向走，路会弯，但不会互相穿过"></p>

它也能把读完的论文整理成带公式和彩色卡片的网页和 PDF，排一周学习。

<p align="center"><img src="docs/assets/study-note.png" width="440" alt="示例笔记：示意图、疑问卡片和公式"></p>

## 适合谁

- 刚入门具身，不知道路线怎么走、不知道怎么学的人
- 想把自己的学习过程或者日常发成短视频的人
- 刚买了一台 reBot Arm B601-RS，不知道接下来怎么做、想马上开始做实验的人
- 已经在用 Claude Code 或 Codex，想把剪辑、整理笔记这些重复的活交出去的人

## 安装

**Claude Code：**

```text
/plugin marketplace add ken-ab/abai-all-in-embodied
/plugin install abai-all-in-embodied@abai-all-in-embodied
```

**Codex，或者手动装：** 下载仓库，把 `skills/` 里的文件夹复制到你的 skills 目录。

| | Claude Code | Codex |
|---|---|---|
| Mac、Linux | `~/.claude/skills/` | `~/.agents/skills/` |
| Windows | `%USERPROFILE%\.claude\skills\` | `%USERPROFILE%\.agents\skills\` |

装好以后，三个 skill 的名字是 `abai-allin-video`、`abai-allin-lab`、`abai-allin-study`。重新打开一个对话，问一句「你有 abai-allin-video 吗」，它答得上来就是装好了。

**要装的东西：** abai-allin-video 要 Python 3.11 以上和 FFmpeg。abai-allin-study 带你学的部分什么都不用装，要把笔记做成网页和图才要 Node.js 和几个 npm 包，[命令在这里](skills/abai-allin-study/references/学习笔记与HTML.md)；abai-allin-video 做讲解 PPT 用的也是这一份，装一次就行。abai-allin-lab 只能在 Windows 上用，要 Python 3.12、Git 和 FFmpeg，它的安装程序会再下约 3 GB 的库，[要准备的硬件在这里](skills/abai-allin-lab/b601/README.md)。

```sh
# Mac
brew install python@3.12 ffmpeg-full
# Windows
winget install Python.Python.3.12 Gyan.FFmpeg
```

Mac 要装 `ffmpeg-full`，Homebrew 的普通 `ffmpeg` 不带烧字幕的功能。然后[下载仓库](https://github.com/ken-ab/abai-all-in-embodied)，在仓库文件夹里建一个虚拟环境，Python 的库都装在里面，不影响别的程序：

```sh
# Mac、Linux
python3.12 -m venv .venv && source .venv/bin/activate
# Windows（PowerShell）
py -3.12 -m venv .venv; .venv\Scripts\Activate.ps1
```

激活以后命令里都写 `python`。跑一下 `python skills/abai-allin-video/scripts/doctor.py`，它会告诉你还缺什么。只检查，不动你的电脑。

## 如何使用

直接说人话，不用记命令：

```text
用 abai-allin-video 剪这期。素材在 ./Day58/素材/，讲的是机械臂又撞桌子了。
```

```text
用 abai-allin-lab。我的 B601-RS 组装好了，接下来怎么弄？想让它学会抓放。
```

```text
用 abai-allin-study。我刚入门具身，以前的基础不行，接下来该怎么学？给我一条学习路线。
```

## 边界

- 不登录平台，不抓数据，不替你输入密码。发布默认由你自己来
- 转写、字幕、图卡都会出错，脚本的检查代替不了人看一遍、听一遍
- abai-allin-lab 只支持 B601-RS 加 PCAN-USB，不支持 B601-DM。机械臂上力、动起来，都由站在旁边的人自己操作，AI 不连机械臂
- abai-allin-lab 我只在自己这一台臂上用过，[出错停臂](skills/abai-allin-lab/b601/docs/安全.md)有几处新加的还没在真机上触发过。它不带训练代码、模型和推理服务，「模型推理」要[接你自己的服务](skills/abai-allin-lab/b601/docs/接入推理服务.md)
- 日常在 Windows 11、Python 3.12 上用。abai-allin-video 和 abai-allin-study 在 Mac 和 Linux 上靠[自动测试](.github/workflows/test.yml)保证
- 遇到问题提 issue，自己修好了的欢迎直接提 PR

## 许可和致谢

[MIT](LICENSE)。发布后复盘那部分改写自 [cheat-on-content](https://github.com/XBuilderLAB/cheat-on-content)（MIT），粗剪思路参考过 [AI剪口播](https://github.com/Guanbin-Huang/peter-agent-skills-public)，带读论文推荐 [kelip-paper-reading](https://github.com/skJack/kelip-paper-reading)。详见[第三方说明](THIRD_PARTY_NOTICES.md)，改过什么见[更新记录](CHANGELOG.md)。
