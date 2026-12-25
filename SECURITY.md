# 安全政策与负责任披露指南

感谢你帮助 AgentHub 更安全！本项目会处理用户的平台 Cookie、Token 与本地会话凭据，因此我们非常重视凭据安全与负责任披露。

## 支持的版本

仅最新发布的正式版本提供安全更新支持：

| 版本 | 支持状态 |
| --- | --- |
| `v3.2.4-agenthub.7`（当前最新 Release） | ✅ 支持 |
| 更早版本或自行修改的构建 | ❌ 请先升级到最新 Release 再确认问题是否存在 |

## 如何报告安全漏洞（请勿公开提交）

如果漏洞涉及以下任一类型，**请不要在公开 GitHub Issue、Pull Request 或评论区披露细节**，请使用 GitHub 的私密漏洞上报通道：

- 入口：**[Report a vulnerability（私密安全通告）](https://github.com/WYH-5620/AgentHub/security/advisories/new)**（本仓库已开启 Private Vulnerability Reporting）。
- 适用范围举例：本地 HTTP 接口鉴权绕过、跨站请求伪造 / 点击劫持风险、凭据未加密落盘或泄露、恶意构造输入触发非预期执行、更新或打包链路劫持等。

报告时请尽量提供：
1. 受影响的版本（如 `v3.2.4-agenthub.7`）与运行环境（Windows 版本、浏览器 / WebView2 情况）；
2. 最小可复现步骤或 PoC（**请使用自建测试环境、虚构凭据或打码后的数据**）；
3. 可能造成的影响与你的修复建议（如有）。

我们会在确认后尽快评估并在修复后公开致谢（除非你希望匿名）。一般功能异常、平台规则变动导致的签到失败等非安全类问题，请直接提交普通 [Issues](https://github.com/WYH-5620/AgentHub/issues/new/choose)。

> **社区行为类问题**：如果是社区交流中的骚扰、不当言论或违反行为准则的行为（而非技术安全漏洞），请按 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) 中的「执行 / Enforcement」章节联系我们，由维护者按公约流程处理并保护举报人隐私。

## 严禁公开粘贴的信息

在提交任何公开内容（Issue、PR、截图、日志、配置文件）前，请务必删除或打码以下信息：

- **任何 Cookie / Session 字段**：如 `sessionid`、`sid_tt`、`BDUSS`、`raccoon_token`、`raccoon_refresh_token`、`devclouddevuibjJ_SESSION_ID`、`X-Cloudide-Session`、`chatglm_refresh_token` 等；
- **任何 Token 或密钥**：`accessToken`、`refreshToken`、`token`、`x-token`、API Key、Authorization 头等；
- **本地账号文件与目录**：不要上传原始的 `accounts.json`、`settings.json` 或打包后的 `%LOCALAPPDATA%\AgentHub\` 目录（即便 `accounts.json` 中的凭据字段经过 DPAPI 加密，其中也包含账号标识、备注、余额与登录状态等信息）；
- **未脱敏的截图 / 录屏**：二维码登录页（含有效登录二维码）、浏览器地址栏带 token 的 URL、个人头像昵称、完整手机号、微信二维码等；
- **本机敏感路径**：如包含真实用户名或公司目录的路径、内网 IP 等（常规 `C:\Users\<用户名>\...` 建议替换为 `%LOCALAPPDATA%\...` 表述）。

## 如果怀疑自己的凭据已经泄露

1. 立即到对应平台官网或客户端退出登录 / 下线所有会话 / 修改密码，使旧 Cookie 与 Token 失效；
2. 在 AgentHub 中删除受影响的账号卡片并重新登录，或在「设置 → 本地数据目录 → 清空本地数据」中清空后重新添加；
3. 检查本机 `%LOCALAPPDATA%\AgentHub` 的访问权限与近期外发记录。

## 本项目的本地安全模型（当前 `.7` 版本实际实现）

- **凭据落盘加密**：存储于本机 `%LOCALAPPDATA%\AgentHub\accounts.json` 的凭据通过 Windows **DPAPI（`CryptProtectData`）** 加密，仅当前 Windows 登录用户可解密；更换电脑或用户账户无法直接解密。数据也可通过环境变量 `AGENTHUB_DATA` 改存到自定义目录（此时请自行保证目录访问权限）。
- **前端接口零明文凭据**：后端对前端暴露的账号列表接口只返回脱敏摘要 `cred_summary`，不返回 `cred` 或 `cred_enc` 原始字段；网页里也不展示完整 Cookie/Token。
- **回环接口鉴权与跨域防护**：本地 HTTP 服务只绑定 `127.0.0.1` 的随机临时端口；所有 `/api/*` 请求必须携带进程启动时随机生成的 `X-Auth-Token`（使用 `secrets.compare_digest` 常量时间比较），并校验请求 `Host`（仅允许本机回环地址加当前端口）与 `Origin`，同时拒绝 `OPTIONS` 跨域预检且不返回任何 CORS 放行头。没有 Token 的外部网页跨域表单请求会被直接拒绝（`401`）。
- **浏览器侧内容安全策略（CSP）**：首页响应携带 `Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'`（禁止内联脚本与外部脚本）以及 `X-Content-Type-Options: nosniff`、`Cache-Control: no-store`；前端代码全部放在外部 `app.js` 中，不依赖任何外部 CDN。

## 已知依赖安全公告与实际暴露面说明（如实公开）

### Pillow 11.3.0 第三方依赖公告（2026-12-25 OSV 核查）

- **OSV 逐包核查结果**：我们使用开源漏洞库 OSV 对 `desktop/requirements-build.txt` 中锁定的 **12 个精确版本**逐一核查：**其余 11 个包在 OSV 中均无已知漏洞记录**；唯独 **`pillow==11.3.0`** 命中 **97 条 OSV 记录**（含 **61 个独立 GHSA/CVE 公告**及对应的 PYSEC、第三方发行版安全跟踪别名记录），主要涉及畸形 TIFF / BMP / PDF 等文件解析及图像处理函数。
- **GitHub Dependabot 线上实测告警分布（开启告警并同步依赖图后核查）**：本仓库的 Dependabot 告警页面对 `pillow@11.3.0`（`manifest_path` 均为 `desktop/requirements-build.txt`，`scope` 均为 `runtime`）产生了 **61 条 open 告警**（与上述 **61 个 GHSA** 一一对应；`fixed=0`、`dismissed=0`；列表中 `pillow` 25 条与 `Pillow` 36 条只是依赖图包名大小写展示差异，并非两套重复依赖）。严重度分布为 **critical 5 条、high 36 条、medium 20 条**。修复版本分布如下：
  - **60 条已有官方修复版本**：最低修复版分别为 `12.1.1`（1 条）、`12.2.0`（5 条）、`12.3.0`（12 条）、`13.0.0`（42 条）——因此升级到 **Pillow `13.0.0` 可消除这 60 条告警**；
  - **1 条在核查时点尚无官方修复版本**：`GHSA-rr9w-vmjp-9cg9`（`CVE-2026-137940`，medium，影响范围 `<= 13.0.0`），内容是 **Pillow `ImageMath` 模块整数除法与取模运算可触发硬件异常**，升级 `13.0.0` 后该条告警仍会保留，需等待 Pillow 官方后续补丁版本。
- **在 AgentHub 中的真实可达性分析（重要，针对上述两类全部核查）**：
  - **针对唯一未修复的 `ImageMath` 公告（`GHSA-rr9w-vmjp-9cg9`）**：对 `desktop/src/`（运行源码）、`desktop/scripts/`（离线图标生成）与 `desktop/tests/`（测试）全目录检索，`ImageMath` 导入与调用次数为 **0**，因此该模块在 AgentHub 任何正常或测试调用链中都**不会被调用，完全不可达**。
  - **针对其余 60 条解码器/图像处理公告**：审计全部运行期源码与打包配置确认，`PIL` 在运行代码（`desktop/src/`）中的唯一导入位于 `desktop/src/app.py`（第 144 行 `_load_pil_icon()` 内 `from PIL import Image`），且 `Image.open` **只打开打包内置的托盘图标 `icon.png` / `icon.ico`**；二维码图片由 WebView2 前端 `<img>` 直接渲染，**运行期从不使用 Pillow 打开任何用户上传、本地选择或网络下载的图片**。上述漏洞均需向 `Image.open` 传入特制恶意输入才会触发，因此在正常调用链中同样**不可达**（离线生成脚本读取的也仅为仓库内固定的 `assets_brand/` 原图）。
- **为什么不直接在 `.7` 上偷偷改锁文件或替换已发布 exe**：锁文件 `pillow==11.3.0` 与当前 Release 上的 `AgentHub.exe` 实际构建环境一致，保持它在 `.7` 分支可复现；我们**不会**在不升版本号的情况下偷换 Release 二进制。计划在**下一正式版本**中将 `pillow` 升级并锁定到经完整测试的 **`13.0.0`（或届时包含 `ImageMath` 官方补丁的更新稳定版）**，消除 60 条已修复告警并继续保持零 `ImageMath` 调用；届时重新执行源码冒烟、真 exe E2E、全分辨率/DPI 测试与杀毒软件实机查杀验证后再递增版本发布，不通过「dismiss 告警」来掩盖提示。

### 下一版本计划纳入的纵深加固（当前 `.7` 中尚未包含，均为低风险改进）

- 在 HTTP 响应 CSP 中补充 `frame-ancestors 'none'` 并显式返回 `X-Frame-Options: DENY`（当前虽有随机 Token、Host/Origin 校验与禁预检保护接口不被跨站调用，但可进一步封死外部网页把本地随机端口页面嵌入 iframe 做点击劫持的理论面）；
- 在前端 `<head>` 增加 `<link rel="icon" href="/brand_logo.png">`（消除在外部浏览器直接打开本地服务时默认请求 `/favicon.ico` 返回 404 的控制台提示；桌面窗口图标不受影响）；
- 状态优先级比较由秒级时间戳升级为毫秒级时间戳或执行序号（消除「签到完成」与「紧接着的下一次体检完成」恰好落在同一整秒时，卡片右上角胶囊沿用上一次签到文案的小概率显示边界）；
- 「添加账号」弹窗中切换平台时保留用户当前已选择的「粘贴凭据」页签，避免重新点一次页签。

如果你认为上述任一边界组合下存在我们未意识到的实际可利用链，欢迎通过私密漏洞上报通道告诉我们！