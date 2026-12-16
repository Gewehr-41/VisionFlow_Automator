# VisionFlow × DeepSeek Harness 集成实现与验证记录

日期：2026-12-16
项目：VisionFlow Automator 0.6.1
DSH：0.3.0-rc.3（desktop profile）

> 本文包含早期 0.6.0 / DSH 0.3.0-rc.2 阶段的验证记录；公开发布前的插件包检查见第 13 节。

## 1. 已实现内容

### 1.1 架构

- `agent_service.py`：VisionFlow 主界面内的白名单业务服务（Qt 主线程执行），负责工程状态、窗口枚举、录制会话、动作图片、临时模板、离线匹配、草稿预览/提交、运行状态与脚本控制。
- `agent_ipc.py`：主界面启动时绑定 `127.0.0.1` 随机端口，生成本次进程的随机 token，把本地端点写入当前用户临时目录的 `VisionFlowAutomator/agent_ipc.json`。MCP 适配器用 token 认证；按当前用户临时目录和 loopback 限制访问范围。
- `mcp_server.py`：独立的 stdio MCP 适配器，只做协议转换和白名单调用，不直接控制输入、不修改工程文件。
- `dsh_plugin/visionflow/`：DSH 本机可安装 bundle。
  - `@deepseek-ai/dsh-mcp-client` 行：`serverName: visionflow`，`transport: stdio`。
  - `@deepseek-ai/dsh-skill-filesystem` 行：`providerName: visionflow`，仅扫描 bundle 内 Skill 根。
  - `skills/visionflow/SKILL.md`：`visionflow-script-builder` Skill。
  - 本地化标题/描述、SVG 图标、README、安装/卸载说明。

没有启动第二个 VisionFlow GUI，没有绕开主界面写 `saved_*.json`，没有开放任意命令、任意文件或任意窗口操作。

### 1.2 MCP 工具（16 个）

| 工具 | 用途 |
|---|---|
| `vf_ping` | 检查运行中 VisionFlow 的版本/能力 |
| `vf_project_state` | 读取预设、revision、运行/录制状态、分页步骤 |
| `vf_list_windows` | 枚举可见窗口及 `window_id`/矩形 |
| `vf_start_recording` | 对显式窗口开始录制，返回会话与坐标约定 |
| `vf_stop_recording` | 停止并等待末帧，重复调用保持幂等 |
| `vf_get_recording` | 分页读取动作、窗口局部坐标、前后图引用 |
| `vf_action_image` | 返回动作前/后目标窗口图片 |
| `vf_extract_template` | 按原图像素矩形裁剪临时模板并返回点击偏移 |
| `vf_test_recognition` | 在录制帧上离线匹配，不点击 |
| `vf_preview_steps` | 生成带 revision/待审项/风险的草稿 |
| `vf_commit_steps` | 用户确认后一次提交；校验 revision 与 request_id 幂等 |
| `vf_run_script` | 在显式预设/目标窗口上启动回放 |
| `vf_status` | 查看运行、当前步骤、结束原因、录制状态 |
| `vf_stop_script` | 独立于模型请求地停止脚本 |
| `vf_prepare_action` | 录制漏记时保存动作前画面和意图 |
| `vf_finish_action` | 用 action_id 关联合规录制事件或补记，避免双记 |

### 1.3 安全与数据约束

- 仅监听回环地址；端点文件位于当前用户临时目录，每次启动随机 token。
- IPC 请求中的 method 必须命中白名单；其余返回错误。
- 录制默认不保存可打印按键原文（`capture_printable_keys=false`）；密码框场景由 Skill 明令禁止。
- 草稿阶段模板仅在内存中，不写入图标库；只有 `vf_commit_steps` 才写文件。
- 提交前检查运行状态、编辑器中未应用修改、草稿 revision、目标工程 revision、待审项、模板计划。
- 提交采用单次批量写入；写入模板失败/保存失败时回滚内存工程，并只删除本次新写入的模板文件。
- 对 `custom` 和已命名预设都通过既有主界面 API 保存。

## 2. DSH 扩展入口实测

