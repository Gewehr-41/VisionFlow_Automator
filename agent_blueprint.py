# -*- coding: utf-8 -*-
"""Blueprint graph helpers for the DSH bridge.

A blueprint is exchanged as ``tasks`` (the same task dictionaries VisionFlow
already uses) plus ``connections`` using stable output port names.  Jump fields
on the tasks remain the execution format; connections are converted to those
fields when a draft is prepared.
"""
from copy import deepcopy

from nodes import CONNECTION_OUTPUT_FIELDS, NodeGraph, TaskNode, normalize_task
from step_types import STEP_TYPE_LABELS

# Ports understood by the task format but missing from the older central map.
EXTRA_OUTPUT_FIELDS = {
    "event_timeout": "event_timeout_target",
    "default": "switch_default_jump_to",
}
ALL_OUTPUT_FIELDS = dict(CONNECTION_OUTPUT_FIELDS)
ALL_OUTPUT_FIELDS.update(EXTRA_OUTPUT_FIELDS)


def _index_by_id(tasks):
    return {str(task.get("id")): index for index, task in enumerate(tasks)}


def _target_id(tasks, index_by_id, value):
    if value is None:
        return None
    try:
        index = int(value) - 1
    except (TypeError, ValueError):
        return None
    if 0 <= index < len(tasks):
        return tasks[index].get("id")
    return None


def connections_from_tasks(tasks):
    """Return user-facing connections derived from the task jump fields."""
    tasks = list(tasks or [])
    index_by_id = _index_by_id(tasks)
    connections = []
    for index, task in enumerate(tasks):
        source = str(task.get("id"))
        flow = task.get("flow_next")
        if flow is not None and str(flow) in index_by_id:
            connections.append({"source": source, "output": "output", "target": str(flow)})
        for output, field in ALL_OUTPUT_FIELDS.items():
            if field == "flow_next":
                continue
            target_id = _target_id(tasks, index_by_id, task.get(field))
            if target_id is not None:
                connections.append({"source": source, "output": output, "target": str(target_id)})
        for case, target_number in (task.get("switch_cases") or {}).items():
            target_id = _target_id(tasks, index_by_id, target_number)
            if target_id is not None:
                connections.append({"source": source, "output": str(case), "target": str(target_id)})
    return connections


def output_names(task):
    try:
        return tuple(TaskNode(task).outputs())
    except Exception:
        return ("output",)


def apply_connections(tasks, connections):
    """Apply ``connections`` to copies of tasks; return (tasks, errors)."""
    result = [normalize_task(task) for task in deepcopy(list(tasks or []))]
    errors = []
    index_by_id = _index_by_id(result)
    # Connections are authoritative: clear every known jump field first.
    for task in result:
        for field in set(ALL_OUTPUT_FIELDS.values()) | {"switch_cases"}:
            if field == "flow_next":
                task.pop(field, None)
            elif field == "switch_cases":
                task.pop(field, None)
            else:
                task[field] = None
    seen = set()
    for number, connection in enumerate(connections or [], 1):
        if not isinstance(connection, dict):
            errors.append(f"连接 {number}: 不是对象")
            continue
        source_id = str(connection.get("source") or "")
        target_id = str(connection.get("target") or "")
        output = str(connection.get("output") or "")
        source_index = index_by_id.get(source_id)
        target_index = index_by_id.get(target_id)
        if source_index is None:
            errors.append(f"连接 {number}: 源节点不存在：{source_id}")
            continue
        if target_index is None:
            errors.append(f"连接 {number}: 目标节点不存在：{target_id}")
            continue
        if source_index == target_index:
            errors.append(f"连接 {number}: 节点不能连接自身")
            continue
        marker = (source_id, output)
        if marker in seen:
            errors.append(f"连接 {number}: 同一输出重复连接：{source_id}.{output}")
            continue
        seen.add(marker)
        task = result[source_index]
        if output == "output":
            task["flow_next"] = target_id
            task.pop("flow_next_disabled", None)
        elif output in ALL_OUTPUT_FIELDS:
            task[ALL_OUTPUT_FIELDS[output]] = target_index + 1
        elif str(task.get("type")) == "switch" and output:
            cases = task.setdefault("switch_cases", {})
            cases[output] = target_index + 1
        else:
            errors.append(f"连接 {number}: 节点 {source_id} 没有输出端口 {output}")
    return result, errors


