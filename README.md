# Quest G01 Teleop

用 Meta Quest 3 的手柄无线操控智元 G01，把一次取放、整理或抓取动作录成机器人示范数据，可导出为原厂 ZIP 或 LeRobot v3.0 数据集。

**[首次部署](#setup)**　[准备并上传](#prepare) → [部署到 G01](#g01) → [取回配对文件](#pair) → [构建 Quest 3 启动器](#quest) → [安装到头显并连接](#quest-install)

[本地演示](#demo) · [手柄操作](#controls) · [录制和导出](#recording) · [数据格式](#data) · [更新版本](#upgrade) · [故障排查](#faq) · [开发与测试](#dev) · [MIT](LICENSE)

第一次部署需要电脑。完成配对后，日常遥操和录制只需要头显与机器人。没有实机也可以用 [Python 体验工作台](#demo)。

![工作台预览，展示设备状态、进入透视遥操和数据采集入口](assets/workbench.png)

*截图来自模拟环境。画面中的连接状态和样本都是演示数据。*

<a id="setup"></a>

## 首次部署

**先在 G01 上装接收服务，再把与这台机器人配对的 APK 装到 Quest 3。** 如果 G01 已部署，且你已有为它构建好的 APK，可以直接跳到[在头显上安装](#quest-install)。

| 顺序 | 在哪里操作 | 做完后应该看到什么 |
| --- | --- | --- |
| [1. 准备和上传文件](#prepare) | 开发电脑 | 生成校验值，G01 上出现安装目录 |
| [2. 部署 G01](#g01) | G01 的 SSH 终端 | 接收服务启动，状态接口返回 `ready` |
| [3. 取回配对文件](#pair) | G01 → 开发电脑 | 电脑上有 `receiver.crt` 和 `pair.txt` |
| [4. 构建 Quest 3 启动器](#quest) | 开发电脑 | 生成 `local/Quest-G01-Teleop.apk` |
| [5. 安装并首次连接](#quest-install) | 开发电脑 → Quest 3 | 头显显示“G01 已就绪”，自动打开工作台 |

**实机前提**　项目使用 G01 机内的 Copilot、ROS 2 Humble、`genie_msgs`、`vr_control_py`、IK 求解器、forwarder 和原厂运控。录制还需要 DLB 的 ODC 离线模式。这些组件由设备提供。原项目使用 G01 2.3.4、Ubuntu 22.04 ARM64、Python 3.10 和 Meta Quest 3。其他固件请先核对原厂路径、话题和关节顺序。

> 安装会启动接收器，并在 Copilot 场景中交接默认 VR 控制进程。请先结束遥操、录制和导出任务。已有安装请看[更新与维护](#upgrade)，不要重新生成配对文件。

<a id="prepare"></a>

### 1. 开发电脑上准备代码并上传

电脑需要 Git、Python 3.10+、SSH 和 SCP。用机器人系统页面或路由器确认 G01 的局域网 IPv4 地址，并准备一个能通过 SSH 登录机器人、可用 `sudo` 的账号。建议给机器人固定局域网地址，仅在可信网络中允许头显访问 TCP 18766（接收服务）和 18767（连接管理）。

下面用 `192.0.2.10` 和 `agi` 作示例，请替换成你自己的机器人地址和 SSH 用户名。**同一步的 PowerShell 和 Bash 命令只选一组。** 如果已经克隆仓库，从项目根目录开始，跳过前两条命令。

**Windows PowerShell**

~~~powershell
git clone https://github.com/silentmomo03/quest-g01-teleop.git
cd quest-g01-teleop
$G01_IP = "192.0.2.10"
$G01_USER = "agi"
$SHA = python -m deploy.build_release dist/g01
$SHA
scp -r dist/g01 "$G01_USER@${G01_IP}:quest-install"
ssh "$G01_USER@$G01_IP"
~~~

<details>
<summary>Linux / macOS（Bash）</summary>

~~~bash
git clone https://github.com/silentmomo03/quest-g01-teleop.git
cd quest-g01-teleop
G01_IP=192.0.2.10
G01_USER=agi
SHA=$(python3 -m deploy.build_release dist/g01)
echo "$SHA"
scp -r dist/g01 "$G01_USER@$G01_IP:quest-install"
ssh "$G01_USER@$G01_IP"
~~~

</details>

保存终端打印的 **64 位 SHA-256 校验值**。它用于检查传输的文件是否完整。`dist/g01` 和远端 `~/quest-install` 都应使用新目录。如果目录已经存在，请选一个新名字并同步替换后续路径。SSH 登录后，下面的命令就在 G01 上执行。

<a id="g01"></a>

### 2. 在 G01 上安装接收服务

**先检查环境。** 在机器人原厂界面切换到 Copilot，然后在刚才的 SSH 终端运行以下命令。

~~~bash
cd ~/quest-install
ls manifest.json deploy/install_service.py
ip -br -4 addr
cat /data/launcher/scene
printenv LOCATOR_IP AORTA_DISCOVERY_URI
/usr/bin/python3 -c "import numpy, scipy, yaml, h5py; print('Python dependencies OK')"
~~~

- `G01_IP` 要出现在机器人网卡地址中，且与第 1 步的地址一致。场景文件应以 `copilot.json` 结尾。
- `LOCATOR_IP` 是**原厂 Aorta 服务发现地址**。若只看到 `http://地址:2379`，取中间的 IPv4 地址。若没有输出，请查原厂启动配置或向设备管理员确认，不能直接用 Wi-Fi 地址代替。
- `SHA` 填写第 1 步的校验值。SSH 登录不会把电脑上的变量自动传给机器人。

**安装依赖并配对。** 先确认 G01 已安装 OpenSSL、pip 和 systemd。以下命令逐条执行，遇到错误先解决再继续。

~~~bash
G01_IP=192.0.2.10
LOCATOR_IP='替换为原厂发现地址'
SHA='替换为电脑上生成的64位校验值'
PAIR_DIR=/etc/quest-g01/pairing

sha256sum manifest.json
sudo /usr/bin/python3 -m pip install --target /opt/quest-g01/python-deps \
  -r requirements.txt -r deploy/requirements-motion.txt

sudo /usr/bin/python3 -B deploy/create_pairing.py \
  --host "$G01_IP" --pair-dir "$PAIR_DIR"

sudo /usr/bin/python3 -B deploy/install_service.py . "$SHA" \
  --host "$G01_IP" --pair-dir "$PAIR_DIR" --locator-ip "$LOCATOR_IP"
~~~

`sha256sum` 输出的第一列应与电脑上的校验值一致。ARM64 缺少可用的 Ruckig 二进制包时，需准备匹配本机 Python 和架构的 wheel，或使用 C++ 工具链构建。保留原厂 NumPy 和 SciPy 版本。若配对已经成功、安装中途失败，修正问题后复用原配对目录，跳过 `create_pairing.py`。

**检查是否就绪。** 安装器会打印 `release` 和 `backup` 路径，接收服务随系统启动。先检查服务和监听端口。

~~~bash
systemctl is-enabled quest-g01.service quest-g01-manager.socket quest-g01-start.socket
systemctl is-active quest-g01.service quest-g01-manager.socket quest-g01-start.socket
sudo ss -lnt '( sport = :18766 or sport = :18767 )'
~~~

三个单元应分别显示 `enabled` 和 `active`。接收器可能还在等原厂控制进程交接。看到两个端口都在监听后，执行下面的只读检查，确认控制器、ROS 和四路反馈已就绪。

~~~bash
(
  cd /opt/quest-g01/current || exit 1
  sudo /usr/bin/python3 -B - <<'PY'
from deploy.connection_manager_setup import receiver_client, settings
status = receiver_client(settings())("/api/ui/status")
print(status["readiness_state"], status["readiness_message"], status["session_active"])
PY
)
~~~

首次空闲时应看到 `ready G01 已就绪 False`，最后的 `False` 表示没有人正在遥操。若仍在等待，请看[故障排查](#faq)。`quest-g01-manager.service` 由连接请求按需启动，首次连接前它可以是 `inactive`。

<details>
<summary>可选：在 G01 上安装 LeRobot 导出环境</summary>

只用遥操和原厂 ZIP 可以跳过。需要导出 LeRobot 时，先让 G01 上的管理员账号可以执行 `uv`，再在安装目录运行以下命令。

~~~bash
cd ~/quest-install
sudo bash deploy/install_lerobot.sh
~~~

看到 `LeRobot dataset runtime ready` 即表示独立导出环境可以加载。导出器使用 LeRobot 0.4.4，写出 v3.0 格式。

</details>

<a id="pair"></a>

### 3. 从 G01 取回两个配对文件

**仍在 G01 的 SSH 终端。** 将客户端需要的两份文件复制到当前登录用户的私有目录。如果已有 `~/quest-client`，先确认它的来源，改用新的临时目录并同步调整后面的下载路径。

~~~bash
PAIR_DIR=/etc/quest-g01/pairing
mkdir -m 700 "$HOME/quest-client" &&
sudo install -m 600 -o "$(id -u)" -g "$(id -g)" \
  "$PAIR_DIR/receiver.crt" "$PAIR_DIR/pair.txt" "$HOME/quest-client/"
ls -l "$HOME/quest-client"
~~~

确认上面列出了 `receiver.crt` 和 `pair.txt` 后，输入 `exit` 退出 SSH，**回到开发电脑的项目根目录**。继续用第 1 步的同一个终端。如已换终端，请重新设置 `G01_USER` 和 `G01_IP`。

~~~powershell
# Windows PowerShell
New-Item -ItemType Directory -Force local/quest-client | Out-Null
scp "$G01_USER@${G01_IP}:quest-client/receiver.crt" local/quest-client/
scp "$G01_USER@${G01_IP}:quest-client/pair.txt" local/quest-client/
Get-ChildItem local/quest-client
~~~

<details>
<summary>Linux / macOS（Bash）</summary>

~~~bash
mkdir -p local/quest-client
scp "$G01_USER@$G01_IP:quest-client/receiver.crt" local/quest-client/
scp "$G01_USER@$G01_IP:quest-client/pair.txt" local/quest-client/
ls -l local/quest-client
~~~

</details>

确认 `local/quest-client/` 里有非空的 `receiver.crt` 和 `pair.txt`。**私钥 `tls.key` 只留在 G01。** 配对令牌和已配对 APK 都能用于访问机器人，请勿上传到公开仓库或分享给他人。

<a id="quest"></a>

### 4. 在开发电脑上构建 Quest 3 启动器

启动器需要内置你的 G01 地址和客户端配对文件，因此仓库没有通用 APK。电脑上安装 **JDK 17 或 21** 和 **Android SDK**。把 JDK 的 `bin` 目录加入 PATH，确保能运行 `java`、`javac` 和 `keytool`。在 Android Studio 的 SDK Manager 中安装以下组件，记下窗口显示的 SDK 根目录。

- Android SDK Platform **35**
- Android SDK Build-Tools **35.0.1**（勾选 Show Package Details 可选具体版本）
- Android SDK Platform-Tools，包含 `adb`

已安装 [Android 命令行工具](https://developer.android.com/tools/sdkmanager) 的用户也可运行 `sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.1"`。

**Windows PowerShell**（如果 SDK 装在别处，替换第一行路径）

~~~powershell
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
$env:Path = "$env:ANDROID_HOME\platform-tools;$env:Path"
java -version
javac -version
adb version
~~~

<details>
<summary>Linux / macOS（Bash）</summary>

~~~bash
export ANDROID_HOME="$HOME/Android/Sdk"  # macOS 常用路径为 "$HOME/Library/Android/sdk"
export PATH="$ANDROID_HOME/platform-tools:$PATH"
java -version
javac -version
adb version
~~~

</details>

**第一次构建**时创建自己的 APK 签名，按提示设置密码。妥善备份 `local/quest.p12` 和密码，以后更新同一应用时复用它。已有签名请跳过这条命令。

~~~text
keytool -genkeypair -keystore local/quest.p12 -storetype PKCS12 -alias quest -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Quest G01"
~~~

在设置过 `G01_IP` 的电脑终端中执行以下命令。`--receiver-host` 只填生成证书时使用的 IPv4，不带 `https://` 或端口。若电脑上只有 `python3` 命令，替换下方的 `python` 即可。

~~~bash
python android/build.py --receiver-host "$G01_IP" --pair-dir local/quest-client --keystore local/quest.p12
~~~

看到 `Verifies` 和“已生成”后，检查 `local/Quest-G01-Teleop.apk`。脚本也支持通过 `--sdk` 指定 Android SDK 根目录。

<a id="quest-install"></a>

### 5. 把 APK 安装到 Quest 3 并连接 G01

1. **手机上**打开 Meta Horizon，选择已配对的 Quest 3，在“头显设置 → 开发者模式”中打开开关。若看不到开关，请按 [Meta 的设备设置指南](https://developers.meta.com/vr/documentation/android-apps/enable-developer-mode/) 完成开发者账号和组织验证。
2. **用 USB-C 数据线连接电脑和头显**。电脑运行 `adb devices -l`，戴上头显允许这台电脑进行 USB 调试，再运行一次。设备序列号旁应显示 `device`。如果显示 `unauthorized`，请先在头显里确认授权。
3. **在电脑上安装**。以下命令假设只连接了一台 Android 设备。若有多台，请用 `adb -s 设备序列号` 代替 `adb`。

   ~~~bash
   adb install -r local/Quest-G01-Teleop.apk
   adb shell pm path local.questg1.observe
   ~~~

   安装命令应返回 `Success`，第二条命令应输出以 `package:` 开头的安装路径。如果你拿到的是已配对的 APK，请把第一条命令中的路径换成实际文件位置。

4. **在 Quest 3 上打开应用库 → 未知来源（Unknown Sources）→ Quest G01 遥操**。若列表没有刷新，可在 USB 仍连接时用下面的命令直接打开启动器。

   ~~~bash
   adb shell am start -n local.questg1.observe/local.questg1.launcher.MainActivity
   ~~~

5. 核对启动器里的机器人地址和“配对信息已载入”，点击 **连接 G01**。看到“G01 已就绪”后，Quest Browser 会自动打开工作台。浏览器显示 `127.0.0.1` 和随机端口属于头显内部中继的正常行为。
6. **先做不运动的验收**。在工作台确认配对认证已通过、场景为 Copilot、控制器运行中，双臂和夹爪都有反馈。此时可以拔掉 USB。需要开始操作时再按[手柄操作](#controls)中的步骤标定。

<a id="upgrade"></a>

### 已安装过，只想更新

| 变更 | 要做什么 |
| --- | --- |
| 只更新 G01 后端或网页 | 按第 1 步生成并上传到新的目录。在 G01 的新目录中设置新校验值 `SHA`，执行 `sudo /usr/bin/python3 -B deploy/publish_release.py . "$SHA" --name release_002`。每次选择新名称。旧安装先核对 `/etc/default/quest-g01` 含正确的 `LOCATOR_IP`。 |
| 只更新 Quest 启动器 | 复用原配对文件、签名和密码，按第 4、5 步重新构建并用 `adb install -r` 覆盖安装。 |
| 换了机器人地址、证书或令牌 | 同步更新 G01 的绑定地址、证书和配对配置，再用同一套新资料构建启动器。自签证书有效期为 365 天，请提前安排换证。 |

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
| `adb devices` 没有列出头显 | 确认开发者模式已开启，换一根支持数据传输的 USB 线或换个接口。在 Windows 上也请检查 [Meta 的 ADB 驱动及排错说明](https://developers.meta.com/vr/documentation/native/android/ts-adb/)。 |
| `INSTALL_FAILED_UPDATE_INCOMPATIBLE` | 已装应用的签名与新包不一致。使用原签名重新构建，再覆盖安装。 |
| 安装工具提示已有目录或已有安装 | 部署包需要新目录。已安装的 G01 请走[版本更新](#upgrade)，已生成的配对文件应继续复用。 |
| 头显连不上 | 检查 Wi-Fi 是否允许设备互访，18766 和 18767 是否可达，证书是否匹配当前地址。 |
| 接收服务曾被手动停止 | 保持开机自启启用，在已配对的 0.8 启动器点击连接即可按需恢复。维护、禁用或屏蔽时不会自动启动。 |
| 一直显示等待就绪 | 核对 Copilot 场景、原厂控制器、ROS bridge 和双臂、夹爪反馈。查看 `journalctl -u quest-g01.service -u quest-g01-manager.service -n 60`。 |
| 浏览器没有透视入口 | 使用支持 WebXR 透视的 Quest Browser，检查头显追踪和浏览器权限。 |
| 录制结束后有数据提示 | 检查相机覆盖、输入暂停区间和动作序列。确认录制保存成功后再开始下一条。 |
| LeRobot 导出失败 | 检查独立导出环境、磁盘空间、三路相机和动作的共同有效时段，以及 Quest 输入序号是否连续。 |

维护期间可在 G01 上运行 `sudo python3 /opt/quest-g01/current/deploy/connection_manager_setup.py --maintenance on`。维护完成后将 `on` 换成 `off`，再通过头显连接。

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
