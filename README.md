<div align="center">
  <img src="desktop/src/static/brand_logo.png" width="104" height="104" alt="AgentHub Logo">
  <h1>AgentHub · 每日签到中心</h1>
  <p><strong>一款 Windows 桌面端的 AI 平台每日签到聚合工具</strong> —— 聚合 12 个常用 AI 与智能体平台，一键签到、只读体检、自动定时、凭据本地加密。</p>
  <p>
    <a href="https://github.com/WYH-5620/AgentHub/releases"><img src="https://img.shields.io/badge/version-3.2.4--agenthub.7-6d5efc" alt="Version"></a>
    <img src="https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078d6" alt="Platform">
    <img src="https://img.shields.io/badge/python-3.11%2B-f2c43d" alt="Python">
    <img src="https://img.shields.io/badge/WebView2-pywebview-2ea44f" alt="WebView2">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-CC%20BY--NC--SA%204.0-lightgrey" alt="License"></a>
  </p>
</div>

> **许可与合规声明（使用前请阅读）**
> - 本项目基于上游开源项目 [Ayanguser/SigninHub](https://github.com/Ayanguser/SigninHub)（CC BY-NC-SA 4.0）二次开发，进行了桌面端架构重构与大量功能扩展；修改部分同样依据 **CC BY-NC-SA 4.0** 开源，**仅供学习、研究与个人交流，禁止任何商业用途**。
> - 各平台的名称与 LOGO 归各自公司/权利人所有，仅用于标识本软件支持的平台，不代表任何平台官方背书。使用自动签到功能可能受各平台用户协议约束，请自行评估并合理使用，作者不对账号积分变动、活动调整或封禁等后果负责。
> - 所有账号凭据仅保存在你自己的电脑上（使用 **Windows DPAPI** 加密，只有当前 Windows 用户可解密），**本软件没有任何远端服务器，不上传你的账号或 Cookie**。

---

## 目录

- [界面预览](#界面预览)
- [已支持的 12 个平台](#已支持的-12-个平台)
- [核心功能亮点](#核心功能亮点)
- [快速开始（直接下载 exe）](#快速开始直接下载-exe)
- [数据存储与彻底卸载](#数据存储与彻底卸载)
- [从源码运行](#从源码运行)
- [一键打包为 exe](#一键打包为-exe)
- [运行测试](#运行测试)
- [项目目录结构](#项目目录结构)
- [开发文档](#开发文档)
- [许可、署名与作者](#许可署名与作者)

---

## 界面预览

以下截图均由 **AgentHub `3.2.4-agenthub.7` 真实前端界面** 渲染，演示账号与数值全部为模拟数据：

**深色主题 · 账号卡片（三格宫格方案，展示余额 / 今日积分 / 连续天数与备注）**

![AgentHub 深色主题账号卡片](docs/images/screenshot-main-dark.png)

**四种卡片展示方案（三格宫格 / 主副分层 / 极简分栏 / 整齐列表，右上角下拉框一键热切换）**

<div align="center">
  <img src="docs/images/themes-4schemes-light.png" width="760" alt="四种卡片展示方案">
</div>

**浅色主题 · 12 平台官方 LOGO 与匿名接口连通自检**

![AgentHub 浅色主题平台自检](docs/images/screenshot-platforms-light.png)

> 想直接在浏览器里交互预览卡片效果？也可以直接用浏览器打开本仓库的 `demo/card_metrics_demo.html`（纯前端模拟数据演示页，无需安装任何环境）。

---

## 已支持的 12 个平台

| 平台 | 标识 (`key`) | 登录 / 凭据接入方式 | 版本 / 站点支持 | 签到与展示说明 |
| --- | --- | --- | --- | --- |
| WorkBuddy | `workbuddy` | 官方 OAuth 网页授权 / 粘贴 Token | 国内版 `codebuddy.cn`、国际版 `workbuddy.ai` | 每日签到积分；二维码登录页已在真实窗口黑盒验证 |
| 豆包 | `doubao` | 本机 Edge 网页登录（扫码/手机号自动识别）或粘贴 Cookie | 网页版豆包 | 重点适配；签到采用无头浏览器加载页面 SDK 完成签名 |
| TeleAgent | `teleagent` | Edge 网页登录自动采集 `x-token` 或手动粘贴 | 天翼云 TeleAgent | 每日任务积分；连续栏按官方口径显示「已领天数」 |
| 小浣熊 | `raccoon` | Edge 网页扫码 / 短信验证码登录或粘贴 Cookie / JWT | 商汤小浣熊 Raccoon | 每日积分发放，自动管理刷新令牌，拒绝游客态误判；遇滑块风控自动拉起浏览器滑块协助领取 |
| Loomy | `loomy` | Edge 网页登录采集或导入 `auth-session.json` | 讯飞 Loomy | 每日登录积分与签到状态读取；纯网页会话可领时提示到 Loomy 客户端「立即领取」（不虚报已领） |
| AStudio | `astudio` | Edge 网页登录采集或导入 `astron-session.json` | 讯飞星辰 AStudio | 每日弹窗奖励积分与连签指标读取 |
| Trae | `trae` | Edge 网页登录采集、本机 Trae 会话导入或粘贴 Token | 国内版 `trae.cn`、国际版 `trae.ai` | 每日登录积分与连续天数展示 |
| Qoder | `qoder` | 官方 OAuth PKCE 设备流授权 / 本机 `auth.v1.dat` | 阿里 Qoder | 每日权益领取，卡片主指标标签为 `Credits` |
| MiniMax | `minimax` | Edge 网页登录采集（处理滑块与关闭窗口自动识别） | MiniMax Agent | 每日签到，关闭登录窗口后自动结束「登录中」状态 |
| 华为码道 | `huawei` | Edge 网页登录采集 | 华为 DevCloud 码道 CodeArts | 每日活动积分，已优化登录页验证码加载稳定性 |
| 智谱清言 | `zhipu` | Edge 网页登录采集 | 智谱清言 `chatglm.cn` | 每日登录积分（本地 X-Sign 签名） |
| 百度搭子 | `dumate` | Edge 网页登录采集 | 百度智能云 DuMate | 每日登录奖励（BDUSS + bce-user-info） |

---

## 核心功能亮点

- **一键签到 + 只读体检双模式**
  - 「只读体检」只查询凭据有效性、余额与今日签到状态，**绝不执行签到领取**，适合刚添加账号后验证登录态；体检结果也会实时刷新卡片上的剩余额度与右上角今日状态胶囊（避免出现「已经签过却显示签到成功」或「体检后余额不更新」）。
- **四种卡片展示方案 + 深浅色热切换**
  - 保留右上角深色 / 浅色一键切换；旁边下拉框提供 `三格宫格`、`主副分层`、`极简分栏`、`整齐列表` 四种指标排版方案，切换即时生效并写入 `settings.json` 自动记忆，无需重启。
  - 三格指标自动智能解析各平台返回原文：剩余额度（或积分余额 / Credits）、今日积分（已获得 `+N` 或待领取 `可领 +N` 提示）、连续签到天数（TeleAgent 显示已领天数）。
- **卡片备注功能**
  - 双击卡片名称或点击名称旁小铅笔即可设置备注（最多 20 个码点，支持 emoji 计数），气泡快捷编辑支持 Enter 保存、Esc / 点击外部取消、留空恢复默认名称；也可在「编辑」弹窗中修改。
- **多种登录与导入方式**
  - 点击「网页登录」弹出**本机 Microsoft Edge** 窗口（非内嵌壳），扫码或手机号登录后自动识别凭据；右下角有「登录中」悬浮状态卡，可随时取消或自动感知关闭窗口。
  - 支持官方 OAuth（WorkBuddy、Qoder 等）、手动粘贴 Cookie / Token / JSON、本机客户端会话导入等多种添加方式。
- **每日定时自动签到**
  - 内置调度器支持每日定时签到（默认 `08:30`）与启动后自动补签（防止白天没开机漏签），支持开机自启（写入 `HKCU\...\Run` 并支持最小化到托盘启动）与同日防重复执行。
- **原生桌面体验与全分辨率自适应**
  - 基于 `pywebview`（WinForms + WebView2）单文件 exe，无控制台黑框；内嵌 `PerMonitorV2` DPI 感知清单与 `asInvoker` 权限（无需管理员），适配 Windows 10 / 11 高分屏、多显示器与不同缩放比例；带系统托盘图标与退出清理。
- **本地安全与干净的卸载机制**
  - 内嵌 HTTP 服务仅绑定 `127.0.0.1` 随机端口，所有 `/api/*` 需携带随机 `X-Auth-Token`，并校验 Host / Origin 白名单与 CSP。
  - 敏感凭据通过 Windows DPAPI（`CryptProtectData`）加密存储。
  - 自带「清空本地数据」按钮与外部初始化标记，避免清空数据目录后又被旧版迁移逻辑「复活」账号。

---

## 快速开始（直接下载 exe）

### 1. 系统要求

- **Windows 10 或 Windows 11**（x64，任意版本）。
- 已安装 **Microsoft Edge 浏览器**（Windows 10/11 默认自带），用于网页登录采集与豆包页面签名。
- 已安装 **Microsoft Edge WebView2 Runtime**（Windows 11 与较新的 Windows 10 通常已预装；若启动时提示缺少 WebView2，请前往[微软官方页面](https://developer.microsoft.com/microsoft-edge/webview2/)下载 Evergreen Standalone Installer 安装）。
- 普通用户**无需安装 Python**。

### 2. 下载与校验

前往仓库右侧 [**Releases**](https://github.com/WYH-5620/AgentHub/releases) 页面（最新版本标签 `v3.2.4-agenthub.7`），下载：

- `AgentHub.exe`（单文件免安装，约 68.80 MiB）
- `SHA256SUMS-PC.txt`（SHA256 校验单）

放到同一个文件夹后，在该目录打开 PowerShell 校验文件完整性：

```powershell
(Get-FileHash -Algorithm SHA256 .\AgentHub.exe).Hash.ToLower()
```

核对输出是否与 `SHA256SUMS-PC.txt` 第一列哈希一致：

```text
4cb9ac056f5b6747cb912cc004b81d5ac5a50424d7dbd9c7b43dbcf6ba0f4a82
```

### 3. 首次运行与杀软说明

- 本程序为个人开源作品，**未购买商业代码签名证书**。首次双击运行时，Windows SmartScreen 可能弹出「Windows 已保护你的电脑」，点击 **「更多信息」 → 「仍要运行」** 即可。
- 部分安全软件可能对 PyInstaller 单文件可执行程序进行启发式提示。本项目打包时已关闭 UPX 压缩、移除了容易触发启发式误报的加密库打包依赖（改用 Windows 原生 CNG / DPAPI），并通过常见杀软实测；但不同杀软病毒库策略各异，如仍遇提示，请先核对上方 SHA256 或选择「[从源码运行](#从源码运行) / [自行打包](#一键打包为-exe)」。

### 4. 基本使用步骤

1. 双击 `AgentHub.exe` 打开主界面。
2. 点击右上角或「平台接入与自检」页签中的 **「＋ 添加账号」**，选择平台与登录方式（推荐网页登录，在弹出的 Edge 窗口里正常登录即可自动抓取凭据）。
3. 添加后点击卡片上的 **「体检」** 或顶部 **「只读体检全部」**，确认凭据有效、余额显示正常。
4. 点击 **「签到」** 或 **「一键签到」** 完成今日领取；在 **「设置」** 中可开启每日定时签到与开机自启。
5. 想要个性化界面？用右上角的 **「浅色 / 深色」按钮** 和 **主题方案下拉框** 热切换四种卡片排版；双击账号名称即可写备注。

---

## 数据存储与彻底卸载

### 数据保存在哪里？

默认全部保存在本机用户目录下（不写安装目录、不需要管理员权限）：

```text
%LOCALAPPDATA%\AgentHub\          （例如 C:\Users\<你的用户名>\AppData\Local\AgentHub\）
├── accounts.json                 # 账号信息（凭据字段经 Windows DPAPI 加密存储）
├── history.db                    # 本地签到历史（SQLite）
├── settings.json                 # 界面主题、深浅色、定时签到等设置
├── state.json                    # 调度器自动批次日期记录（有自动签到后才生成）
├── browser_profiles\             # 豆包等平台无头签名用的持久浏览器上下文缓存
├── login_profiles\               # 网页登录的一次性临时浏览器目录（登录结束或取消自动删除，启动自动清扫）
└── logs\                         # 预留日志目录
```

- 高级用户可用环境变量 `AGENTHUB_DATA` 指定自定义数据目录（优先级最高）。
- 程序还在注册表 `HKCU\Software\AgentHub` 下保存 4 个初始化标记值（`Initialized`、`LegacyMigrationDone`、`Version`、`UpdatedAt`，**不含任何账号凭据**），用于区分「首次安装」和「用户主动清空了数据目录」，防止删库后自动迁移旧数据导致账号复活。

### 如何彻底清空或卸载？

- **方式一（推荐，软件内一键完成）**：打开软件 → 右上角 **「⚙ 设置」** → 找到 **「本地数据目录」** 区域 → 点击 **「清空本地数据」**，按提示确认即可清空账号、签到历史与界面设置，且不会被旧数据复活机制干扰。
- **方式二（手动彻底卸载，连注册表标记也清掉）**：
  1. 完全退出软件（任务栏右下角托盘图标右键退出，确认任务管理器中没有 `AgentHub.exe`）；
  2. 删除文件夹 `%LOCALAPPDATA%\AgentHub`；
  3. 若希望下次打开视同全新首次安装，再删除注册表项 `HKCU\Software\AgentHub`（可使用 `reg delete "HKCU\Software\AgentHub" /f`）；
  4. 删除 `AgentHub.exe` 即可，本程序为绿色单文件软件，无其他系统残留服务。

---

## 从源码运行

### 1. 准备环境

- Windows 10 / 11 x64，已安装 **Git** 与 **Python 3.11 x64**（推荐 3.11 以获得最广泛的 Windows 10 兼容性；其他 Python 3.11+ 版本一般也可）。
- 安装 `py` 启动器（Python 官方 Windows 安装包默认附带）。

### 2. 克隆并安装依赖

```powershell
git clone https://github.com/WYH-5620/AgentHub.git
cd AgentHub

# 建议在 desktop\build\venv 下创建虚拟环境（与打包脚本保持一致）
py -3.11 -m venv desktop\build\venv
.\desktop\build\venv\Scripts\python.exe -m pip install -r desktop\requirements-build.txt
```

### 3. 启动源码

```powershell
.\desktop\build\venv\Scripts\python.exe desktop\src\app.py
```

开发调试时如需隔离数据目录（不想读写默认的 `%LOCALAPPDATA%\AgentHub`），可在启动前设置环境变量：

```powershell
$env:AGENTHUB_DATA = "$PWD\desktop\build\dev_data"
.\desktop\build\venv\Scripts\python.exe desktop\src\app.py
```

命令行参数：支持传入 `--minimized` 让窗口以最小化/托盘方式启动（开机自启项默认使用该参数）。

---

## 一键打包为 exe

仓库已内置完整的 PyInstaller 打包配置与 PowerShell 一键脚本：

```powershell
powershell -ExecutionPolicy Bypass -File desktop\build_exe.ps1
```

脚本会自动完成：
1. 在 `desktop\build\venv` 创建虚拟环境（优先 `py -3.11`）并安装锁定版本依赖 `requirements-build.txt`；
2. 把 `TEMP`、`TMP`、pip 缓存和 PyInstaller 缓存全部限制在 `desktop\build\` 内，避免向系统盘散落临时文件；
3. 按 `desktop\AgentHub.spec` 执行单文件、无控制台、无 UPX 压缩打包；
4. 输出到 `desktop\dist\AgentHub.exe`，并复制一份到 `release\AgentHub.exe` 同时生成 `release\SHA256SUMS-PC.txt`。

可用参数：
- `-SkipCopyRelease`：只输出到 `desktop\dist\`，不复制到 `release\`。
- `-DistPath <路径>`：自定义 `dist` 输出目录。

打包后如需修改或重新生成应用图标、官方 LOGO：

- `desktop/scripts/make_agenthub_assets.py`：由 `assets_brand/` 原图重新生成应用图标（`icon.ico`、`icon.png`）、深浅适配界面 Logo 与微信二维码静态资源（当前唯一的应用图标生成入口）；
- `desktop/scripts/make_platform_logos.py`：从 `assets_brand/platform_logos/` 归档的官方 SVG/PNG 原图重新生成 12 平台界面 LOGO（10 个 `128×128`、`dumate` `144×144`、`trae` `48×48` 官方源规格；自动使用脚本所在位置定位项目根目录，离线处理无需联网；不依赖本地 `logo_candidates/` 候选缓存，全新克隆仓库即可自包含重生成）。

---

## 运行测试

本仓库在 `desktop/tests/` 公开了 **3 个测试入口脚本 + 1 个二维码像素识别辅助库**（`qr_image_detector.py`），全部使用伪造凭据或隔离沙箱目录，**不包含也不读取你的真实账号数据**：

- **源码集成冒烟测试（无需打包、无需真实账号，最快）**：

  ```powershell
  python desktop/tests/smoke_src.py
  ```

  使用隔离数据目录 `desktop/build/test_data` 与本地回环 HTTP 服务，**不触发签到领取、不使用真实凭据**。其中 `live_probe_shape_*` 项会联网对 11 个平台的**只读体检接口**发送语法合法的无效假凭据做容错探测（断言绝不误报 `success`/`already`），因此运行需要联网；若个别平台接口超时导致该探测项失败，其余本地测试不受影响。结果同时写入 `desktop/tests/smoke_src_results.json`（不入库）。

- **打包后真 exe 黑盒 E2E 测试**：先运行 `desktop\build_exe.ps1` 打包，再运行：

  ```powershell
  python desktop/tests/test_exe_e2e.py
  # 也可指定已有 exe 原位测试（不复制覆盖）：
  python desktop/tests/test_exe_e2e.py --exe release/AgentHub.exe --skip-copy
  ```

  E2E 会在桌面真实拉起 exe 与 Edge 登录窗口做黑盒断言（二维码像素识别依赖辅助文件 `qr_image_detector.py`，**请勿删除**），运行前请确认不会误关测试窗口。结果输出在 `desktop/tests/exe_artifacts/`（含 `exe_e2e_results.json`、`live.log` 与 `screenshots/`）。测试脚本均已加 `main()` 保护，`import` 不会执行清理或测试。

- **关闭行为独立验证**（测试 `release/AgentHub.exe` 关窗入托盘与彻底退出）：

  ```powershell
  python desktop/tests/verify_clean_exit.py
  ```

详见 [desktop/tests/README.md](desktop/tests/README.md)。

---

## 项目目录结构

开源仓库包含的核心目录如下（本地开发时还会生成 `build/`、`dist/`、`release/` 等被 `.gitignore` 排除的目录）：

```text
AgentHub/
├── .github/                      # GitHub 社区模板（Issue 结构化表单、PR 模板与安全报告跳转链接）
│   ├── ISSUE_TEMPLATE/
│   │   ├── bug_report.yml        # Bug 报告表单（14 项平台下拉：12 平台+通用/打包，含问题分类与必填脱敏确认）
│   │   ├── feature_request.yml   # 功能与新平台建议表单
│   │   └── config.yml            # 模板入口配置（保留空白 Issue，附私密漏洞上报链接）
│   └── pull_request_template.md  # Pull Request 提交自检模板
├── .gitignore                    # Git 忽略规则（已严格排除凭据、构建缓存与本地测试证据）
├── LICENSE                       # CC BY-NC-SA 4.0 完整英文法律条款原文
├── NOTICE.txt                    # 第三方品牌 LOGO、图标素材与依赖声明
├── README.md                     # 本说明文件
├── SECURITY.md                   # 安全政策、私密漏洞报告入口与凭据脱敏红线
├── CONTRIBUTING.md               # 开发环境、测试规范、提交自检与许可证边界指南
├── CODE_OF_CONDUCT.md            # 社区行为准则（Contributor Covenant 2.1 官方中英双语版）
├── assets_brand/                 # 品牌原图、联系二维码原图与 12 平台官方 LOGO 原图归档（含来源 JSON）
├── demo/                         # 纯前端模拟数据卡片预览页（不打包进 exe）
│   ├── card_metrics_demo.html
│   └── assets/
├── desktop/                      # Windows 桌面端主体（核心中的核心）
│   ├── AgentHub.spec             # PyInstaller 打包配方
│   ├── build_exe.ps1             # 一键打包 PowerShell 脚本
│   ├── requirements-build.txt    # 锁定版本的 Python 依赖清单
│   ├── assets/                   # icon.ico、icon.png、Windows manifest.xml（DPI / 权限清单）
│   ├── scripts/                  # 图标、品牌静态资源与官方 LOGO 生成脚本
│   ├── src/                      # Python 后端 + pywebview 桌面壳 + 前端静态文件
│   │   ├── app.py                # 程序入口：pywebview 窗口、托盘、单实例、生命周期
│   │   ├── api_server.py         # 本地 127.0.0.1 HTTP 服务（Token / Host / Origin 鉴权）
│   │   ├── config.py             # 数据目录优先级、设置、路径、外部初始化标记
│   │   ├── storage.py            # 账号与签到历史存取（SQLite + DPAPI）、备注清洗
│   │   ├── dpapi.py              # Windows DPAPI 加解密 ctypes 封装
│   │   ├── runner.py             # 签到 / 体检任务调度与执行线程
│   │   ├── scheduler.py          # 每日定时签到、启动补签、开机自启管理
│   │   ├── browser_mgr.py        # Edge 网页登录管理、凭据采集、无头签名浏览器上下文
│   │   ├── local_import.py       # 本机客户端会话与本地凭据导入
│   │   ├── platforms/            # 12 个平台适配器与统一注册表（__init__.py 显式导入全部平台）
│   │   └── static/               # 前端 index.html、styles.css、app.js、品牌图与 logos/
│   └── tests/                    # 冒烟测试、真 exe E2E、退出验证、二维码像素识别器
└── docs/                         # 公开文档与 README 截图
    ├── 开发交接文档.md
    ├── 目录结构详解.md
    ├── 修复与排障记录.md
    └── images/                   # README 展示截图（全部为模拟数据）
```

更详细的逐文件职责、行数、模块调用关系、打包内嵌映射和运行时目录说明，请阅读 [`docs/目录结构详解.md`](docs/目录结构详解.md)。

---

## 开发文档

| 文档 | 说明 |
| --- | --- |
| [`docs/开发交接文档.md`](docs/开发交接文档.md) | 完整的桌面版开发交接文档：架构设计、各平台适配细节、HTTP API 速查、已修复问题清单、回归测试口径 |
| [`docs/目录结构详解.md`](docs/目录结构详解.md) | 逐目录、逐模块详细介绍（含本地开发缓存/测试产物目录说明与可安全清理项分级） |
| [`docs/修复与排障记录.md`](docs/修复与排障记录.md) | 杀软误报治理、平台登录与签到疑难问题修复记录 |
| [`desktop/tests/README.md`](desktop/tests/README.md) | 测试脚本说明与运行注意事项 |
| [`SECURITY.md`](SECURITY.md) | 安全政策、私密漏洞报告渠道、凭据脱敏红线与依赖安全边界说明 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 开发环境搭建、测试要求、代码约定、PR 自检与许可证边界 |
| [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) | 社区行为准则（Contributor Covenant 2.1 官方中英双语版），规范友好交流与违规举报处理流程 |

### 问题反馈、漏洞报告与参与共建

- **反馈 Bug 或提功能建议**：请前往 [**Issues → New issue**](https://github.com/WYH-5620/AgentHub/issues/new/choose)，使用「🐛 问题反馈」或「✨ 功能建议」表单提交（也可以直接写空白 Issue）。**切勿在公开 Issue 中粘贴 Cookie、Token、密码、未脱敏的登录二维码或原始 `accounts.json`**。
- **报告安全漏洞**：请走 [GitHub 私密安全通告入口](https://github.com/WYH-5620/AgentHub/security/advisories/new)（已开启 Private Vulnerability Reporting），不要公开披露细节，详见 [`SECURITY.md`](SECURITY.md)。
- **提交 Pull Request**：请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)，并按 [PR 模板](.github/pull_request_template.md) 的清单完成自检（注意 `.gitignore` 对 `docs/*`、`desktop/tests/*` 的默认排除与 `!` 放行规则）。
- **社区行为准则**：参与社区讨论、提交 Issue 或 PR 请共同遵守 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)（友善尊重、建设性交流，违规举报联系方式见文件内「执行」章节）。
- **关于 GitHub 许可证徽标显示**：`LICENSE` 为 CC BY-NC-SA 4.0 官方英文完整法律条款原文，官方纯文本首行不带 `Creative Commons` 字样，故 GitHub 自动识别器会标为 `NOASSERTION`；这是官方文本格式导致的正常识别现象，法律条款本身完整有效。

> 注：上述开发文档整理自作者本地开发记录，文中提及的 `docs/fix_*`（本机测试证据）、`docs/tools/`、`archive/`、`release/` 等目录为作者本地工作区内容，不随公开仓库分发。

---

## 许可、署名与作者

### 开源许可

本项目整体采用 **[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode.zh-hans)（署名 - 非商业性使用 - 相同方式共享 4.0 国际）** 许可：

1. **个人学习、研究、教育用途**：可自由使用、复制、修改与二次创作；
2. **禁止商业用途**：不得出售、付费分发、集成进商业产品、用于企业内部商业用途或收费提供服务；
3. **相同方式共享与署名**：二次修改或再分发时，必须保留原作者与本项目署名，以相同的 CC BY-NC-SA 4.0 许可证开源，并注明修改内容；
4. 软件按「现状」提供，不附带任何明示或默示担保。完整条款见 [`LICENSE`](LICENSE) 与 [`NOTICE.txt`](NOTICE.txt)。

### 版权与上游致谢

```text
Copyright (c) 2026 Ayanguser (https://github.com/Ayanguser/SigninHub)
Copyright (c) 2026 山归时有雾 (https://github.com/WYH-5620)
```

- **上游项目**：[Ayanguser/SigninHub](https://github.com/Ayanguser/SigninHub)，作者 **Ayanguser**，原项目以 CC BY-NC-SA 4.0 开源。感谢原作者在签到协议与早期工程上的开源贡献！
- **本项目桌面端重构与二次开发**：在保留上游开源精神的前提下，将工程重构为 Windows 原生桌面单文件程序，新增桌面壳、托盘、DPI 清单、四种卡片主题、备注功能、登录窗口守护、DPAPI 加密存储、本地定时调度与大量平台适配修复。

### 作者

- **山归时有雾**
- GitHub：[@WYH-5620](https://github.com/WYH-5620)

> 本项目是我的第一个开源项目，欢迎 Star、Issue 反馈使用体验，或 Fork 后一起交流学习～（仅供学习交流，非商业使用）
