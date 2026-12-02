# Harness 代理启动

<img src="assets/icon.png" width="56" height="56" alt="Harness 标志">

Harness Proxy Launcher 是一个 Windows 桌面启动器，为 Antigravity 和 Codex（ChatGPT 桌面应用）配置进程级代理，也可以为当前用户开启 Windows 系统代理。导入 Clash / Mihomo 节点后，两款应用可以共用一个出口，也可以各自选节点。已有代理服务时，可切换到外部 HTTP 代理模式。

## 主要功能

- **内置代理**支持导入本机 Clash for Windows 配置、Clash / Mihomo 的 YAML 文件或 HTTPS 订阅。带订阅链接的配置可手动更新。
- **独立节点选择**支持共用节点、为单个应用指定节点，以及恢复跟随。节点列表支持搜索、测试所选和测试全部。每行显示上次测速时间及延迟、超时或失败，记录随当前配置保存。
- **全局代理**支持从主窗口代理卡片或托盘一键切换。使用 Windows 系统代理的应用会跟随当前共用节点或外部 HTTP 代理。关闭后恢复接管前的设置。
- **卡片测速与流量**支持点「测延迟」测试当前共用节点或外部代理，结果以毫秒显示，点击结果可重测。内置节点与节点列表共用测量记录。开启全局代理后，卡片每秒更新该入口的实际上传和下载速率，空闲时显示零，关闭时显示「—」。
- **应用启动与管理**支持自动查找本机安装、自定义可执行文件路径、单独或批量启动、重启和停止。组件管理显示进程及其角色，可设置 GPU 加速和是否纳入批量启动。接管外部会话需要确认。
- **预检与托盘**支持查看代理、安装状态和进程详情。主窗口可收进托盘，运行日志可按需展开。

## 环境要求

| 使用方式 | 所需环境 |
| --- | --- |
| 运行打包版 | Windows x64。本项目在 Windows 11 x64 上验证。发布包包含 Python 运行环境、Mihomo 内核和 Microsoft Store 应用启动组件。 |
| 从源码运行 | Windows x64、64 位 Python 3.12 和 pip。首次准备内置代理时，需要联网下载 Mihomo 内核与对应源码。 |
| 构建发布包 | 源码环境、[开发依赖](requirements-dev.txt)和系统自带的 Windows PowerShell。 |
| 启动目标应用 | 本机已安装 Antigravity 或 Codex。Antigravity 的可选浏览器代理扩展需要 Node.js 和 npx。 |

## 启动方式

### Windows 发布包

将 ZIP 完整解压到有写权限的目录，保留 EXE 同级的 `_internal` 文件夹，然后双击 `HarnessProxyLauncher.exe`。

1. 使用内置模式时，打开「代理配置」导入节点。使用外部模式时，点「使用外部代理」，再到「偏好设置」填写正在运行的 HTTP 代理地址和端口，也可在主窗口选择预设。
2. 内置模式下，打开「共用节点」选择默认节点。需要不同出口时，点击应用卡片上的节点按钮，单独选择节点或切回「跟随共用」。
3. 点击对应卡片的「启动」。如果找不到本机安装，可在「偏好设置」关闭自动查找并选择可执行文件。

### 从源码运行

在 PowerShell 中运行以下命令。

```powershell
git clone https://github.com/ChenKai22567/harness_proxy.git
Set-Location harness_proxy
python -m pip install -r requirements.txt
python bundle_mihomo.py
python main.py
```

源码模式下启动 Microsoft Store 版 Codex 前，需额外编译启动组件。在仓库根目录执行以下命令，再运行 `python main.py`。

```powershell
python -m pip install -r requirements-dev.txt
python -c "from pathlib import Path; import build; build.build_package_helper(str(Path.cwd()))"
```

### 构建发布包与桌面快捷方式

```powershell
python -m pip install -r requirements-dev.txt
python build.py --output-dir .\dist\release
.\install_desktop_shortcut.ps1 -ExecutablePath .\dist\release\HarnessProxyLauncher\HarnessProxyLauncher.exe
```

