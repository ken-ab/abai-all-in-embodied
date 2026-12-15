# B601 采集平台

给 Seeed reBot Arm B601-RS 用：装好、自检、采数据，再接上你自己的推理服务，让模型控制机械臂。在浏览器里操作，手机扫码也能用。

平台只管采集和执行，**不带训练代码，也不带模型**：用哪个模型、哪份权重、在哪台机器上跑，都由你自己定。

> *English: a Windows data-capture platform for the Seeed reBot Arm B601-RS. Hand-guided teaching, leader-follower teleoperation, and policy rollouts with human takeover against your own inference server, driven from a local web page. Recordings are LeRobot v3 datasets. No training code or model is included. Docs are in Chinese.*

**要准备的：**

- Windows 10 / 11。采集和控制机械臂都在 Windows 上跑。要做模型推理的，还要你自己的推理服务，在这台电脑上或者别的机器上都行。
- B601-**RS** 从臂，经 PEAK PCAN-USB 接电脑。**B601-DM 不能用**，电机和通信都不一样。
- 两台 USB 相机，一台俯视、一台装在夹爪上。
- reBot Arm 102 主臂，可选。只用手拖着示教可以不接。
- 急停：一按就断掉机械臂电源的开关，套件里不一定带。
- Python 3.12 和 Git。`setup.cmd` 会装 LeRobot 等库，约 3 GB。

**上电之前先读 [安全](docs/安全.md)。** 这台臂没有抱闸，断力就往下掉。

## 第一次

0. 你看的要是 skill 里的这份，先复制出来再用，别在 skill 里直接装。在 `abai-allin-lab` 文件夹里运行（要先有 Python）：

   ```powershell
   python scripts/install_platform.py D:\b601
   ```

   以后更新也是这一条命令，你的配置、任务和录像不会动。
1. 刚组装好、还没标定的，先照 [硬件初始化](docs/硬件初始化.md) 做一遍。
2. 双击 **`setup.cmd`**。它会装 Python 库，找 PCAN 驱动、FFmpeg、两台臂和两台相机，弹出相机画面问你哪台是腕部的（要看着画面填，没有默认值），检查标定，最后写好本机配置 `rig\local.yaml`，在桌面放「B601 采集平台」图标。全程不连机械臂。主臂换了 USB 口再双击一次就行；相机换口，任务有俯视参考图时不用管（开相机时按画面认哪台是俯视），没有时也再双击一次。
   只想看缺什么：在命令行运行 `.\setup.cmd --check`。它不写任何文件，也不装东西。
3. 人站在机械臂旁边，看清从臂趴在起始位，运行 `.\platform\rebot-follow.cmd --check`。七个关节和两路相机都读得到就算过。它只读，不上力也不断力。
4. 双击桌面「B601 采集平台」，打开现场采集页。

## 采数据

页面有三个页签：数据回看、现场采集、相机参数。

1. **调相机。** 在「相机参数」页对着真实场景调对焦、曝光、白平衡，点「保存为采集参数」。每个任务只调一次。
2. **选方式，点「开始采集」。**

   | 方式 | 怎么做 |
   |---|---|
   | 拖动示教 | 手拖着从臂做。夹爪先用手张开，对准了按 A 合拢，放好后按空格张开 |
   | 主从遥操作 | 拿着主臂做，从臂跟着 |
   | 模型推理（可接管） | 你的推理服务给动作，控制从臂。按 H 接过来手拖，再按 H 交回 |
   | 模型推理（空跑，不上电） | 连从臂但不上力，只记录模型想发什么指令 |

   自己写的程序也可以加进这个下拉框：在 `rig/local.yaml` 写 `extra_programs`，写法见 `rig/example.yaml` 最后一段。

3. **按屏幕提示录。** 每条开录前程序自动查起始位和相机亮度。录完按 **Q**：从臂带着力回到起始位，放下，再保存。看到「可以复位物体、准备下一条」再伸手。页面上「顶视」就是俯视相机，「腕视」就是腕部相机。
4. 录完当天到「数据回看」页看一遍。先看腕部画面：从碰到零件到放好，接触的地方是不是一直看得见。看不见的整批都白录。