- 运行时版本由 `cordis_inspect` 的 Host `Runtime.getVersion` 确认：`0.3.0-rc.2`。
- 当前 profile：`C:\Users\baconing\.dsh\profiles\desktop`。
- 安装方式：使用 DSH `plugin_manager` 的 `install_bundle`，目标为本目录的 `dsh_plugin/visionflow`，bundle 名 `@local/visionflow-dsh`，版本 `1.0.0`。
- 安装返回 `application: applied`；MCP 行 `include:visionflow-mcp` 和 Skill provider 行 `include:visionflow-skills` 均为 `active`。
- 真实 DSH 会话中成功调用 `mcp__visionflow__vf_ping`、`mcp__visionflow__vf_project_state` 等工具。
- Skill 目录中出现 `visionflow-script-builder`，并可加载。
- 未重启整个 DSH 桌面进程（避免中断当前会话）；通过插件重载和重启 MCP 适配器进程后再次调用 `vf_ping` 成功，确认工具发现、stdio 适配器和 Skill 提供器有效。安装后要求新开 DSH 会话以刷新工具目录的说明已写入 bundle README。

## 3. 真实录制与脚本验收

验收期间使用隔离目录：

- `%TEMP%\vf_dsh_accept2_data`（`VF_DATA_DIR`）
- `%TEMP%\vf_dsh_accept2_icons`（`VF_ICON_DIR`）

真实运行的是 VisionFlow 主界面（非离屏测试替身），目标窗口为 `tests/dsh_test_target.py` 的 `VisionFlow DSH Test Window`。

### 3.1 录制

录制会话 `4515e49e824746b08bfe4803f6d0e5c7` 实际捕获 6 个事件：

- 点击「打开面板」`(128,156)`
- 点击计数器 `(118,286)`
- 空白点击 `(58,361)`
- 空白拖动 `(258,371)→(458,371)`
- Enter 按键
- 点击「关闭面板」`(358,286)`

每个点击均有前/后图片；坐标已换算为目标窗口局部坐标；空白点击前后对照确认无变化。

> 环境备注：从 DSH 后台任务/受限上下文启动进程时，Windows 低层输入钩子没有收到注入事件；改为在普通前台上下文启动同一份 VisionFlow 代码后，录制器正常捕获全部 6 个事件。这属于本机测试上下文的权限/前台差异，不是改动后的录制器逻辑。正常用户从桌面启动 VisionFlow 时应使用前台启动方式。

### 3.2 模板与离线识别

- 打开按钮模板：`tpl_44a65b7a2ac3`，裁剪 `[70,132,116,48]`，点击偏移 `[0,0]`；成功帧得分 1.0，命中。
- 计数器模板：`tpl_0c756c533444`，裁剪 `[70,263,96,46]`（从打开面板后的 `after` 帧提取）；面板关闭帧得分 `0.3609`，未命中；面板打开帧得分 `1.0`，命中，中心 `[118,286]`。
- 关闭按钮模板：`tpl_ca2ed3164f87`，裁剪 `[310,263,96,46]`；面板关闭帧得分 `0.4256`，未命中；面板打开帧得分 `1.0`，命中，中心 `[358,286]`。

发现并记录了一个既有录制器细节：`before` 帧来自 `pre_click_seconds` 前的缓存，而不是点击瞬间。因此快速变化的界面可能看到较早状态；选用较小的 `pre_click_seconds` 或检查 `after` 帧。Skill 已写明此约束。

### 3.3 预览与提交

- `vf_preview_steps`：会话 `4515e49e...`，目标新预设 `DSH验收`，`insert_mode=new`。
- 选择的动作：打开面板、点击计数器、关闭面板；显式忽略空白点击、空白拖动、Enter 键。
- 返回草稿 `draft_d8aadc6021b248c9a9f197fe4d81373f`，revision `rev_35789c043acb490b`。
- 3 个步骤：打开面板/点击计数器一次/关闭面板；模板计划 `29/30/31`；`pending=[]`，`committable=true`。
- 用户测试授权下提交 `request_id=dsh-accept-20261216-1` 成功；再次用同一 request_id 提交返回完全相同结果（幂等）。
- `vf_project_state` 显示 `DSH验收` 3 步、revision `668a1b870cca7ea1`；隔离图标目录存在 `29.png/30.png/31.png`。

### 3.4 回放与停止

