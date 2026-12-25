# AgentHub 测试说明

本目录只保留干净、可公开的测试脚本与纯像素二维码识别辅助库，**不包含任何真实账号、Cookie、Token 或测试浏览器配置目录**。所有测试的临时文件与缓存均写入 `desktop/build/` 下的隔离目录（已被 `.gitignore` 排除）。

## 文件说明

| 文件 | 类型 | 作用 |
| --- | --- | --- |
| `smoke_src.py` | 源码级集成冒烟测试 | 使用伪造测试凭据（如 `fakeacc1`、`invalid_sig_*`）和 `desktop/build/test_data` 隔离数据目录，验证存储加解密（DPAPI）、账号 CRUD、备注清洗与 20 字限制、设置读写、HTTP 本地接口鉴权（Token / Host / Origin 校验）、防旧版数据复活迁移逻辑、主题与静态资源完整性等，**不发送真实签到请求**。 |
| `test_exe_e2e.py` | 真 exe 黑盒 E2E 测试 | 针对 PyInstaller 打包出的 `AgentHub.exe` 做完整黑盒验证：界面渲染、四方案热切换、深浅色、官方 LOGO 加载、备注气泡、真实 Edge 登录窗口拉起与取消清理、二维码像素级黑盒识别（WorkBuddy 不裂图）等。默认使用隔离的 `LOCALAPPDATA` 沙箱目录，并校验测试未污染真实 `%LOCALAPPDATA%\AgentHub`。 |
| `verify_clean_exit.py` | 退出清理验证脚本 | 验证主窗口关闭 / 托盘退出后后端、WebView2、托盘图标与相关子进程无残留。 |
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

测试过程全部离线使用伪造凭据，隔离写入 `desktop/build/test_data`；输出每项 `[PASS]` / `[FAIL]` 检查与汇总报告。

## 2. 运行真 exe 黑盒 E2E（需先打包出 AgentHub.exe）

先在仓库根目录执行一键打包：

```powershell
powershell -ExecutionPolicy Bypass -File desktop\build_exe.ps1
```

再运行 E2E：

```powershell
python desktop/tests/test_exe_e2e.py
```

注意事项：
- 测试过程中会在你的桌面上**真实弹出 `AgentHub.exe` 窗口和 Edge 登录窗口**（例如验证 WorkBuddy 二维码真实显示、取消登录后进程清理等），请不要在运行期间手动关闭这些测试窗口。
- 所有测试凭据均为模拟值或空凭据，**不会自动完成任何真实平台的签到领取，也不会把账号密码外发给第三方**；涉及真实登录页时仅做页面可达与窗口生命周期验证。
- 运行耗时较长（数分钟），结果 JSON 与截图会输出到 `desktop/tests/` 下的测试产物目录（不纳入 Git）。