def auto_layout(tasks):
    positions = {}
    for index in range(len(tasks)):
        positions[str(index)] = [60 + (index % 4) * 260, 60 + (index // 4) * 150]
    return {"positions": positions, "zoom": 1.0}


def normalize_layout(layout, tasks, existing=None):
    """Keep supplied/existing coordinates and fill missing node positions."""
    result = deepcopy(layout) if isinstance(layout, dict) else deepcopy(existing or {})
    if not isinstance(result, dict):
        result = {}
    positions = result.setdefault("positions", {})
    if not isinstance(positions, dict):
        positions = {}
        result["positions"] = positions
    fallback = auto_layout(tasks)["positions"]
    for index in range(len(tasks)):
        key = str(index)
        value = positions.get(key)
        if not (isinstance(value, (list, tuple)) and len(value) == 2):
            positions[key] = fallback[key]
    result.setdefault("zoom", 1.0)
    return result


def validate_blueprint(tasks, connections):
    """Return (errors, warnings, risks) for a proposed blueprint."""
    errors = []
    warnings = []
    risks = []
    if not isinstance(tasks, list) or not tasks:
        return ["tasks 必须是非空节点数组。"], warnings, risks
    seen_ids = set()
    for number, task in enumerate(tasks, 1):
        if not isinstance(task, dict):
            errors.append(f"节点 {number}: 不是对象")
            continue
        node_id = str(task.get("id") or "").strip()
        if not node_id:
            errors.append(f"节点 {number}: 缺少稳定 id")
        elif node_id in seen_ids:
            errors.append(f"节点 {number}: id 重复：{node_id}")
        seen_ids.add(node_id)
        task_type = str(task.get("type") or "normal")
        if task_type not in STEP_TYPE_LABELS:
            errors.append(f"节点 {number}: 未知类型 {task_type}")
        if task_type == "condition":
            templates = (task.get("condition_templates") or
                         ([task.get("condition_template")] if task.get("condition_template") else []) or
                         ([task.get("template")] if task.get("template") else []))
            if not templates:
                errors.append(f"节点 {number}: 条件节点必须提供 condition_templates/condition_template")
            operator = str(task.get("condition_operator", "any")).lower()
            if operator not in ("any", "all", "not"):
                errors.append(f"节点 {number}: condition_operator 只能是 any/all/not")
            if task.get("condition_true_jump_to") in (None, ""):
                warnings.append(f"节点 {number}: 条件成立分支未连接")
            if task.get("condition_false_jump_to") in (None, ""):
                warnings.append(f"节点 {number}: 条件不成立分支未连接")
        elif task_type == "loop":
            try:
                count = int(task.get("loop_count", 1))
            except (TypeError, ValueError):
                errors.append(f"节点 {number}: loop_count 必须是整数")
                count = 0
            if count <= 0:
                errors.append(f"节点 {number}: loop_count 必须大于 0")
            elif count > 100000:
                warnings.append(f"节点 {number}: loop_count 很大（{count}），请确认循环可退出")
            if task.get("loop_target") in (None, ""):
                warnings.append(f"节点 {number}: 循环体 branch/body 未连接")
            if task.get("loop_exit_target") in (None, ""):
                warnings.append(f"节点 {number}: 循环退出分支未连接")
        if task_type == "event" and task.get("event_timeout_target") in (None, ""):
            warnings.append(f"节点 {number}: 事件超时分支未连接")
        if task_type == "mouse_click" or task.get("recorded_window_coordinates"):
            risks.append({"node_id": str(task.get("id")), "risk": "使用固定坐标点击；窗口移动、分辨率或界面缩放会失效"})
        detour_enabled = task.get("detour_enabled")
        if detour_enabled is True and task.get("detour_jump_to") in (None, ""):
            warnings.append(f"节点 {number}: 已启用迂回但没有失败跳转")
        for key in ("retry_count", "loop_count"):
            if key in task:
                try:
                    if int(task.get(key)) < 0:
                        errors.append(f"节点 {number}: {key} 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"节点 {number}: {key} 必须是整数")

    graph = NodeGraph([normalize_task(task) for task in tasks])
    try:
        errors.extend(graph.validate())
        reachable = graph.reachable_indices()
        for index in range(len(graph.nodes)):
            if index not in reachable and index != graph.entry_index():
                node = graph.nodes[index].task
                warnings.append(f"节点 {index + 1}: 从入口不可达（{node.get('description', '')}）")
        for task in graph.nodes:
            for field in ("timeout_jump_to", "wait_timeout_jump_to", "detour_jump_to",
                          "detour_success_jump_to", "condition_true_jump_to",
                          "condition_false_jump_to", "loop_target", "loop_exit_target",
                          "switch_default_jump_to", "event_timeout_target"):
                value = task.task.get(field)
                if value in (None, ""):
                    continue
                try:
                    target = int(value)
                except (TypeError, ValueError):
                    errors.append(f"节点 {task.node_id}: {field} 不是步骤序号：{value}")
                    continue
                if not 1 <= target <= len(graph.nodes):
                    errors.append(f"节点 {task.node_id}: {field} 指向不存在的步骤 {value}")
    except Exception as exc:
        errors.append(f"蓝图校验失败：{exc}")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings)), risks