- 新开的目标窗口 `window_id=1771110` 初始 `{panel:false,count:0}`。
- `vf_run_script`（run `run_0708579faa86`）回放 `DSH验收`；`vf_status` 中三个步骤最终均为 `success`，`running=false`。
- 目标窗口最终 `{panel:false,count:1}`：计数器恰好增加 1；被忽略的空白点击、拖动、Enter 没有生成步骤。
- 另一次 `loop=true` 回放（run `run_0e5fa3a7e757`）在运行中通过 `vf_stop_script` 停止；返回 `stopped=true`，之后 `running=false`。停止测试时目标已增加到 count=3，与主验收的“重置后恰好 +1”分开记录。
- 重启隔离的 VisionFlow 进程后，`DSH验收` 预设与 3 个步骤仍在，`/icons` 中模板文件仍在；这验证了预设/模板持久化。

## 4. 自动化测试

- `python -m unittest tests.test_dsh_agent_bridge`：6 个测试通过（模板裁剪/离线识别、草稿提交/幂等、revision 过期、取消零写入、保存失败回滚、命名预设插入）。
- `python -m unittest tests.test_dsh_blueprint`：6 个测试通过（条件/循环连接转换、缺失分支与非法循环校验、未知目标拒绝、旧 revision 拒绝、坐标风险、已有预设编辑）。
- `python -m unittest tests.test_dsh_run_control`：1 个测试通过（步骤执行前断点暂停、继续后完成）。
- `python -m unittest tests.test_dsh_presets`：3 个测试通过（创建/复制/重命名/切换/删除、非法名称、模板列表）。
- `python -m unittest tests.test_dsh_game_input`：4 个测试通过（窗口局部坐标换算、越界拒绝、缺失窗口、拒绝任意文本输入）。
- `python -m unittest tests.test_agent_tools tests.test_recorder_features -v`（隔离 `VF_DATA_DIR`）：27 个测试通过。
- `python -m unittest discover -s tests -p 'test_*.py'`：1123 个测试全部通过（395 秒）。
- 新增测试中通过给 `save_presets/save_tasks` 打桩和隔离图标目录，确认测试期间真实 `saved_presets.json`、`saved_tasks.json` 哈希不变。

## 5. 数据说明（需留意）

开发/测试初期曾有一次测试误写真实 `saved_presets.json`。已做如下处理：

- 将 `saved_tasks.json` 恢复为测试前保留的原有“识别并点击主界面委托入口”单步骤数据。
- 将 `saved_presets.json` 恢复为仓库基线版本（`追加每日任务`、`追加最高关卡`、`追加委托`、`日常` 四个预设及元数据）；该基线内容与测试前的 HEAD 备份一致。
- 之后所有真实 GUI 验收均改用 `VF_DATA_DIR`/`VF_ICON_DIR` 隔离目录，不再写真实数据。
- 被覆盖时的临时副本保存在 `%TEMP%\vf_clobbered_user_data_20261216`，供人工核对。

如果原本还保存了该备份之外的额外自定义预设，需要从其他个人备份恢复；本文不声称找回了该部分。`saved_settings.json`、`saved_blueprint_*.json` 和用户图标未被本次验收写入。

## 6. 已知限制与未验证项

1. 本次没有使用 DSH 的独立桌面操作工具发送录制动作；真实动作由 `pyautogui` 模拟输入完成。MCP 工具调用、录制、提交、回放本身均在真实 DSH 会话与真实 GUI 中执行。
   隔离验收的提交是按用户初始“开发、测试和实际验证”的授权执行的；正式项目中的 `vf_commit_steps` 仍由 Skill 要求先取得用户对草稿的明确确认。
2. 没有重启整个 DSH 桌面应用；只验证了插件热重载、MCP 进程重启和安装后的工具/Skill 发现。若需要彻底确认新会话行为，用户可重启 DSH 再发一次测试消息。
3. 没有验证目标窗口缩放/DPI 变化、窗口移动后回放以及多显示器场景；当前验收只覆盖固定位置的本地测试窗。
4. 坐标点击、键组合、未识别按键会被显式标记为风险/待审，不会自动猜测。录制中的按键事件不会包含可打印字符原文（除非显式开启）。
5. 浏览器中的插件管理卡片、图标与本地化描述尚未做人工视觉验收；已检查安装的 bundle 资源及 Skill/MCP 激活状态。
6. 结构上由 DSH 侧提供 `vf_prepare_action`/`vf_finish_action` 兜底；本次在受限后台启动方式下验证过兜底，正常前台启动下验证过低层录制器，未在同一会话同时验证两者。
7. 本机还有若干由 DSH 后台任务启动的旧测试 VisionFlow 进程，其权限高于当前会话，无法由本会话结束；请手工关闭或重启后再使用正式实例。