构建脚本校验固定版本 Mihomo 的归档 SHA-256，并将内核、对应源码和许可证放在发布包的 `_internal\assets\mihomo\`。分发时复制整个 `HarnessProxyLauncher` 目录。快捷方式脚本在当前用户桌面创建或更新「Harness代理启动」。省略路径时，它优先查找 `dist\HarnessProxyLauncher\HarnessProxyLauncher.exe`，找不到时使用本机 Python 启动源码。

## 配置说明

默认值见[配置示例](config.example.json)。打包版将 `config.json`、`managed_sessions.json` 和 `logs\launcher.log` 放在 EXE 同级目录，源码模式放在仓库根目录。节点、订阅、选择及测速记录位于 `%LOCALAPPDATA%\HarnessProxyLauncher\proxy\profile.json`，该文件可能含订阅凭据，请按个人配置保管。

| 设置 | 作用 |
| --- | --- |
| `proxy.mode` | `builtin` 使用内置 Mihomo，`external` 连接已有 HTTP 代理。新配置默认内置。旧配置缺少该字段时继续使用原外部代理设置。 |
| `proxy.host`、`proxy.port`、`presets` | 外部 HTTP 代理的地址、端口及可选预设。 |
| `proxy.bypass` | 逗号分隔的绕过地址，适用于两种模式。程序会补齐本机回环地址。 |
| `apps.antigravity`、`apps.codex` | 路径检测、自定义路径、批量启动和组件策略。Antigravity 另有浏览器代理扩展开关。 |
| `launcher` | 关闭时收进托盘、启动时隐藏，以及外部代理端口检查失败时是否阻止应用启动。 |

内置模式只监听 `127.0.0.1`。Codex 使用 `37891`，Antigravity 使用 `37892`，带随机密钥的内核控制接口使用 `37893`。系统代理入口在内核启动时分配端口，直接使用共用节点。遇到固定端口冲突可先释放对应端口，或切换外部模式。导入内容包括节点及其依赖的代理集合。

### 使用全局代理

在主窗口代理卡片中点击「全局代理」开关，也可从托盘右键菜单操作。首次默认关闭。内置模式若尚未配置节点，会打开导入窗口，导入成功后继续开启。外部模式会先检查所选端口。系统已有手动代理或已启用自动配置脚本时，请在提示中选择「临时接管」。

开启后，遵循当前用户 Windows 系统代理设置的应用通过所选出口建立新连接，本机地址及配置的绕过地址继续直连。应用卡片上指定的节点独立生效。该功能使用 Windows 默认连接的代理设置，TUN、独立 VPN 连接和自行设置代理的客户端由各自配置管理。

实时速率来自 Harness 本机系统代理入口的双向字节计数，包含代理协议开销。绕过地址、Codex 和 Antigravity 独立入口的连接分别走自己的路径。即使关闭全局代理，仍可单独测试节点连接延迟。

关闭全局代理或从托盘退出时，Harness 会恢复原先的代理、绕过列表、自动检测和脚本设置。收进托盘时继续转发。恢复记录仅在接管及待恢复期间保存在 `%LOCALAPPDATA%\HarnessProxyLauncher\system-proxy.json`，其中可能包含私人代理地址或脚本链接。后台恢复进程会处理启动器或内置内核的异常退出。系统关机后如有遗留记录，下次打开 Harness 时会检查恢复。

如果关闭开关后浏览器无法联网，请先查看 Windows「设置 → 网络和 Internet → 代理」。开启 Harness 前已有手动代理或自动配置脚本时，关闭后会恢复该设置。若原代理由其他客户端提供，该客户端需要继续运行。对于旧版回归测试遗留的特定 `.invalid:32497` 占位地址或测试脚本，新版在启动检查和恢复设置时会清除对应字段，保留其他代理设置。

## 预检与使用注意

- **Codex 预检**依次检查端口、HTTP CONNECT、TLS 和 ChatGPT 站点的 HTTP 响应。收到 401 或 403 仍说明站点已响应。登录、会话和模型调用请在 Codex 内确认。启动器会关闭客户端已启用的 `respect_system_proxy`、`system_proxy_fallback`（若该版本支持），并在修改现有 `config.toml` 前备份到 `$CODEX_HOME\harness-proxy-backups\` 或默认的 `%USERPROFILE%\.codex\harness-proxy-backups\`。
- **Antigravity 预检**检查本地代理入口、安装资源和 V8 快照。检测到更新安装器时，等更新结束再启动。V8 或安装资源出现版本冲突时，可完成更新后复检，或用官方安装包覆盖安装。[Antigravity 官方下载](https://antigravity.google/download)
- **切换与退出**时，已打开的应用需要重启才能接入新代理模式。内置模式下切换节点会用于新连接，既有长连接在自然重连后使用新节点。若仍有受管会话使用内置代理，托盘退出会延迟到这些会话结束。

## 技术栈与目录结构

界面使用 Python、Tk / CustomTkinter 和 Pillow，托盘使用 pystray，进程与 Windows 接口使用 psutil 和 ctypes。Mihomo 作为独立进程运行，启动器通过本地 HTTP 接口控制节点，使用 PyYAML 读取配置。Microsoft Store 版 Codex 通过 C# 启动组件和 PowerShell 保留程序包身份，Windows 发布包由 PyInstaller 构建。

```text
harness_proxy/
├── main.py                        # 程序入口与单实例启动
├── core/                          # Mihomo、系统代理接管与恢复、流量计量、节点测速及应用管理
├── gui/                           # 主窗口、对话框、控件、Windows 图标和托盘
├── assets/                        # 图标、Store 启动组件源码及 Antigravity 代理扩展
├── scripts/build_shell_icons.py   # 生成任务栏和托盘的多尺寸图标
├── tests/                         # 启动、代理、测速、进程和界面回归测试
├── config.example.json            # 默认配置示例
├── bundle_mihomo.py               # 下载并校验固定版本的内核及源码
├── build.py                       # 打包 Windows x64 发布目录
└── install_desktop_shortcut.ps1   # 创建桌面运行快捷方式
```

运行回归测试时，先准备 Mihomo。系统代理测试在临时目录保存模拟设置，通过独立的 WinINet 客户端会话验证真实内核转发、节点切换和关闭后的直连。修改当前用户 Windows 系统代理的端到端测试应在独立 Windows 测试用户或虚拟机内进行。

```powershell
python -m pip install -r requirements-dev.txt
python bundle_mihomo.py
python -B -m unittest discover -s tests
```
