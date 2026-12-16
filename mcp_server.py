# -*- coding: utf-8 -*-
"""Minimal MCP stdio adapter for the running VisionFlow Automator GUI.

This process contains no recorder or automation logic.  It only translates
MCP JSON-RPC requests into whitelisted requests over the current user's local
named pipe.  Tool results that carry images are returned as MCP image content.
"""
import hashlib
import json
import os
import socket
import sys
import tempfile
from pathlib import Path

SERVER_NAME = "visionflow"
SERVER_VERSION = "1.0"
SUPPORTED_PROTOCOLS = ("2026-07-28", "2025-11-25", "2025-06-18", "2024-11-05")
_BASE_DIR = Path(tempfile.gettempdir()) / "VisionFlowAutomator"
_ENDPOINT = _BASE_DIR / "agent_ipc.json"


def _user_hash():
    try:
        import getpass
        name = getpass.getuser()
    except Exception:
        name = os.environ.get("USERNAME") or "user"
    return hashlib.sha256(str(name).encode("utf-8")).hexdigest()[:12]


def _endpoint():
    if not _ENDPOINT.is_file():
        return None
    try:
        data = json.loads(_ENDPOINT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("port") or not data.get("token"):
        return None
    return data


def call_app(method, arguments=None):
    endpoint = _endpoint()
    if endpoint is None:
        return {
            "ok": False,
            "error": "VisionFlow Automator 未运行，或本地桥接尚未启动。请先启动 VisionFlow 后重试。",
            "recoverable": True,
        }
    try:
        connection = socket.create_connection(
            (str(endpoint.get("host") or "127.0.0.1"), int(endpoint["port"])), timeout=5.0)
        try:
            connection.settimeout(125.0)
            request = {"method": method, "params": arguments or {},
                       "token": endpoint["token"]}
            connection.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
            buffer = b""
            while b"\n" not in buffer and len(buffer) < 8 * 1024 * 1024:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                buffer += chunk
            if not buffer:
                return {"ok": False, "error": "VisionFlow 本地桥接没有返回结果。",
                        "recoverable": True}
            result = json.loads(buffer.split(b"\n", 1)[0].decode("utf-8"))
        finally:
            connection.close()
        if not isinstance(result, dict):
            return {"ok": False, "error": "VisionFlow 返回了无效响应。"}
        return result
    except (OSError, EOFError, ValueError) as exc:
        return {"ok": False, "error": f"无法连接 VisionFlow 本地桥接：{exc}",
                "recoverable": True}
    except Exception as exc:
        return {"ok": False, "error": f"调用 VisionFlow 失败：{exc}"}


def _tool(name, description, properties=None, required=None):
    schema = {"type": "object", "properties": properties or {},
              "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    _tool("vf_ping", "检查 VisionFlow 是否运行，返回版本和可用能力。"),
    _tool("vf_project_state",
          "读取当前预设、预设列表、运行/录制状态、revision 和分页步骤。",
          {"offset": {"type": "integer", "minimum": 0, "description": "零起始步骤偏移"},
           "limit": {"type": "integer", "minimum": 1, "maximum": 200,
                     "description": "本页步骤数量，默认 50"}}),
    _tool("vf_list_windows", "列出当前可见窗口的 window_id、标题和屏幕矩形，用于选择录制目标。"),
    _tool("vf_start_recording",
          "对指定 window_id 开始录制鼠标/键盘并保存点击前后画面。录制期间由 DSH 独占输入；按 F9 或调用 vf_stop_recording 停止。",
          {"window_id": {"type": "string", "description": "vf_list_windows 返回的 window_id"},
           "pre_click_seconds": {"type": "number", "minimum": 0, "maximum": 5,
                                 "description": "点击前画面缓存秒数，默认 1"},
           "capture_printable_keys": {"type": "boolean", "description": "是否记录可打印按键原文，默认 false；密码框不要开启"},
           "hide_window": {"type": "boolean", "description": "录制时隐藏 VisionFlow 主窗口，默认 true"}},
          ["window_id"]),
    _tool("vf_stop_recording", "停止录制并等待末帧处理完成；重复调用同一会话返回同一结果。",
          {"session_id": {"type": "string"}}, ["session_id"]),
    _tool("vf_get_recording",
          "分页读取会话动作：action_id、时间、类型、窗口局部坐标、前后图引用、意图和结果。坐标以目标窗口左上角为原点。",
          {"session_id": {"type": "string"},
           "offset": {"type": "integer", "minimum": 0},
           "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
          ["session_id"]),
    _tool("vf_action_image", "读取指定动作的点击前或点击后目标窗口画面（返回图片）。",
          {"action_id": {"type": "string"}, "which": {"type": "string", "enum": ["before", "after"]},
           "session_id": {"type": "string"}}, ["action_id"]),
    _tool("vf_extract_template",
          "用动作的原始画面按原图像素矩形 [x,y,width,height] 裁剪临时模板，返回 template_id 和点击偏移；提交前不写模板库。",
          {"action_id": {"type": "string"},
           "which": {"type": "string", "enum": ["before", "after"]},
           "rect": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4,
                    "description": "目标窗口原图像素 [x,y,width,height]"},
           "session_id": {"type": "string"}}, ["action_id", "rect"]),
    _tool("vf_test_recognition",
          "用临时模板在指定动作的录制帧上离线匹配，返回得分、位置、阈值和是否命中；不发送点击。",
          {"template_id": {"type": "string"}, "action_id": {"type": "string"},
           "which": {"type": "string", "enum": ["before", "after"]},
           "threshold": {"type": "number", "minimum": 0, "maximum": 1},
           "session_id": {"type": "string"}}, ["template_id", "action_id"]),
    _tool("vf_preview_steps",
          "把已选动作整理成待确认草稿：生成识别/坐标点击、拖动或按键步骤，暂存模板，返回 draft_id、revision、风险与待审项。",
          {"session_id": {"type": "string"}, "target_preset": {"type": "string"},
           "insert_mode": {"type": "string", "enum": ["new", "append", "after", "before"],
                           "description": "new=新建预设；append/after/before=插入已有预设"},
           "anchor_step_id": {"type": "string", "description": "after/before 时必填"},
           "actions": {"type": "array", "minItems": 1, "items": {"type": "object",
                        "properties": {"action_id": {"type": "string"},
                                       "mode": {"type": "string", "enum": ["ignore", "recognition", "coordinate", "click_until_gone", "drag", "key", "key_press"]},
                                       "template_id": {"type": "string"},
                                       "step_type": {"type": "string", "enum": ["normal", "click_until_gone"]},
                                       "description": {"type": "string"},
                                       "after_wait": {"type": "number"},
                                       "timeout": {"type": "number"},
                                       "key": {"type": "string"},
                                       "click_interval": {"type": "number"},
                                       "stop_delay": {"type": "number"},
                                       "stop_on_change": {"type": "boolean"}},
                        "required": ["action_id"], "additionalProperties": False}}},
          ["session_id", "target_preset", "actions"]),
    _tool("vf_commit_steps",
          "在用户确认草稿后一次提交：写入模板、插入步骤、保存预设并刷新主界面。必须传预览返回的 revision；request_id 用于幂等重试。",
          {"draft_id": {"type": "string"}, "expected_revision": {"type": "string"},
           "request_id": {"type": "string"}}, ["draft_id", "expected_revision", "request_id"]),
    _tool("vf_run_script", "在用户确认后启动指定预设和目标窗口的回放；会实际发送输入。",
          {"preset": {"type": "string"}, "window_id": {"type": "string"},
           "loop": {"type": "boolean"},
           "breakpoint_step_ids": {"type": "array", "items": {"type": "string"},
                                   "description": "可选：运行到这些步骤 id 前暂停，等待 vf_resume_script"}},
          ["preset"]),
    _tool("vf_status", "查看脚本运行状态、当前步骤和录制状态。",
          {"run_id": {"type": "string"}}),
    _tool("vf_stop_script", "立即请求停止正在运行的脚本，不依赖模型响应。",
          {"run_id": {"type": "string"}}),
    _tool("vf_prepare_action",
          "可选兜底：在发送原生动作前保存目标窗口画面和意图；与 vf_finish_action 配对，用于录制漏记时补动作并避免双记。",
          {"session_id": {"type": "string"}, "kind": {"type": "string", "enum": ["click", "drag", "key"]},
           "x": {"type": "integer"}, "y": {"type": "integer"},
           "x2": {"type": "integer"}, "y2": {"type": "integer"},
           "key": {"type": "string"}, "intent": {"type": "string"}},
          ["session_id", "kind", "x", "y"]),
    _tool("vf_finish_action",
          "上报 prepare_action 对应动作的真实位置和结果；若录制事件已到达则按 action_id 关联，不重复记录。",
          {"action_id": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"},
           "x2": {"type": "integer"}, "y2": {"type": "integer"},
           "key": {"type": "string"}, "result": {"type": "string"}},
          ["action_id"]),
    _tool("vf_get_blueprint",
          "读取指定预设的完整蓝图：任务节点、按 id 表示的 connections、布局和分组元数据。"
          "节点保留原任务字段；条件/循环/事件/选择的跳转字段也可直接编辑。"
          "没有显式 flow_next 的普通节点在 VisionFlow 中按顺序隐式连接，connections 只列显式连接。",
          {"preset": {"type": "string", "description": "预设名；省略为当前预设"}}),
    _tool("vf_preview_blueprint",
          "整图预览并校验蓝图草稿：支持 condition（true/false）、loop（body/exit、有限 loop_count）、"
          "switch（default/case）、event、detour/timeout 失败分支。tasks 是完整节点数组，节点 id 必须稳定；"
          "connections 使用输出端口名 output/true/false/body/exit/triggered/timeout/event_timeout/"
          "default/选择分支名。提供 connections 时以其为准，覆盖 tasks 中相应跳转字段。"
          "只生成草稿，不写工程；errors 非空时不能提交。",
          {"preset": {"type": "string", "description": "目标预设名"},
           "tasks": {"type": "array", "minItems": 1, "items": {"type": "object",
                     "additionalProperties": True},
                     "description": "完整节点/任务数组；每项含稳定 id、type 及类型所需参数"},
           "connections": {"type": "array", "items": {"type": "object",
                           "properties": {"source": {"type": "string"},
                                          "output": {"type": "string"},
                                          "target": {"type": "string"}},
                           "required": ["source", "output", "target"],
                           "additionalProperties": False},
                          "description": "按节点 id 表示的连接列表"},
           "create_new": {"type": "boolean", "description": "为 true 时创建新预设；目标已存在会拒绝"},
           "layout": {"type": "object", "description": "可选布局：positions 以节点索引字符串为键，另可含 zoom"},
           "group_metadata": {"type": "object", "description": "可选分组元数据；省略时沿用现有预设"}},
          ["preset", "tasks"]),
    _tool("vf_commit_blueprint",
          "在用户确认蓝图草稿后一次提交整张蓝图（条件、循环、异常分支、布局）；使用预览返回的 revision；"
          "request_id 用于幂等重试。提交前检查脚本运行、未应用编辑、蓝图窗口、工程/蓝图是否已变化。",
          {"draft_id": {"type": "string"}, "expected_revision": {"type": "string"},
           "request_id": {"type": "string"}},
          ["draft_id", "expected_revision", "request_id"]),
    _tool("vf_pause_script", "暂停运行中的脚本；可在命中断点或手动检查时使用。"),
    _tool("vf_resume_script", "继续被暂停的脚本。"),
    _tool("vf_get_scene",
          "读取当前运行现场：步骤状态、失败步骤、日志末尾、目标窗口截图，供 DSH 分析下一步或修复。"
          "会返回图片；只捕获当前目标窗口，不抓取整个桌面。",
          {"window_id": {"type": "string", "description": "可选：明确要截图的窗口"}}),
    _tool("vf_select_preset", "切换当前预设；脚本运行中不能切换。",
          {"name": {"type": "string"}}, ["name"]),
    _tool("vf_create_preset", "创建并选中一个空预设（或传入初始 tasks）；不覆盖已有预设。",
          {"name": {"type": "string"},
           "tasks": {"type": "array", "items": {"type": "object",
                     "additionalProperties": True}}},
          ["name"]),
    _tool("vf_rename_preset", "重命名已有预设，保留步骤、分组元数据和蓝图。",
          {"old_name": {"type": "string"}, "new_name": {"type": "string"}},
          ["old_name", "new_name"]),
    _tool("vf_duplicate_preset", "复制已有预设为新名称，包含步骤、分组和蓝图。",
          {"source_name": {"type": "string"}, "target_name": {"type": "string"}},
          ["source_name", "target_name"]),
    _tool("vf_delete_preset", "删除命名预设（不能删除 custom）；删除前需用户确认。",
          {"name": {"type": "string"}}, ["name"]),
    _tool("vf_list_templates", "列出模板库中的 PNG 模板名，供修改步骤时确认可用模板。"),
    _tool("vf_click",
          "向明确指定的窗口发送一次真实鼠标点击（目标窗口局部坐标）。需要用户授权；"
          "调用前会确认目标窗口在前台；录制中会自动用 prepare/finish 关联动作。",
          {"window_id": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"},
           "button": {"type": "string", "enum": ["left", "right", "middle"]},
           "intent": {"type": "string"}}, ["window_id", "x", "y"]),
    _tool("vf_drag",
          "向明确指定的窗口发送真实拖动（窗口局部坐标）。目标窗口必须在前台。",
          {"window_id": {"type": "string"},
           "start_x": {"type": "integer"}, "start_y": {"type": "integer"},
           "end_x": {"type": "integer"}, "end_y": {"type": "integer"},
           "duration": {"type": "number", "minimum": 0, "maximum": 10},
           "button": {"type": "string", "enum": ["left", "right", "middle"]},
           "intent": {"type": "string"}},
          ["window_id", "start_x", "start_y", "end_x", "end_y"]),
    _tool("vf_key",
          "向明确指定的窗口发送按键或组合键（例如 enter、esc、a、ctrl+c）。不接受任意文本输入。",
          {"window_id": {"type": "string"}, "key": {"type": "string"},
           "intent": {"type": "string"}}, ["window_id", "key"]),
    _tool("vf_move_mouse", "把鼠标移动到目标窗口局部坐标（不点击）；目标窗口必须在前台。",
          {"window_id": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"},
           "duration": {"type": "number", "minimum": 0, "maximum": 10}},
          ["window_id", "x", "y"]),
    _tool("vf_repair_context",
          "一次返回失败现场、目标窗口截图和当前完整蓝图（tasks/connections/layout），"
          "供 DSH 分析问题并生成修复草稿；不写入、不自动重试。",
          {"preset": {"type": "string"}}),
    _tool("vf_wait_run",
          "等待当前脚本运行结束（最多 115 秒），返回状态、失败步骤和是否需要修复；"
          "失败时自动保存本次现场供 vf_repair_context 使用。",
          {"timeout_ms": {"type": "integer", "minimum": 0, "maximum": 115000}},
          []),
]


def _write_json(payload):
    # DSH speaks UTF-8 JSON regardless of the Windows console code page.
    sys.stdout.buffer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _result_payload(result):
    if isinstance(result, dict) and result.get("data_base64"):
        image = {k: v for k, v in result.items() if k != "data_base64"}
        content = [
            {"type": "text", "text": json.dumps(image, ensure_ascii=False)},
            {"type": "image", "data": result["data_base64"],
             "mimeType": result.get("mime", "image/png")},
        ]
    else:
        content = [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]
    return {"content": content, "isError": not bool(
        isinstance(result, dict) and result.get("ok", False))}


def handle_request(request):
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}
    if method == "initialize":
        requested = str(params.get("protocolVersion") or "")
        protocol = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[-1]
        _write_json({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": protocol,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }})
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        _write_json({"jsonrpc": "2.0", "id": request_id, "result": {}})
        return
    if method == "tools/list":
        _write_json({"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}})
        return
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name not in {tool["name"] for tool in TOOLS}:
            result = {"ok": False, "error": f"未知工具：{name}"}
        else:
            result = call_app(name, arguments)
        _write_json({"jsonrpc": "2.0", "id": request_id, "result": _result_payload(result)})
        return
    if method in ("resources/list", "prompts/list"):
        key = "resources" if method == "resources/list" else "prompts"
        _write_json({"jsonrpc": "2.0", "id": request_id, "result": {key: []}})
        return
    if request_id is not None:
        _write_json({"jsonrpc": "2.0", "id": request_id,
                     "error": {"code": -32601, "message": f"method not found: {method}"}})


def main():
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            _write_json({"jsonrpc": "2.0", "id": None,
                         "error": {"code": -32700, "message": "invalid json"}})
            continue
        if isinstance(request, list):
            for item in request:
                if isinstance(item, dict):
                    handle_request(item)
        elif isinstance(request, dict):
            handle_request(request)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