## 7. 复现步骤

1. 正常前台启动 VisionFlow。
2. 在 DSH 安装 `dsh_plugin/visionflow`，确认 `include:visionflow-mcp` 和 `include:visionflow-skills` 为 active。
3. 新开 DSH 会话，调用 `vf_ping`、`vf_project_state`、`vf_list_windows`。
4. 调用 `vf_start_recording`，在目标窗口执行用户动作，再调用 `vf_stop_recording`/`vf_get_recording`。
5. 用 `vf_action_image` 检查前后帧；用 `vf_extract_template`、`vf_test_recognition` 制备并验证模板。
6. 用 `vf_preview_steps` 生成草稿；经用户确认后用 `vf_commit_steps` 提交。
7. 用 `vf_run_script` 回放、用 `vf_status` 观察、用 `vf_stop_script` 停止。

## 8. 真实游戏操作：少女前线2首领挑战自律

2026-12-16 按用户要求，在真实游戏窗口「少女前线2：追放」中由 DSH/插件操作并制作预设：

- 游戏窗口：`少女前线2：追放`，1920×1080，录制会话 `76ef9807b0ff476fb99a6008e1981c43`。
- 人工操作路径：主界面 → 战役推进 → 模拟作战 → 首领挑战 → 自律 → 自律准备（确认消耗 1 次，用户明确授权）→ 获得道具结算 → 点击空白关闭奖励 → 返回主菜单。
- 确认自律后实际消耗 1 次自律作战次数并看到「获得道具 1000」结算画面；为避免重复消耗，没有再次回放新预设。
- 录制中确认按钮动作因焦点/画面切换未被低层钩子完整记录，遂用 `vf_prepare_action`/`vf_finish_action` 保存了「自律准备」窗口的确认按钮画面和坐标（未再次点击）；奖励结算的空白关闭点击按已人工验证的窗口坐标 `(1000,900)` 作为坐标步骤记录。
- 新建预设：`少女前线2首领挑战自律`，6 个步骤：
  1. 打开战役推进
  2. 打开模拟作战
  3. 进入首领挑战
  4. 点击自律
  5. 确认自律（消耗 1 次）
  6. 关闭自律奖励结算（点击空白，坐标步骤）
- 模板：`29.png` 至 `33.png`；`战役推进` 模板阈值设为 0.95（其负样本在战役页误匹配 0.9291）。其余模板正样本均为 1.0，测试负样本为 0.32~0.65。
- 提交时 `custom` 预设已是 0 步；本次只新增 `少女前线2首领挑战自律`，没有覆盖/恢复旧的自定义步骤。后续如需恢复旧的自定义步骤，应先确认后再操作。

## 9. 蓝图条件、循环与异常分支工具

新增工具：

- `vf_get_blueprint`：读取目标预设的完整任务节点、以节点 id 表示的连接、布局和分组元数据。
- `vf_preview_blueprint`：整图预览条件/循环/switch/event/detour/timeout 分支；返回 `errors`、`warnings`、`risks`、`revision` 和 `committable`。连接端口支持 `output`、`true`/`false`、`body`/`exit`、`switch` 的 case/default、`triggered`/`timeout`、`event_timeout` 等。
- `vf_commit_blueprint`：用户确认后一次提交蓝图、布局和分组；检查脚本运行中、编辑器未应用、蓝图窗口打开、工程 revision 和蓝图 revision 变化；失败回滚内存状态。

校验规则包括：

- 节点 id 必须存在且唯一，类型必须是 VisionFlow 已知类型；
- `condition` 必须有条件模板，`condition_operator` 只能是 `any`/`all`/`not`；
- `loop` 的 `loop_count` 必须是整数且大于 0；缺少 body/exit 或条件/事件缺少分支时返回警告；
- 连接目标必须存在、输出端口必须存在、同一输出不能重复连接；
- 检查节点类型字段与跳转目标是否越界；固定坐标点击作为风险返回；
- 从入口不可达的节点作为警告返回。

当前边界：

