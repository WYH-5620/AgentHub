# AgentHub 测试说明

本目录在 GitHub 公开仓库中只包含干净的测试脚本、纯像素二维码识别辅助库与本说明文件，**不包含任何真实账号、Cookie、Token 或测试浏览器配置目录**。测试过程中产生的临时文件、隔离数据与截图报告均写入 `desktop/build/` 或本目录下已被 `.gitignore` 排除的产物目录（如 `exe_artifacts/`）。

## 文件说明

| 文件 | 类型 | 作用 |
| --- | --- | --- |
| `smoke_src.py` | 源码级集成冒烟测试 | 使用伪造测试凭据（如 `fakeacc1`、`invalid_sig_*`）和 `desktop/build/test_data` 隔离数据目录，验证存储加解密（DPAPI）、账号 CRUD、备注清洗与 20 字限制、设置读写、HTTP 本地接口鉴权（Token / Host / Origin 校验）、防旧版数据复活迁移逻辑、主题与静态资源完整性等，**不执行签到领取、不使用真实凭据**（含联网无效假凭据只读容错探测，详见下文）。 |
| `test_exe_e2e.py` | 真 exe 黑盒 E2E 测试 | 针对 PyInstaller 打包出的 `AgentHub.exe` 做完整黑盒验证：界面渲染、四方案热切换、深浅色、官方 LOGO 加载、备注气泡、真实 Edge 登录窗口拉起与取消清理、二维码像素级黑盒识别（WorkBuddy 不裂图）等。使用独立隔离数据目录与互斥锁，并校验测试未污染真实 `%LOCALAPPDATA%\AgentHub`。 |
| `verify_clean_exit.py` | 关闭行为独立验证脚本 | 对 `release/AgentHub.exe` 验证两种关闭行为：`close_to_tray=True` 时关闭主窗口最小化到托盘且进程存活；`close_to_tray=False` 时关闭主窗口后进程真实退出、本地 HTTP 服务同步关闭。 |
| `qr_image_detector.py` | 测试辅助库（勿删） | 纯像素级二维码识别器，仅依赖 Pillow `PIL.Image`（不依赖 OpenCV / zbar），被 `test_exe_e2e.py` 直接 `import` 用于识别真实弹出窗口截图中的二维码，验证二维码确实渲染显示。 |

## 运行前提

1. Windows 10 / 11（x64），已安装 Microsoft Edge 与 WebView2 Runtime。
2. 安装打包依赖（推荐 Python 3.11）：

   ```powershell
   py -3.11 -m pip install -r desktop/requirements-build.txt
   ```

## 1. 运行源码冒烟测试（推荐先跑这个，无需打包、无需真实账号）

在仓库根目录执行：

```powershell
python desktop/tests/smoke_src.py
```

说明与边界：
- 数据、缓存、临时目录全部隔离写入 `desktop/build/test_data` 与 `desktop/build/tmp`，本地服务只监听 `127.0.0.1`；脚本内部断言真实注册表与真实用户目录前后零变化。
- **需要联网（但不是完全离线）**：除本地逻辑测试外，脚本第 3 组 `live_probe_shape_*` 会向 11 个平台（不含豆包）的**只读体检接口**发送语法合法但服务端无效的假凭据，验证适配器在网络/鉴权拒绝时不崩溃、返回格式合法且**绝不误报 `success` / `already`**。它**不会发送签到领取写请求，也不会使用任何真实账号**。
- 若运行环境断网或个别平台接口超时，对应的 `live_probe_shape_*` 项会失败，其余本地检查不受影响。
- 控制台输出每项 `[PASS]` / `[FAIL]` 检查与汇总，并把完整结果写入 `desktop/tests/smoke_src_results.json`（已被 `.gitignore` 忽略）。

## 2. 运行真 exe 黑盒 E2E（需先打包出 AgentHub.exe）

先在仓库根目录执行一键打包：

```powershell
powershell -ExecutionPolicy Bypass -File desktop\build_exe.ps1
```

再运行 E2E（默认测试 `desktop/dist/AgentHub.exe`）：

```powershell
python desktop/tests/test_exe_e2e.py
# 或指定任意已构建 exe 原位测试（不复制到 release/）：
python desktop/tests/test_exe_e2e.py --exe release/AgentHub.exe --skip-copy
```

注意事项：
- 测试过程中会在你的桌面上**真实弹出 `AgentHub.exe` 窗口和 Edge 登录窗口**（例如验证 WorkBuddy 二维码真实显示、取消登录后进程清理等），请不要在运行期间手动关闭这些测试窗口。
- 所有测试凭据均为模拟值或空凭据，**不会自动完成任何真实平台的签到领取**；涉及真实登录页时仅做页面可达与窗口生命周期验证。
- 运行耗时较长（数分钟）。结果与截图输出到 `desktop/tests/exe_artifacts/`（`exe_e2e_results.json`、`live.log`、`screenshots/` 等，均不纳入 Git）。
- `test_exe_e2e.py` 已加 `main()` 保护，正常 `import` 只加载常量与函数定义，不会删除目录或拉起测试；请仍通过上面的命令行方式运行完整测试。

## 3. 运行关闭行为独立验证

直接对 `release/AgentHub.exe` 验证（使用独立隔离数据目录、互斥锁与端口文件，不碰真实数据）：

```powershell
python desktop/tests/verify_clean_exit.py
```

验证通过退出码为 `0`，结果写入 `desktop/tests/exe_artifacts/exit_verify_results.json`。
