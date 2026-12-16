# DSH 插件发布说明

插件包名：`@gewehr-41/visionflow-dsh`
许可证：MIT
独立版本：`1.0.0`

## 发布前检查

```powershell
python scripts\sync_dsh_mcp.py
python -m unittest tests.test_dsh_plugin_package -q

cd dsh_plugin\visionflow
npm pack
```

检查生成的 `.tgz` 文件清单，至少应包含：

- `cordis.patch.yml`
- `package.json`
- `README.md`
- `LICENSE`
- `locale/en.json`、`locale/zh.json`
- `icon.svg`
- `skills/visionflow/SKILL.md`
- `python/mcp_server.py`

## 发布方式

1. 在 npm 登录并发布：

   ```powershell
   npm publish --access public
   ```

2. 把 `npm pack` 生成的 tarball 上传到 GitHub Release 作为离线附件。
3. GitHub Release Notes 链接到：
   - `docs/AI先玩游戏再录制步骤指南.md`
   - `docs/更新报告_v0.6.1_GitHub.md`
   - 插件 README

插件版本与 VisionFlow 主版本独立；更新 `mcp_server.py` 后必须先运行
`scripts/sync_dsh_mcp.py`，否则插件仍会携带旧适配器。

## 安装后的最小验收

1. 启动 VisionFlow 0.6.1；
2. 在 DSH 安装 `@gewehr-41/visionflow-dsh`；
3. 重启 DSH，新开会话；
4. 确认 Skill `visionflow-script-builder` 已加载；
5. 调用 `vf_ping`、`vf_project_state`、`vf_list_windows`；
6. 使用临时测试窗录制一次点击，预览并提交到临时预设，然后删除测试预设。

插件通过 DSH profile 启动参数或 `DSH_PROFILE_DIR` 找到自带适配器和 Skill；
找不到时回退到 `VISIONFLOW_HOME`，再回退到
`%USERPROFILE%\Desktop\VisionFlow_Automator`。
如果使用打包版 VisionFlow 且没有 `python` 命令，请设置
`VISIONFLOW_PYTHON` 指向可用的 Python 3.10+。

## 当前发布状态

npm 访问暂时受限期间，已创建 GitHub 预发布（避免影响 VisionFlow 主程序的 latest release 更新检查）：
<https://github.com/Gewehr-41/VisionFlow_Automator/releases/tag/dsh-v1.0.0>。
附件包含 `/dist/gewehr-41-visionflow-dsh-1.0.0.tgz` 和指南 Markdown。
已通过 npm CLI 发布 `@gewehr-41/visionflow-dsh@1.0.0`：
<https://www.npmjs.com/package/@gewehr-41/visionflow-dsh>。

已发布的 1.0.0 tarball 与 `/dist/gewehr-41-visionflow-dsh-1.0.0.tgz` 的 SHA256 一致。npm 不允许覆盖已发布版本；后续若修改包内容，必须先更新 `package.json` 版本号再执行 `npm publish --access public`。