- 实现了蓝图节点/连线/布局的读取、预览和原子提交。
- 运行断点、暂停/继续和 `vf_get_scene`（目标窗口截图 + 当前/失败步骤 + 日志尾部）已实现；自动生成修复草稿仍未接通，需要 DSH 读取现场后主动分析并重新预览。
- 服务层与适配器测试已覆盖预览/提交；真实 DSH 会话中重启 VisionFlow 并重新加载 MCP 后，`vf_get_blueprint` 成功读取 `少女前线2首领挑战自律`（6 节点、0 条显式连接，线性步骤使用隐式顺序），`vf_preview_blueprint` 成功预览条件/循环示例蓝图（`committable=true`、无错误/警告）。该示例只预览，没有提交测试预设；提交路径由单元测试覆盖。

## 10. 运行断点、暂停与现场捕获

- `vf_run_script` 新增可选 `breakpoint_step_ids`。在 VisionFlow 执行到这些步骤前，脚本通过现有 `pause_event` 暂停；`vf_resume_script` 继续，`vf_stop_script` 仍可独立停止。
- `vf_pause_script` / `vf_resume_script` 控制当前运行；`vf_status` 返回 `paused` 和剩余断点。
- `vf_get_scene` 返回当前/失败步骤、`execution_states`、失败提示、最近 80 行日志和目标窗口截图（仅目标窗口，不抓整个桌面），用于 DSH 重新分析。
- 核心执行队列的断点测试 `tests.test_dsh_run_control` 已通过：在第二步前暂停，继续后完成；其他桥接/蓝图测试通过。
- 断点只支持“步骤执行前暂停”，不是单步内部调试；自动生成修复草稿仍未实现，仍需 DSH 主动读取现场、分析、重新预览和提交。
- `vf_wait_run` 可最多等待 115 秒；DSH 启动的脚本完成/失败时不再弹出阻塞式 QMessageBox，失败会立即返回 `needs_repair`、`failed_steps` 并保存本次现场。后续 `vf_repair_context` 优先使用保存的快照，避免失败后游戏画面变化导致现场丢失。

## 11. 预设生命周期、受限键鼠与修复上下文

新增或扩展：

- 预设生命周期：`vf_select_preset`、`vf_create_preset`、`vf_rename_preset`、`vf_duplicate_preset`、`vf_delete_preset`、`vf_list_templates`。删除/重命名是破坏性操作，Skill 要求先获得用户确认；`custom` 不能删除。
- 受限游戏输入：`vf_click`、`vf_drag`、`vf_key`、`vf_move_mouse`。必须显式传 `window_id`，坐标是窗口局部坐标；工具会确认目标可见、尝试置于前台并拒绝越界坐标；不提供任意文本输入。录制中调用时自动用 `prepare_action`/`finish_action` 关联动作，避免漏记或双记。
- 修复上下文：`vf_repair_context` 一次返回 `vf_get_scene` 的截图/失败步骤/日志和 `vf_get_blueprint` 的 tasks/connections/layout；只读，不自动重试或修改，需 DSH 分析后重新预览、确认并提交。
- 单元测试：`tests.test_dsh_game_input` 4 个通过（坐标换算、越界拒绝、缺失窗口、拒绝任意文本输入）；`tests.test_dsh_presets` 3 个通过（创建/复制/重命名/切换/删除、非法名称、模板列表）。
- 真实 DSH 调用：在本地测试窗上使用 `vf_click` 点击打开面板、计数器，再用 `vf_key` 发送 Enter；计数器从 0 变为 1。随后开始录制并用 `vf_click` 再点一次：`record_result` 显示 `matched: recorder`，读取会话得到 1 个带 intent/result 的点击，没有重复记录。
- 真实 DSH 调用还验证了 `vf_list_templates`（120 个模板）、`vf_select_preset custom` 和 `vf_repair_context custom`（返回现场截图与蓝图）；没有用 `vf_click`/`vf_key` 对真实游戏做改变进度的操作。
- 注意：实际游戏输入需要用户明确授权、目标窗口在前台、确认坐标与资源后果；任何错误或异常都应先停止，不要为了测试重复操作。
- 真实失败闭环验证：临时预设 `DSH自动修复自检_1` 只含一个必选识别步骤（模板 `auto`、超时 0.4 秒）；在测试窗运行后 `vf_wait_run` 返回 `execution_states.fail_step=timeout`、`needs_repair=true`、`repair_context_ready=true`，且没有弹出阻塞对话框；紧接着 `vf_repair_context` 返回失败截图、失败步骤、日志和完整蓝图。随后用 `vf_delete_preset` 删除临时预设，恢复为 `custom`。

