# 参与贡献指南（CONTRIBUTING）

欢迎你对 AgentHub 提出建议、报告问题或提交 Pull Request！请先花两分钟阅读本指南，这能帮我们避免返工，也能保护你的账号凭据安全。参与本社区讨论与协作请同时遵守 [社区行为准则（CODE_OF_CONDUCT.md）](CODE_OF_CONDUCT.md)。

## 一、许可证与合规底线（必读）

- 本项目采用 **CC BY-NC-SA 4.0（署名 - 非商业性使用 - 相同方式共享 4.0 国际）** 许可，基于上游 [Ayanguser/SigninHub](https://github.com/Ayanguser/SigninHub) 二次开发。
- **严禁商业用途**：不得将本项目或衍生版本用于出售、付费分发、商业产品集成、企业内部商业用途或收费服务。提交 PR 即表示你同意你的贡献同样以 CC BY-NC-SA 4.0 授权。
- 请保留上游与本项目的版权声明，并遵守 [`NOTICE.txt`](NOTICE.txt) 中关于第三方平台 LOGO 商标归属、不得暗示官方背书等约定。
- `LICENSE` 文件是 CC BY-NC-SA 4.0 官方英文完整法律条款原文（首行本身不带 `Creative Commons` 前缀，因此 GitHub 许可证识别器显示 `NOASSERTION` 属于已知正常行为），**请勿为改变 GitHub 识别结果而改写法律条款原文**。
- 提交代码不得包含绕过付费墙、盗取他人账号、批量撞库或侵犯平台合法权益的逻辑。

## 二、保护凭据与隐私（PR 与 Issue 共通红线）

- **绝不提交真实凭据**：任何 Cookie、Token、密码、Session Key、`accounts.json`、`settings.json`、`history.db`、浏览器 profile 目录、`.env` 文件都不能进入 Git。
- 测试代码中的示例凭据必须是明显的虚构字符串（如 `tok_..._test`、`invalid_sig` 或格式合法的假 JWT），不得在注释里粘贴真实抓包 Cookie。
- 截图若放入文档，必须来自模拟数据（可参考 `docs/images/` 的生成方式），不包含真实账号昵称、UID、二维码或微信二维码。微信二维码仅作为软件内悬停静态资源使用，请勿在 README 中额外传播。
- 不要向仓库提交 `release/`、`archive/`、`desktop/build/`、`desktop/dist/` 或任何编译出的 `.exe`（正式 exe 仅通过 GitHub Releases 发布）。
- **注意 `.gitignore` 的分目录规则**：`docs/*` 与 `desktop/tests/*` 默认被忽略，仅放行 `.gitignore` 中用 `!` 明确列出的文件。如果你新增了需要公开的测试脚本或公开文档，请同步在 `.gitignore` 中增加对应的 `!/docs/...` 或 `!/desktop/tests/...` 放行行，并用 `git status` / `git check-ignore -v <文件>` 确认它已被正常跟踪且没有连带放行其它本地测试证据。

## 三、本地开发环境搭建

要求：Windows 10 / 11 x64、Git、Python 3.11 x64（推荐 `py -3.11` 启动器）、Microsoft Edge 浏览器与 WebView2 Runtime。

```powershell
git clone https://github.com/WYH-5620/AgentHub.git
cd AgentHub

py -3.11 -m venv desktop\build\venv
.\desktop\build\venv\Scripts\python.exe -m pip install -r desktop\requirements-build.txt
```

建议开发时把数据目录隔离到项目内，避免读写你自己正式使用的 `%LOCALAPPDATA%\AgentHub` 账号数据：

```powershell
$env:AGENTHUB_DATA = "$PWD\desktop\build\dev_data"
$env:PYTHONDONTWRITEBYTECODE = "1"
.\desktop\build\venv\Scripts\python.exe desktop\src\app.py
```

## 四、测试与打包验证

修改代码后请按改动范围执行对应测试（详见 [`desktop/tests/README.md`](desktop/tests/README.md)）：

1. **源码集成冒烟测试（每次 PR 必跑）**：

   ```powershell
   python desktop/tests/smoke_src.py
   ```

   - 当前基线为 **100/100 通过**；数据、临时目录与缓存均隔离在 `desktop/build/` 下，结果写入 `desktop/tests/smoke_src_results.json`（不入库）。
   - 需要联网：其中 `live_probe_shape_*` 会向 11 个平台的**只读体检接口**发送无效假凭据做容错探测（**绝不发签到领取写请求**）；若你处于离线环境，请在 PR 中说明哪些联网项未跑。

2. **修改了 `desktop/src/`、`desktop/assets/` 或打包脚本时**：必须重新打包并跑真 exe 验证：

   ```powershell
   powershell -ExecutionPolicy Bypass -File desktop\build_exe.ps1
   python desktop/tests/test_exe_e2e.py
   python desktop/tests/verify_clean_exit.py
   ```

   - E2E 会真实弹出 `AgentHub.exe` 与 Edge 窗口，运行期间请勿手动关闭测试窗口；`qr_image_detector.py` 是 E2E 的像素级二维码识别依赖，请勿删除。
   - 若改动了打包结构或依赖版本，还应使用未加白名单的隔离目录实测主流安全软件是否产生新的启发式误报（本项目曾治理过 PyInstaller 单文件误报，详见 `docs/修复与排障记录.md`）。

3. **资源与图标再生成（离线自包含）**：
   - 应用图标 / 品牌图 / 微信二维码静态资源：只运行 `desktop/scripts/make_agenthub_assets.py`（源文件在 `assets_brand/`）；
   - 12 平台官方 LOGO：只运行 `desktop/scripts/make_platform_logos.py`（直接读取 `assets_brand/platform_logos/` 归档原图即可离线运行；本地若存在可选缓存 `logo_candidates/` 也可自动使用，没有缓存不影响生成）。

## 五、代码与界面约定

- **技术栈**：后端 Python 标准库 + `requests` / `pywebview` / `playwright` / `pystray` / `Pillow`；前端为纯原生 HTML / CSS / JS（无打包器、无外部 CDN）。
- **严格 CSP**：服务端响应头 `script-src 'self'` 禁止内联脚本。前端 JS 逻辑统一写在 `desktop/src/static/app.js`，不要在 `index.html` 里添加 `<script>...</script>` 内联块或 `onclick=` 内联事件（点击事件请用 `addEventListener` 绑定）。
- **编码与换行**：源码与文档使用 UTF-8；`desktop/build_exe.ps1` 保留 UTF-8 BOM 以兼容 Windows 10 自带 Windows PowerShell 5.1 对中文注释的解析，请勿去掉；Git 仓库内文本 blob 统一为 LF。
- **UI 文案边界**：界面只呈现用户能理解的产品功能文案，不要把开发过程中的任务验收要求、内部代号或调试字样写到界面上（例如「必保接入」这类历史内部要求不得出现在界面里）。
- **平台适配修改**：新增或调整平台协议时，同步检查 `desktop/src/platforms/__init__.py`（`PLATFORMS` 注册表与 `variants`）、`platforms/<key>.py`（`run` / `probe` 实现）、`static/app.js` 中的键映射与备注占位提示，以及 `logos/manifest.json` 对应官方 LOGO；默认名称使用统一的平台显示名规则（`storage.default_name`），备注上限 20 码点由前后端共同保证。

## 六、关于依赖锁文件与发布版本

- `desktop/requirements-build.txt` 锁定了构建 `AgentHub.exe` 的全部依赖版本，**已发布版本的锁文件应与该 Release 的实际构建环境保持一致**。
- 升级任何依赖（如安全漏洞修复驱动的 Pillow 升级）应当：在新分支修改版本号并更新锁文件 → 完整重打包 → 跑通冒烟测试与真 exe E2E / 退出测试 → 做杀毒软件实测 → **递增版本号发布新 Release**。
- 发布新版本时需要同步修改的位置：`desktop/src/config.py` 中的 `APP_VERSION`、`desktop/assets/manifest.xml` 中的程序集版本（`major.minor.patch.0` 数字格式）、`README.md` 顶部的版本徽章与 SHA256 / 体积说明、以及交接文档中的版本记录。不要静默替换旧标签下的二进制附件。

## 七、Pull Request 提交流程

1. Fork 本仓库并创建语义清晰的分支（如 `fix/doubao-probe-status`、`feat/xxx`）；
2. 保持每个 PR 聚焦单一目标，避免混入无关格式化或本地配置改动；
3. 本地跑完上述适用测试，在 PR 描述中勾选自检项并写明测试结果；
4. 若修改了用户可见行为、API 契约、目录结构或安装/卸载步骤，请同步更新 `docs/` 下的公开文档与 `README.md` 对应章节；
5. 提交 Issue 请优先使用仓库提供的 **Bug 报告 / 功能建议** 结构化表单；安全漏洞请走 [`SECURITY.md`](SECURITY.md) 的私密报告入口。社区交流请始终遵守 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) 行为准则。