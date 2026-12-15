# 第三方说明

本仓库除下面列出的部分外，按根目录的 [MIT 许可](LICENSE) 发布。

## 改写后收录的

### cheat-on-content

- 来源：https://github.com/XBuilderLAB/cheat-on-content ，参照提交 `de3882d`
- 许可：MIT，`Copyright (c) 2026 cheat-on-content contributors`，原文在 [skills/abai-allin-video/review/LICENSE](skills/abai-allin-video/review/LICENSE)
- 位置：`skills/abai-allin-video/review/`、`skills/abai-allin-video/references/发布后复盘.md`、`skills/abai-allin-video/templates/预测.md`
- 沿用了什么、改了什么：见 [review/README.md](skills/abai-allin-video/review/README.md)

### OpenPI

在 abai-allin-lab 的平台里，许可证原文在 [b601/licenses](skills/abai-allin-lab/b601/licenses/)。

| 来源 | 许可 | 用在哪、改了什么 |
|---|---|---|
| [openpi](https://github.com/Physical-Intelligence/openpi)，提交 `215abfb`，Physical Intelligence | Apache-2.0 | `b601/platform/b601_policy_client.py` 里缩放图片、打包消息、补齐的几段来自 `openpi_client`，合进了一个文件 |

## 只推荐，没有收录

这两个不是本仓库作者写的，代码和文档都没有放进来，请到原仓库安装，遵守它们各自的许可。

| 项目 | 作者 | 许可 | 用在哪 |
|---|---|---|---|
| [AI剪口播](https://github.com/Guanbin-Huang/peter-agent-skills-public)，源自 [ai-jian-koubo](https://github.com/lcbuaaliu/ai-jian-koubo) | Peter Huang、栗氪聊 AI | AGPL-3.0 | 粗剪流程参考过它的思路，脚本和说明是独立写的 |
| [kelip-paper-reading](https://github.com/skJack/kelip-paper-reading) | skJack | MIT | 逐段带读论文，读完回来用 abai-allin-study 整理 |

## 运行时由用户自己安装的

没有打包进仓库，装的时候遵守各自的许可：FFmpeg、Playwright、faster-whisper 或 mlx-whisper 及其模型、KaTeX、marked、PptxGenJS、sharp、pypdfium2、Pillow。

abai-allin-lab 另外要：Seeed 的 [LeRobot 分支](https://github.com/Seeed-Projects/lerobot)（Apache-2.0）和两个机械臂插件、motorbridge、PEAK 的 PCAN-USB 驱动。模型和推理服务由用户自己准备，遵守它们各自的许可。

## 字体、图片、论文

- 没有打包任何字体文件。脚本用系统自带的中文字体。
- `docs/assets/` 和各 skill 的示例图都是用仓库里的脚本生成的，人物是画的。
- 没有收录论文 PDF 和论文原图。示例笔记里的示意图是自己画的，论文只给链接。
- 文中提到的产品名和平台名归各自所有者，本仓库和它们没有关系。手机预览里的界面是画出来的参考，不是平台截图。