## 12. 扩编实练第7关识别优先修正

- 实际通关 ST-07（模拟关卡VII）后，曾用录制动作整理出 `少女前线2扩编实练第7关`；初版前 9 步为坐标点击。
- 按“以后尽可能使用模板识别”的要求，重新从原录制的 9 个动作帧提取模板（模板 35～43），并逐一用对应 before 帧做正样本验证，9 个得分均为 1.0；保留模板 34 作为“任务完成/确认”的等待与点击识别。
- 最终预设共 11 步：步骤 1～9 全部为 `normal` 识别点击；步骤 10 为 `click=false` 的识别等待（最长 180 秒）；步骤 11 为识别点击确认。`vf_commit_blueprint` 返回 `risks=[]`，当前 revision 为 `8d857bc95bc20a75`。
- 规则已写入 Skill 和 AI 录制指南：识别优先，不得因为坐标点击更快而把整条导航流程降级为坐标；最终报告必须列出剩余坐标步骤数量与原因。没有为了验证再次运行该预设。

## 13. DSH 插件公开发布准备

- 包名从 `@local/visionflow-dsh` 改为 `@gewehr-41/visionflow-dsh`，与已注册的 npm 用户名 `gewehr-41` 对齐（最初的 `@gewher-41` 拼写已在发布前纠正）；许可证采用 MIT，补根目录与插件目录 LICENSE。
- 移除 `cordis.patch.yml` 中的本机绝对路径。插件自带 `python/mcp_server.py` 和 `skills/`；运行时优先通过 DSH profile 目录（`DSH_PROFILE_DIR` 或 DSH 启动参数中的 profile 路径）定位，找不到时回退到 `VISIONFLOW_HOME`，再回退到 `%USERPROFILE%\Desktop\VisionFlow_Automator`。Python 默认使用 `python`，可通过 `VISIONFLOW_PYTHON` 指定。
- 在本机 DSH desktop profile 中用 `install_bundle` 安装 `@gewehr-41/visionflow-dsh`，返回 `application: applied`。插件进程实际启动命令为 profile 下的 `node_modules/@gewehr-41/visionflow-dsh/python/mcp_server.py`，说明自带适配器和 profile 路径解析生效。
- 新会话重新加载了 `visionflow-script-builder` Skill 和全部 `vf_*` 工具；启动 VisionFlow 0.6.1 后，`vf_ping` 返回 `ok: true`。
- `npm pack --dry-run` 检查到包内包含 LICENSE、README、cordis.patch.yml、locale、icon、skills、python/mcp_server.py；版本 1.0.0。
- 新增 `tests/test_dsh_plugin_package.py` 检查公开包名、MIT、无本机绝对路径、自带适配器与根 `mcp_server.py` 一致（4 项通过）。
- 已重新生成 `dist/gewehr-41-visionflow-dsh-1.0.0.tgz`；移除旧的 `@gewher-41` 包后，通过 `install_bundle` 安装该 tarball，返回 `application: applied`。进程命令确认为 profile 下的 `node_modules/@gewehr-41/visionflow-dsh/python/mcp_server.py`，`vf_ping` 返回 `ok: true`。
- npm 账号和本机 CLI 登录均已完成（用户名 `gewehr-41`）。`@gewehr-41/visionflow-dsh@1.0.0` 已发布到公共 npm（发布时间 2026-12-16T15:46:05Z）；从 npm 下载的 1.0.0 tarball 与本地 `dist/gewehr-41-visionflow-dsh-1.0.0.tgz` 的 SHA256 一致（`15639A6A8D7EFF8A8854C3B934398FCF9037F01343B487CF2B690F9D31D43FAF`）。再次发布同一版本会得到 `You cannot publish over the previously published versions: 1.0.0`，后续改动需先提升版本号。主仓库上的插件预发布和 `dsh-v1.0.0` tag 已下架；插件已迁移到独立仓库 <https://github.com/Gewehr-41/visionflow-dsh> 并发布 `v1.0.0`，该仓库同时包含指南和验证文档的副本。
