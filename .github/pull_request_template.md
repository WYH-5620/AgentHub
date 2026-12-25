## 变更说明

<!-- 简要说明这个 PR 做了什么、解决了什么问题；关联 Issue 可写 Closes #123 -->

## 变更类型

- [ ] Bug 修复（不引入破坏性变更）
- [ ] 新功能 / 平台适配
- [ ] 文档 / 注释 / 模板改进
- [ ] 构建脚本或依赖版本调整

## 验证情况

<!-- 请如实勾选已实际执行的项目，未执行的请在下方说明原因（例如离线环境） -->

- [ ] 已在本地运行 `python desktop/tests/smoke_src.py` 并全部通过（当前基线 100/100）
- [ ] 若改动了 `desktop/src/`、`desktop/assets/` 或打包脚本：已重新打包 `AgentHub.exe`，并运行 `test_exe_e2e.py` / `verify_clean_exit.py`（或说明已做等效验证）
- [ ] 已确认前端脚本不依赖内联 `<script>` 或外部 CDN（兼容 `script-src 'self'`）

验证结果与补充说明：

```text
（在此粘贴关键测试汇总行，如 SUMMARY: 100/100 passed，请勿粘贴任何真实凭据）
```

## 提交前自检

- [ ] 本次提交**不包含**任何真实 Cookie、Token、密码、`accounts.json`、`history.db`、浏览器 profile 或未经脱敏的截图
- [ ] 未提交 `release/`、`archive/`、`desktop/build/`、`desktop/dist/` 下的二进制或构建缓存
- [ ] 若新增了需要公开的 `docs/` 或 `desktop/tests/` 文件，已在 `.gitignore` 中显式添加对应的 `!` 放行规则并用 `git check-ignore` 确认
- [ ] 界面文案中未加入内部任务验收要求或调试标记，未向接口返回原始 `cred` / `cred_enc`
- [ ] 未在未跑完整回归的情况下修改 `desktop/requirements-build.txt` 锁定版本，未去除 `desktop/build_exe.ps1` 的 UTF-8 BOM
- [ ] 我已阅读并同意本 PR 按 **CC BY-NC-SA 4.0（非商业使用、相同方式共享）** 许可发布，并遵守 `NOTICE.txt` 约定