第一次录先来 3–5 条，逐条看过没问题再录大批。

**用手机：** 点现场采集页右上角「📱 手机」扫码，手机上就是同一个页面，见 [手机页](docs/手机页.md)。

## 新建一个任务

自带的示例任务是「纸巾抓放」，拿来练手。自己的任务这样建（`$py` 是平台用的那个 Python，下面都在平台文件夹里运行）：

```powershell
$py = Get-Content .\state\python.txt -TotalCount 1 -Encoding utf8
& $py -X utf8 .\platform\new_task.py cable-routing --title 理线 --instruction "Route the cable through the clips."
```

然后：

1. 看一遍 `tasks/cable-routing/task.yaml` 里标了「必改」「可改」的：夹爪力、提示语、回位时 J2 先抬多高。
2. 把 `rig/local.yaml` 的 `default_task` 改成它，关掉网页服务（任务栏里最小化的黑窗口），再双击桌面图标。只关浏览器标签页不会换任务。
3. 调相机，录几条。**任务文本在采集、训练、推理三处必须一字不差。**
4. 从录好的一批里生成三样参考文件。**起始位一定要生成**，没有它，每次开采集都要先扶着臂按 Enter，推理的第一步检查也跑不了。另外两样可以不要：

   ```powershell
   & $py -X utf8 .\platform\b601_task_setup.py grid --from-recording <批次名>                    # 导出带坐标的画面，用来读下面的框
   & $py -X utf8 .\platform\b601_task_setup.py start-pose --from-recording <批次名> --episode 0   # 起始位
   & $py -X utf8 .\platform\b601_task_setup.py view-reference --from-recording <批次名> --box 垫子标志 500 205 580 290     # 俯视相机被碰歪了会提醒
   & $py -X utf8 .\platform\b601_task_setup.py brightness-targets --from-recording <批次名> --region overhead 桌面 20 20 180 110 --region wrist 墙面 20 20 240 110    # 光线变了自动调曝光
   ```

录像放在 `rig/local.yaml` 的 `data_root/<任务名>/recordings/`，是标准的 LeRobot v3 数据集，外加逐帧遥测。坐标和格式见 [硬件与数据约定](docs/硬件与数据约定.md)。

## 模型推理：接你自己的服务

训练是你自己的事，平台不管。录下来的数据是标准格式，拿去用什么训都行。

训好以后，起一个推理服务，按 [接入推理服务](docs/接入推理服务.md) 的格式收画面、回动作，把地址填进任务的 `task.yaml`：

```yaml
inference:
  server: {host: 127.0.0.1, port: 8766}   # 平台连这里
  ssh_host: null                          # 服务在别的机器上时填，平台自己建隧道
```

然后一级一级来：先不连机械臂测延迟，再空跑，最后回到采集页选「模型推理（可接管）」。跑完数一数：

```powershell
& $py -X utf8 .\platform\rollout_summary.py
```

## 目录

```
setup.cmd        第一次运行；主臂换 USB 口也再跑一次
platform/        采集和推理程序、网页、离线测试
tasks/           每个任务一个文件夹。_template 是模板，tissue-pick 是示例
rig/             本机硬件配置。local.yaml 由 setup.cmd 写，example.yaml 是每一项的说明
docs/            安全、硬件初始化、接入推理服务、排障、硬件与数据约定、手机页
state/ runtime/ .venv-lerobot/    装好以后才有，都是这台电脑自己的
```

离线测试，不连硬件：

```powershell
cd .\platform; & $py -X utf8 -m unittest discover -p "test_*.py"; cd ..
```

要改代码：`platform/` 里不要放 `__init__.py`，目录名和 Python 自带的模块同名，加了会把它挡住。

遇到问题提 issue，修好了欢迎直接提 PR。提之前跑一遍上面的离线测试，再写一句有没有在真机上试过。
