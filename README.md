# Quest G01 Teleop

用 Meta Quest 3 的手柄无线操控智元 G01，把一次取放、整理或抓取动作录成机器人示范数据，可导出为原厂 ZIP 或 LeRobot v3.0 数据集。

**想先看看界面？** 在电脑上运行[本地演示](#demo)，只需要 Python。**手边有机器人？** 从[实机部署](#setup)开始。完成配对后，日常操作只需要头显和机器人，电脑可以离线。

[手柄操作](#controls) · [录制和导出](#recording) · [数据格式](#data) · [故障排查](#faq) · [开发与测试](#dev) · [MIT](LICENSE)

![工作台预览，展示设备状态、进入透视遥操和数据采集入口](assets/workbench.png)

*截图来自模拟环境。画面中的连接状态和样本都是演示数据。*

<a id="demo"></a>
## 在电脑上体验工作台

使用 Python 3.10 或更高版本。在终端克隆仓库，创建一个虚拟环境。

~~~bash
git clone https://github.com/silentmomo03/quest-g01-teleop.git
cd quest-g01-teleop
python -m venv .venv
~~~

在 Windows PowerShell 中运行 `.\.venv\Scripts\Activate.ps1`。在 Linux 或 macOS 上运行 `source .venv/bin/activate`。如果电脑只提供 `python3` 命令，创建环境时把 `python` 换成 `python3`。

~~~bash
python -m pip install -r requirements.txt
python -m tests.ui_preview_server
~~~

打开终端打印的完整链接，**保留末尾的 `/#ui-fixture-key`**。进入“采集样本”，选中一条示例，试着修改说明或创建导出任务。按 Ctrl+C 停止演示。数据保存在临时目录中，演示导出只生成占位文件。

本地演示不会连接 ROS 或机器人。电脑浏览器通常无法进入头显透视模式，仍然可以浏览工作台、样本和任务。

<a id="controls"></a>
## 戴上头显后怎么操作

打开“Quest G01 遥操”，点击 **连接 G01**。等待场景、控制器和双臂反馈就绪后，启动器会打开 Quest Browser。面向工作区，点击 **进入透视遥操**，先松开左右侧握键，平视前方完成标定。

| 操作 | 机器人或界面的响应 |
| --- | --- |
| 握住左／右侧握键 | 同侧手臂跟随手柄。松开暂停，重新握入时从新的手柄位置开始。 |
| 左／右扳机 | 控制同侧夹爪。首次使用先按一下同侧侧握再松开。 |
| 右手 A 单击 | 双臂复位。操作前确认两臂都有足够空间。 |
| 右手 B 按住并移动右手柄 | 控制腰部升降和俯仰。按住期间右臂暂停跟随。 |
| 按住左摇杆并推动 | 底盘前后移动或转向，松开按压或摇杆回中时停止。 |
| 推动右摇杆 | 控制头部上下和左右转动。 |
| 左手 X 按住 | 用左手射线拖动信息面板。 |
| 左手 Y 单击 | 开始录制，再按一次结束并保存。 |

首次试机先清空双臂和底盘的活动范围，确认原厂急停可用。从单臂小幅慢移开始。若跟随异常，松开侧握并按现场规程停止机器人。

<a id="recording"></a>
## 录一条示范，导出训练数据

1. 在工作台写下任务说明，例如“把蓝色杯子放入托盘”。
2. 进入遥操后按 Y，看到“录制中”再开始动作。
3. 完成后再按 Y。等到“已保存”，回到“采集样本”检查数据提示，标注成功或失败。
4. 勾选样本，点击“配置导出”。原厂 ZIP 每次导出一条，LeRobot 可合并 1–100 条样本。
5. 在“导出任务”查看进度并下载。重复导出时，系统会复用有效缓存。

**摘下头显或断网后，已经开始的采集会在 G01 上继续。** 恢复连接后先松握，再接管。结束录制要按 Y 或点击工作台的“结束当前采集”。导出不会自动剪掉暂停区间，训练前应检查时间覆盖和动作连续性。

删除原始样本会同时清理对应的单条转换缓存，已完成的导出包会保留。删除导出任务只移除导出物，原始样本保留。

<a id="setup"></a>
## 实机部署

### 先确认设备和软件

| 在哪里 | 需要准备什么 |
| --- | --- |
| G01 | 已有 Copilot 场景、ROS 2 Humble、原厂 `vr_control_py`、`genie_msgs`、IK 求解器、forwarder 和运控。录制依赖原厂 DLB 的 ODC 离线模式。 |
| 机器人系统 | Linux、systemd、Python 3.10、OpenSSL、pip、NumPy、SciPy、PyYAML、h5py。安装系统服务需要管理员权限。 |
| 开发电脑 | Python、Git、SSH/SCP。构建启动器还需要 JDK 17 或 21、Android SDK Platform 35、Build Tools 35.0.1 和 ADB。 |
| Quest 3 | Touch 手柄、支持透视的 Quest Browser。通过 USB 安装时打开开发者模式并允许调试。 |
| 网络 | 头显能够访问 G01 的 TCP 18766 和 18767。建议给 G01 分配稳定的局域网 IPv4 地址。 |

原项目使用的环境是 G01 2.3.4、Ubuntu 22.04 ARM64 和 Quest 3。仓库提供适配层和工具，原厂控制器、求解器、模型、固件和数据需由设备环境提供。其他型号或固件先核对话题、关节顺序、路径和录制接口。

**安装会让项目接管 Copilot 中的默认 VR 控制进程。** 请在没有遥操、录制和导出任务时操作，保留原厂保护设置。两个服务端口仅向可信局域网开放。

### 1. 在开发电脑生成部署目录

以下示例使用 Bash，假设已经完成上面的克隆和虚拟环境准备。将示例地址、登录账号换成自己的。Windows 用户可以在 PowerShell 中直接运行同名 Python 脚本，并将示例中的变量换成实际值。

~~~bash
G01_IP=192.0.2.10
G01_USER=agi
python -m deploy.build_release dist/g01
scp -r dist/g01 "${G01_USER}@${G01_IP}:quest-install"
~~~

记下第一条 Python 命令输出的 64 位 SHA-256 校验值，下一步安装要用。远端 `~/quest-install` 应为新目录。部署工具只复制运行和安装所需的文件。

### 2. 在 G01 上安装接收服务

登录机器人后，进入刚上传的目录。下面三个变量需要你填写。**`G01_IP` 是头显连接的地址，`LOCATOR_IP` 是原厂 Aorta 服务发现地址**，请从本机原厂配置中确认后者。

~~~bash
cd ~/quest-install
G01_IP=192.0.2.10
LOCATOR_IP='替换为原厂发现地址'
SHA='替换为开发电脑生成的校验值'

sudo /usr/bin/python3 -m pip install --target /opt/quest-g01/python-deps -r requirements.txt -r deploy/requirements-motion.txt
sudo /usr/bin/python3 -B deploy/create_pairing.py --host "$G01_IP" --pair-dir /etc/quest-g01/pairing
sudo /usr/bin/python3 -B deploy/install_service.py . "$SHA" --host "$G01_IP" --pair-dir /etc/quest-g01/pairing --locator-ip "$LOCATOR_IP"
~~~

如果 ARM64 环境没有可用的 Ruckig 二进制包，需准备与本机 Python 和架构匹配的 wheel，或用 C++ 工具链在本机构建。先完成依赖安装再继续。原厂 ROS 环境中的 NumPy 和 SciPy 保持原版本。

接收器随系统启动，等待 Copilot、网络和 ROS bridge 就绪。它不会自行切换场景。用以下命令确认服务状态。

~~~bash
systemctl status quest-g01.service quest-g01-manager.socket quest-g01-start.socket --no-pager
journalctl -u quest-g01.service -n 40 --no-pager
~~~

如需 **LeRobot 导出**，在 G01 上准备好 `uv` 后执行 `sudo bash deploy/install_lerobot.sh`。导出器在独立环境中安装 LeRobot 0.4.4，写出 v3.0 格式。仅使用遥操和原厂 ZIP 时可跳过。

### 3. 从 G01 取回客户端配对文件

在机器人上执行以下命令，只导出客户端所需的两份文件。

~~~bash
mkdir -m 700 "$HOME/quest-client"
sudo tar -C /etc/quest-g01/pairing -cf - receiver.crt pair.txt | tar -C "$HOME/quest-client" -xf -
~~~

回到开发电脑的项目目录，使用第 1 步的地址和账号。

~~~bash
mkdir -p local
scp -r "${G01_USER}@${G01_IP}:quest-client" local/
~~~

**`tls.key` 私钥只留在机器人上。** `pair.txt` 和已配对 APK 能用于访问这台设备，请妥善保管。证书有效期为 365 天。更换地址或续期时需同步更新接收器证书和启动器配对资料。

### 4. 在开发电脑构建并安装启动器

将 `ANDROID_HOME` 指向 SDK 目录，确认 `java`、`javac`、`keytool` 和 `adb` 在 PATH 中。首次安装请创建自己的签名。以后更新同一应用时复用这份签名。

~~~bash
keytool -genkeypair -keystore local/quest.p12 -storetype PKCS12 -alias quest -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Quest G01"
python android/build.py --receiver-host "$G01_IP" --pair-dir local/quest-client --keystore local/quest.p12
adb devices
adb install -r local/Quest-G01-Teleop.apk
~~~

签名密码按提示输入。安装完成后打开头显里的“Quest G01 遥操”，按照[手柄操作](#controls)完成首次连接。仓库不发布通用 APK，每台机器人的地址和配对凭据不同。

<a id="data"></a>
## 数据存在哪里

原厂样本位于 G01 的 `/data/record/<UUID>/`。项目将额外的手柄输入与采集事件放到同一条样本的 `quest/` 目录，导出成果默认写入 `/data/agi/quest-service/exports/`。

| 内容 | 含义 |
| --- | --- |
| `quest/input.jsonl` | 手柄原始输入、坐标转换后的 VRData 和接收时间，位于新增滤波处理之前。 |
| `quest/input_events.jsonl`、`quest/alignment.json` | 输入暂停／恢复事件和时间索引。 |
| `record/raw_joints.h5` 的 `action/joint/position` | 原厂记录的最终关节目标。正常跟随且启用平滑时，包含 IK 前后处理的效果。 |
| `record/raw_joints.h5` 的 `state/joint/position` | 机器人实际测得的关节位置，可能与目标有差异。 |

LeRobot 数据按 **30 FPS** 对齐，包含头部、左腕、右腕三路 RGB 图像。`action` 和 `observation.state` 都是 16 维，顺序为左臂 7 关节、右臂 7 关节、左夹爪、右夹爪。关节单位是 rad。动作取该时刻最近已发布的目标，夹爪命令范围为 0–1。实测状态使用线性插值，夹爪开度以米表示。

头部、腰部和底盘可以遥控，目前不在这 16 维向量中。转换时不会再做一次运动去抖，也不会重写旧样本。

## 双臂跟随是怎么实现的

1. 每只手独立记录握入时的位置和方向。Quest 的相对位姿转换成原厂接口接受的 VRData。
2. 原厂控制器计算末端目标后，按手部速度自适应地平滑位置和姿态。移动慢时抑制细抖，移动快时减弱滤波。
3. 原厂逆运动学求解器（IK）把这个目标换算成关节角度。Ruckig 从最近成功发布的关节位置、速度和加速度继续生成轨迹。
4. 原厂控制器执行保护检查并发布指令。工作台通过 ROS bridge 读取目标和实测反馈。

[运动配置](configs/arm_smoothing.json)可分别开关两层平滑。默认轨迹约束为 1.5 rad/s、8 rad/s² 和 500 rad/s³。轨迹层不另设关节位置范围，原厂 IK 和执行端的保护仍生效。控制周期迟到超过 50 ms 时不补发旧帧，超过 200 ms 会核对最新状态，满足条件后恢复。诊断位于 `/quest/copilot/timing` 的 `smoothing` 字段。

<a id="faq"></a>
## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 头显连不上 | 检查 Wi-Fi 是否允许设备互访，18766 和 18767 是否可达，证书是否匹配当前地址。 |
| 接收服务曾被手动停止 | 保持开机自启启用，在已配对的 0.8 启动器点击连接即可按需恢复。维护、禁用或屏蔽时不会自动启动。 |
| 一直显示等待就绪 | 核对 Copilot 场景、原厂控制器、ROS bridge 和双臂、夹爪反馈。查看 `journalctl -u quest-g01.service -u quest-g01-manager.service -n 60`。 |
| 浏览器没有透视入口 | 使用支持 WebXR 透视的 Quest Browser，检查头显追踪和浏览器权限。 |
| 录制结束后有数据提示 | 检查相机覆盖、输入暂停区间和动作序列。确认录制保存成功后再开始下一条。 |
| LeRobot 导出失败 | 检查独立导出环境、磁盘空间、三路相机和动作的共同有效时段，以及 Quest 输入序号是否连续。 |

维护期间可在 G01 上运行 `sudo python3 /opt/quest-g01/current/deploy/connection_manager_setup.py --maintenance on`。维护完成后将 `on` 换成 `off`，再通过头显连接。普通更新请将新部署目录复制到 G01，在该目录执行 `sudo python3 -B deploy/publish_release.py . "$SHA" --name release_002`，每次使用新名称和本次校验值。旧安装请先确认 `/etc/default/quest-g01` 中有正确的 `LOCATOR_IP`。

<a id="dev"></a>
## 开发与测试

| 想改哪部分 | 从这里开始 |
| --- | --- |
| 头显连接和 Android 构建 | [android/](android/) |
| 工作台与沉浸式面板 | [quest.html](quest.html)、[quest_ui.js](quest_ui.js)、[ui_spatial.js](ui_spatial.js) |
| 配对、启动、维护 | [quest_connection_manager.py](quest_connection_manager.py)、[deploy/](deploy/) |
| 手柄输入和双臂控制 | [quest_native_input.py](quest_native_input.py)、[quest_vr_control.py](quest_vr_control.py)、[arm_smoothing.py](arm_smoothing.py) |
| 数据采集和管理 | [recording.py](recording.py)、[recording_management.py](recording_management.py) |
| 导出与时间对齐 | [lerobot_export.py](lerobot_export.py)、[lerobot_alignment.py](lerobot_alignment.py) |

在已激活的虚拟环境运行以下命令即可验证本地逻辑。安装 JDK 可同时运行 Android 中继测试。离线回放使用合成输入，图表反映算法输出，无法替代实机延迟测量。

~~~bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -v
python -m verification.check_arm_smoothing --out local/replay
~~~

空间面板测试需要 Node.js 20 或更高版本。浏览器测试使用 Playwright 和模拟的 WebXR 输入。

~~~bash
npm ci
npm test
npx playwright install chromium
npm run test:browser
~~~

[tests/](tests/) 是本地回归测试。[verification/](verification/) 还包含机上诊断工具。部分工具会重启接收服务、创建录制或删除专用测试样本。使用前先读脚本开头的说明和 `--help`，不要在采集作业中运行整套机上验证。

## 许可证

项目源代码采用 [MIT 许可证](LICENSE)。原厂软件、固件、Android SDK 及第三方依赖遵循各自的许可。本仓库不包含设备密钥、已配对安装包、原厂二进制文件或实际录制数据。
