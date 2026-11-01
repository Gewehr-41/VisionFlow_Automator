# -*- coding: utf-8 -*-
"""自动更新检查的界面部分：后台线程检查 + 结果提示。

为什么放这里而不是 gui_pyside6.py
--------------------------------
`gui_pyside6.py` 已经 2000 行；更新检查是"可选旁路功能"，出错也不能影响主流程，
单独一个模块既方便测（不构造主窗口就能验证提示逻辑），也不会让主窗口继续膨胀。

线程模型
--------
检查在 `threading.Thread(daemon=True)` 里跑（网络请求不能卡 GUI 线程），结果通过
`UpdateCheckRunner.finished` 信号回到 GUI 线程——Qt 的跨线程信号默认排队投递，
所以在主线程里弹对话框是安全的。
"""
import fnmatch
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox

import update_check
import update_manifest

UPDATE_EXE = "VisionFlow_Automator.exe"      # 与打包产物保持一致
UPDATE_BACKUP_PREFIX = "_backup_update_"     # 自动更新前的程序备份目录（不含用户数据）


class UpdateCheckRunner(QObject):
    """在后台线程里跑一次检查，完成后发 `finished(UpdateInfo)`。"""

    finished = Signal(object)

    def start(self, current=None, **kwargs):
        def _work():
            try:
                result = update_check.check_for_update(current=current, **kwargs)
            except Exception as exc:      # 双保险：检查失败绝不能带崩界面
                result = update_check.UpdateInfo(
                    False, "", current or "", "", "", f"检查更新失败：{exc}")
            self.finished.emit(result)

        threading.Thread(target=_work, daemon=True, name="vf-update-check").start()


def can_auto_update(result):
    """是否支持一键自动更新：打包版（frozen）且 Release 里有 zip 资产。"""
    return bool(getattr(sys, "frozen", False) and getattr(result, "asset_url", ""))


def ask_update_choice(parent, result):
    """发现新版本时的三选一：自动更新 / 打开发布页 / 稍后。"""
    box = QMessageBox(parent)
    box.setWindowTitle("发现新版本")
    box.setIcon(QMessageBox.Icon.Information)
    box.setText(f"发现新版本 {result.remote_version}（当前 {result.current_version}）。\n\n"
                "可以自动下载并安装更新，也可以打开发布页手动查看。")
    auto_button = box.addButton("自动更新", QMessageBox.ButtonRole.AcceptRole)
    page_button = box.addButton("打开发布页", QMessageBox.ButtonRole.ActionRole)
    box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(auto_button)
    box.exec()
    clicked = box.clickedButton()
    if clicked is auto_button:
        return "auto"
    if clicked is page_button:
        return "page"
    return None


class UpdateDownloadRunner(QObject):
    """后台下载更新 zip，不阻塞界面。"""

    progress = Signal(int, int)
    finished = Signal(object)      # {"path": str|None, "error": str|None}

    def start(self, url, destination, proxy=None):
        def _work():
            try:
                path = update_check.download_asset(
                    url, destination, proxy=proxy,
                    progress=lambda downloaded, total: self.progress.emit(downloaded, total),
                    max_bytes=2048 * 1024 * 1024,
                )
                self.finished.emit({"path": path, "error": None})
            except Exception as exc:
                self.finished.emit({"path": None, "error": str(exc)})

        threading.Thread(target=_work, daemon=True, name="vf-update-download").start()


def choose_update_asset(result, install_dir):
    """选择本次下载哪个资产：本地有匹配 manifest 时优先增量包，否则完整包。

    返回 {url,name,size,kind}；没有可用资产返回 None。
    """
    local = update_manifest.load_local_manifest(install_dir)
    delta_url = getattr(result, "delta_url", "")
    full_url = getattr(result, "full_url", "")
    if delta_url and local:
        local_version = str(local.get("version") or "")
        base_version = str(getattr(result, "delta_base_version", "") or "")
        # base 能从文件名解析时严格比对；只有 delta 发布、文件名不规范时先允许下载，
        # 下载后 prepare_update_package 会用 manifest 里的 base_version 再校验一次。
        if (base_version and local_version == base_version) or (not base_version and not full_url):
            return {
                "url": delta_url,
                "name": getattr(result, "delta_name", "") or "update_delta.zip",
                "size": int(getattr(result, "delta_size", 0) or 0),
                "kind": update_manifest.KIND_DELTA,
            }
    if not full_url:
        fallback = getattr(result, "asset_url", "")
        # asset_url 可能是 delta（check_for_update 的默认选择）；不能把 delta 当完整包下载
        if fallback and fallback != getattr(result, "delta_url", ""):
            full_url = fallback
    if full_url:
        return {
            "url": full_url,
            "name": getattr(result, "full_name", "") or getattr(result, "asset_name", "") or "update.zip",
            "size": int(getattr(result, "full_size", 0) or getattr(result, "asset_size", 0) or 0),
            "kind": update_manifest.KIND_FULL,
        }
    return None


def _version_tuple(text):
    return update_check.parse_version(text)


def _full_asset(result):
    url = getattr(result, "full_url", "")
    if not url:
        return None
    return {
        "url": url,
        "name": getattr(result, "full_name", "") or "update.zip",
        "size": int(getattr(result, "full_size", 0) or 0),
        "kind": update_manifest.KIND_FULL,
    }


def plan_update_route(result, install_dir):
    """规划更新：完整包 / 单个 delta / 多段 delta 链。

    返回：
      {"kind": "full", ...}
      {"kind": "delta", "asset": {...}}
      {"kind": "chain", "assets": [...]}
    没有可用路线返回 None。
    """
    full = _full_asset(result)
    local = update_manifest.load_local_manifest(install_dir)
    if not local:
        return full

    local_version = _version_tuple(local.get("version"))
    target_version = _version_tuple(getattr(result, "remote_version", ""))
    if not local_version or not target_version:
        return full

    edges = []
    for asset in getattr(result, "delta_assets", []) or []:
        base = asset.get("base_version") or update_check.delta_base_version_from_name(
            asset.get("name", ""))
        target = asset.get("target_version") or update_check.delta_target_version_from_name(
            asset.get("name", ""))
        base_key = _version_tuple(base)
        target_key = _version_tuple(target)
        if not base_key or not target_key or target_key <= base_key:
            continue
        edges.append({
            "base": base,
            "target": target,
            "base_key": base_key,
            "target_key": target_key,
            "url": asset.get("url", ""),
            "name": asset.get("name", "delta.zip"),
            "size": int(asset.get("size", 0) or 0),
        })
    if not edges:
        return full

    # Dijkstra：优先总下载量，再优先段数；段数少但仍下载更多的路线不选
    import heapq
    distances = {local_version: (0, 0)}
    previous = {}
    heap = [(0, 0, local_version)]
    while heap:
        cost, hops, node = heapq.heappop(heap)
        if node == target_version:
            break
        if distances.get(node) != (cost, hops):
            continue
        for edge in edges:
            if edge["base_key"] != node:
                continue
            next_node = edge["target_key"]
            candidate = (cost + edge["size"], hops + 1)
            if next_node not in distances or candidate < distances[next_node]:
                distances[next_node] = candidate
                previous[next_node] = (node, edge)
                heapq.heappush(heap, (candidate[0], candidate[1], next_node))

    if target_version not in distances:
        return full
    path = []
    node = target_version
    while node != local_version:
        parent, edge = previous[node]
        path.append(edge)
        node = parent
    path.reverse()
    total = sum(edge["size"] for edge in path)

    # 完整包比链路还小时，直接用完整包
    if full and full["size"] and full["size"] <= total:
        return full
    if len(path) == 1:
        edge = path[0]
        return {
            "kind": update_manifest.KIND_DELTA,
            "url": edge["url"],
            "name": edge["name"],
            "size": edge["size"],
            "base_version": edge["base"],
            "target_version": edge["target"],
        }
    return {
        "kind": "chain",
        "assets": [
            {
                "url": edge["url"],
                "name": edge["name"],
                "size": edge["size"],
                "base_version": edge["base"],
                "target_version": edge["target"],
            }
            for edge in path
        ],
        "size": total,
    }


def extract_delta_package(zip_path, extract_root):
    """提取并校验单个 delta，但不校验本地 base（链式中间段不能对照本地安装）。"""
    target = _extract_zip_safely(zip_path, extract_root)
    root = target
    manifest_path = root / update_manifest.MANIFEST_NAME
    if not manifest_path.is_file():
        raise RuntimeError("增量包根目录缺少 update_manifest.json")
    manifest = update_manifest.read_manifest(manifest_path)
    if str(manifest.get("kind") or "") != update_manifest.KIND_DELTA:
        raise RuntimeError("链式更新只接受增量包")
    if not (root / update_manifest.PAYLOAD_DIR).is_dir():
        raise RuntimeError("增量包缺少 payload 目录")
    errors = update_manifest.verify_payload(root, manifest)
    if errors:
        raise RuntimeError("增量包校验失败：" + "；".join(errors[:5]))
    return root, manifest


def _normalized_version(text):
    return _version_tuple(text)


def prepare_update_chain(zip_paths, extract_root, install_dir, target_version=""):
    """把多段 delta 合并成一个合成 delta，供现有单包助手一次安装。

    要求本地 manifest 是首段 base，且每段 target == 下一段 base；最后一版作为目标。
    返回与 prepare_update_package 相同的结构。
    """
    if not zip_paths:
        raise RuntimeError("没有增量包")
    local = update_manifest.load_local_manifest(install_dir)
    if not local:
        raise RuntimeError("当前安装缺少 update_manifest.json，不能链式更新")
    root = Path(extract_root)
    root.mkdir(parents=True, exist_ok=True)

    stages = []
    for index, zip_path in enumerate(zip_paths):
        stage_root, manifest = extract_delta_package(zip_path, root / f"stage_{index}")
        stages.append((stage_root, manifest))

    local_version = _normalized_version(local.get("version"))
    expected_target = _normalized_version(target_version) if target_version else ()
    previous_version = local_version
    for index, (stage_root, manifest) in enumerate(stages):
        base = manifest.get("base_version")
        version = manifest.get("version")
        if _normalized_version(base) != previous_version:
            raise RuntimeError(
                f"增量链断开：第 {index + 1} 段 base={base}，期望 {local.get('version') if index == 0 else previous_version}")
        previous_version = _normalized_version(version)
    final_manifest = stages[-1][1]
    final_version = _normalized_version(final_manifest.get("version"))
    if expected_target and final_version != expected_target:
        raise RuntimeError(f"增量链目标版本不一致：链末 {final_manifest.get('version')}，期望 {target_version}")

    local_hashes = {item["path"]: item.get("sha256") for item in local.get("files", [])}
    final_hashes = {item["path"]: item.get("sha256") for item in final_manifest.get("files", [])}
    changed = sorted(path for path, digest in final_hashes.items()
                     if local_hashes.get(path) != digest)
    deleted = sorted(path for path in local_hashes if path not in final_hashes)

    sources = {}
    deleted_seen = set()
    for stage_root, manifest in stages:
        for relative in manifest.get("changed") or []:
            sources[relative] = stage_root / update_manifest.PAYLOAD_DIR / relative
        for relative in manifest.get("deleted") or []:
            sources.pop(relative, None)
            deleted_seen.add(relative)

    missing = [path for path in deleted if path not in deleted_seen]
    if missing:
        raise RuntimeError("增量链缺少删除操作：" + "；".join(missing[:5]))

    merged_root = root / "merged"
    payload_root = merged_root / update_manifest.PAYLOAD_DIR
    merged_root.mkdir(parents=True, exist_ok=True)
    for relative in changed:
        source = sources.get(relative)
        if source is None or not source.is_file():
            raise RuntimeError(f"增量链缺少最终文件：{relative}")
        target = payload_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        expected = final_hashes.get(relative)
        if expected and update_manifest.sha256_file(target) != expected:
            raise RuntimeError(f"增量链合并后文件校验失败：{relative}")

    merged = dict(final_manifest)
    merged.update({
        "kind": update_manifest.KIND_DELTA,
        "base_version": str(local.get("version") or ""),
        "version": str(final_manifest.get("version") or ""),
        "changed": changed,
        "deleted": deleted,
        "files": list(final_manifest.get("files") or []),
    })
    update_manifest.write_manifest(merged_root, merged)
    return {
        "kind": update_manifest.KIND_DELTA,
        "root": merged_root,
        "manifest": merged,
        "changed": changed,
        "deleted": deleted,
    }


def _extract_zip_safely(zip_path, target_root):
    target_root = Path(target_root)
    target_root.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as package:
            bad = package.testzip()
            if bad:
                raise RuntimeError(f"更新包损坏（{bad}）")
            for name in package.namelist():
                normalized = name.replace("\\", "/")
                parts = normalized.split("/")
                if normalized.startswith("/") or ".." in parts or ":" in parts[0]:
                    raise RuntimeError(f"更新包包含非法路径：{name}")
            package.extractall(target_root)
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"更新包不是有效 zip：{exc}") from exc
    return target_root


def prepare_update_package(zip_path, extract_root, install_dir):
    """解压并校验更新包，返回 {kind, root, manifest, changed, deleted}。

    完整包仍走原来的整目录替换；增量包额外校验 base_version 和 payload 哈希。
    """
    target = _extract_zip_safely(zip_path, extract_root)
    manifest = None
    root = None
    try:
        manifest = update_manifest.read_manifest(target)
        if (target / update_manifest.MANIFEST_NAME).is_file():
            root = target
    except update_manifest.ManifestError:
        manifest = None
    if root is None:
        root = locate_update_root(target)
        try:
            manifest = update_manifest.read_manifest(root)
        except update_manifest.ManifestError:
            manifest = None
    if manifest is None:
        # 旧完整包没有 manifest：仍允许完整更新，只是下次无法走增量
        return {"kind": update_manifest.KIND_FULL, "root": root, "manifest": None,
                "changed": [], "deleted": []}
    kind = str(manifest.get("kind") or update_manifest.KIND_FULL)
    if kind != update_manifest.KIND_DELTA:
        if not (root / "_internal").is_dir():
            raise RuntimeError("完整更新包缺少 _internal 运行库目录")
        return {"kind": update_manifest.KIND_FULL, "root": root, "manifest": manifest,
                "changed": [], "deleted": []}

    local = update_manifest.load_local_manifest(install_dir)
    if not local:
        raise RuntimeError("当前安装缺少 update_manifest.json，不能使用增量包；请改用完整包")
    if str(local.get("version") or "") != str(manifest.get("base_version") or ""):
        raise RuntimeError(
            f"增量包基于 {manifest.get('base_version')}，当前安装是 {local.get('version')}，请改用完整包")
    errors = update_manifest.verify_payload(target, manifest)
    if errors:
        raise RuntimeError("增量包校验失败：" + "；".join(errors[:5]))
    return {
        "kind": update_manifest.KIND_DELTA,
        "root": target,
        "manifest": manifest,
        "changed": list(manifest.get("changed") or []),
        "deleted": list(manifest.get("deleted") or []),
    }


def build_delta_update_helper(install_dir, package, pid, log_dir=None, zip_path=None):
    """生成逐文件替换的 PowerShell 助手（只动 manifest 列出的文件）。"""
    install = Path(install_dir).resolve()
    staged = Path(package["root"]).resolve()
    payload = staged / update_manifest.PAYLOAD_DIR
    manifest_path = staged / update_manifest.MANIFEST_NAME
    changed = [str(item) for item in package.get("changed") or []]
    deleted = [str(item) for item in package.get("deleted") or []]
    affected = sorted(set(changed) | set(deleted))
    log_dir = Path(log_dir or tempfile.gettempdir()).resolve()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup = install / f"{UPDATE_BACKUP_PREFIX}{stamp}"
    script = log_dir / f"vf_update_{stamp}_{pid}.ps1"
    log = log_dir / f"vf_update_{stamp}_{pid}.log"
    downloaded_zip = str(zip_path) if zip_path else ""

    def ps(value):
        return "'" + str(value).replace("'", "''") + "'"

    def ps_array(values):
        if not values:
            return "@()"
        return "@(" + ", ".join(ps(value) for value in values) + ")"

    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$PID_TO_WAIT = {int(pid)}",
        f"$STAGE = {ps(payload)}",
        f"$MANIFEST = {ps(manifest_path)}",
        f"$DST = {ps(install)}",
        f"$BACKUP = {ps(backup)}",
        f"$LOG = {ps(log)}",
        f"$ZIP = {ps(downloaded_zip)}",
        f"$CHANGED = {ps_array(changed)}",
        f"$DELETED = {ps_array(deleted)}",
        f"$AFFECTED = {ps_array(affected)}",
        "function Write-UpLog([string]$text) {",
        "  Add-Content -LiteralPath $LOG -Value ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $text)",
        "}",
        "Write-UpLog 'wait for app exit'",
        "$deadline = (Get-Date).AddSeconds(120)",
        "while ($true) {",
        "  $proc = Get-Process -Id $PID_TO_WAIT -ErrorAction SilentlyContinue",
        "  if (-not $proc) { break }",
        "  if ((Get-Date) -gt $deadline) { Write-UpLog 'timeout waiting for app exit'; exit 2 }",
        "  Start-Sleep -Milliseconds 500",
        "}",
        "Write-UpLog 'backup changed files'",
        "New-Item -ItemType Directory -Path $BACKUP -Force | Out-Null",
        "foreach ($rel in $AFFECTED) {",
        "  $target = Join-Path $DST $rel",
        "  if (Test-Path -LiteralPath $target) {",
        "    $backupFile = Join-Path $BACKUP $rel",
        "    New-Item -ItemType Directory -Path (Split-Path -Parent $backupFile) -Force | Out-Null",
        "    Copy-Item -LiteralPath $target -Destination $backupFile -Force",
        "  }",
        "}",
        "if (Test-Path -LiteralPath (Join-Path $DST 'update_manifest.json')) {",
        "  Copy-Item -LiteralPath (Join-Path $DST 'update_manifest.json') -Destination (Join-Path $BACKUP '_old_manifest.json') -Force",
        "}",
        "try {",
        "  Write-UpLog 'apply changed files'",
        "  foreach ($rel in $CHANGED) {",
        "    $src = Join-Path $STAGE $rel",
        "    $targetFile = Join-Path $DST $rel",
        "    if (-not (Test-Path -LiteralPath $src)) { throw ('missing payload: ' + $rel) }",
        "    New-Item -ItemType Directory -Path (Split-Path -Parent $targetFile) -Force | Out-Null",
        "    Copy-Item -LiteralPath $src -Destination $targetFile -Force",
        "  }",
        "  foreach ($rel in $DELETED) {",
        "    Remove-Item -LiteralPath (Join-Path $DST $rel) -Force -ErrorAction SilentlyContinue",
        "  }",
        "  Copy-Item -LiteralPath $MANIFEST -Destination (Join-Path $DST 'update_manifest.json') -Force",
        f"  if (-not (Test-Path -LiteralPath (Join-Path $DST {ps(UPDATE_EXE)}))) {{ throw 'new exe missing after delta apply' }}",
        "  Write-UpLog 'restart updated app'",
        f"  Start-Process -FilePath (Join-Path $DST {ps(UPDATE_EXE)}) -WorkingDirectory $DST",
        "  Remove-Item -LiteralPath $STAGE -Recurse -Force -ErrorAction SilentlyContinue",
        f"  if ($ZIP -and (Test-Path -LiteralPath $ZIP)) {{ Remove-Item -LiteralPath $ZIP -Force -ErrorAction SilentlyContinue }}",
        "  exit 0",
        "} catch {",
        "  Write-UpLog ('delta update failed: ' + $_)",
        "  foreach ($rel in $AFFECTED) {",
        "    $backupFile = Join-Path $BACKUP $rel",
        "    $target = Join-Path $DST $rel",
        "    if (Test-Path -LiteralPath $backupFile) {",
        "      New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null",
        "      Copy-Item -LiteralPath $backupFile -Destination $target -Force",
        "    } else {",
        "      Remove-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue",
        "    }",
        "  }",
        "  $oldManifest = Join-Path $BACKUP '_old_manifest.json'",
        "  if (Test-Path -LiteralPath $oldManifest) { Copy-Item -LiteralPath $oldManifest -Destination (Join-Path $DST 'update_manifest.json') -Force }",
        "  Write-UpLog 'restart old app'",
        f"  Start-Process -FilePath (Join-Path $DST {ps(UPDATE_EXE)}) -WorkingDirectory $DST -ErrorAction SilentlyContinue",
        "  exit 1",
        "}",
        "",
    ]
    script.write_bytes(b"\xef\xbb\xbf" + ("\r\n".join(lines)).encode("utf-8"))
    return str(script)


def locate_update_root(extract_root):
    """更新 zip 解压后定位程序根目录（zip 可能带一层顶层文件夹）。"""
    root = Path(extract_root)
    if (root / UPDATE_EXE).is_file():
        return root
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / UPDATE_EXE).is_file():
            return child
    raise RuntimeError(f"更新包结构不正确（找不到 {UPDATE_EXE}）")


def extract_update_zip(zip_path, extract_root):
    """校验并解压更新 zip；返回程序根目录。失败抛 RuntimeError。"""
    target_root = Path(extract_root)
    target_root.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as package:
            bad = package.testzip()
            if bad:
                raise RuntimeError(f"更新包损坏（{bad}）")
            for name in package.namelist():
                normalized = name.replace("\\", "/")
                parts = normalized.split("/")
                if normalized.startswith("/") or ".." in parts or ":" in parts[0]:
                    raise RuntimeError(f"更新包包含非法路径：{name}")
            package.extractall(target_root)
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"更新包不是有效 zip：{exc}") from exc
    root = locate_update_root(target_root)
    if not (root / "_internal").is_dir():
        raise RuntimeError("更新包缺少 _internal 运行库目录")
    return root


def build_update_helper(install_dir, staged_dir, pid, log_dir=None, zip_path=None):
    """生成"退出后替换并重启"的 PowerShell 助手，返回 .ps1 路径。

    - 用 `Get-Process` 轮询等待旧进程退出（带 120 秒超时，不会无限卡住）；
    - 只替换 exe 和 _internal，**不动 saved_*.json 用户数据**；
    - 替换前把旧程序移到 `_backup_update_*`，失败自动回滚；
    - 整个过程由隐藏的 PowerShell 窗口执行，用户不会看到终端。
    """
    install = Path(install_dir).resolve()
    staged = Path(staged_dir).resolve()
    log_dir = Path(log_dir or tempfile.gettempdir()).resolve()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup = install / f"{UPDATE_BACKUP_PREFIX}{stamp}"
    script = log_dir / f"vf_update_{stamp}_{pid}.ps1"
    log = log_dir / f"vf_update_{stamp}_{pid}.log"
    downloaded_zip = str(zip_path) if zip_path else ""

    def ps(value):
        return "'" + str(value).replace("'", "''") + "'"

    d = "$DST"
    b = "$BACKUP"
    src = "$SRC"
    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$PID_TO_WAIT = {int(pid)}",
        f"$SRC = {ps(staged)}",
        f"$DST = {ps(install)}",
        f"$BACKUP = {ps(backup)}",
        f"$LOG = {ps(log)}",
        f"$ZIP = {ps(downloaded_zip)}",
        "function Write-UpLog([string]$text) {",
        "  Add-Content -LiteralPath $LOG -Value ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $text)",
        "}",
        "Write-UpLog 'wait for app exit'",
        "$deadline = (Get-Date).AddSeconds(120)",
        "while ($true) {",
        "  $proc = Get-Process -Id $PID_TO_WAIT -ErrorAction SilentlyContinue",
        "  if (-not $proc) { break }",
        "  if ((Get-Date) -gt $deadline) {",
        "    Write-UpLog 'timeout waiting for app exit; abort update'",
        "    exit 2",
        "  }",
        "  Start-Sleep -Milliseconds 500",
        "}",
        "Write-UpLog 'backup old program'",
        "New-Item -ItemType Directory -Path $BACKUP -Force | Out-Null",
        "function Move-Into-Backup([string]$name) {",
        "  $source = Join-Path $DST $name",
        "  if (Test-Path -LiteralPath $source) {",
        "    Move-Item -LiteralPath $source -Destination $BACKUP -Force -ErrorAction Stop",
        "  }",
        "}",
        "function Restore-From-Backup([string]$name) {",
        "  $source = Join-Path $BACKUP $name",
        "  if (Test-Path -LiteralPath $source) {",
        "    Move-Item -LiteralPath $source -Destination $DST -Force -ErrorAction SilentlyContinue",
        "  }",
        "}",
        f"try {{",
        f"  Move-Into-Backup {ps(UPDATE_EXE)}",
        f"  Move-Into-Backup {ps('_internal')}",
        "  Write-UpLog 'copy new program'",
        f"  & robocopy $SRC {d} /E /COPY:DAT /R:1 /W:1 /NFL /NDL /NJH /NJS /NP *>> $LOG",
        "  if ($LASTEXITCODE -ge 8) { throw ('robocopy failed: ' + $LASTEXITCODE) }",
        "  if (-not (Test-Path -LiteralPath (Join-Path $SRC 'update_manifest.json'))) { Remove-Item -LiteralPath (Join-Path $DST 'update_manifest.json') -Force -ErrorAction SilentlyContinue }",
        f"  if (-not (Test-Path -LiteralPath (Join-Path $DST {ps(UPDATE_EXE)}))) {{ throw 'new exe missing after copy' }}",
        "  Write-UpLog 'restart updated app'",
        f"  Start-Process -FilePath (Join-Path $DST {ps(UPDATE_EXE)}) -WorkingDirectory $DST",
        f"  Remove-Item -LiteralPath $SRC -Recurse -Force -ErrorAction SilentlyContinue",
        f"  if ($ZIP -and (Test-Path -LiteralPath $ZIP)) {{ Remove-Item -LiteralPath $ZIP -Force -ErrorAction SilentlyContinue }}",
        "  exit 0",
        "} catch {",
        "  Write-UpLog ('update failed: ' + $_)",
        f"  Remove-Item -LiteralPath (Join-Path $DST {ps(UPDATE_EXE)}) -Force -ErrorAction SilentlyContinue",
        f"  Remove-Item -LiteralPath (Join-Path $DST {ps('_internal')}) -Recurse -Force -ErrorAction SilentlyContinue",
        f"  Restore-From-Backup {ps(UPDATE_EXE)}",
        f"  Restore-From-Backup {ps('_internal')}",
        "  Write-UpLog 'restart old app'",
        f"  Start-Process -FilePath (Join-Path $DST {ps(UPDATE_EXE)}) -WorkingDirectory $DST -ErrorAction SilentlyContinue",
        "  exit 1",
        "}",
        "",
    ]
    # Windows PowerShell 5.1 默认按 ANSI 读无 BOM 脚本，中文安装路径会乱码；
    # 用 UTF-8 BOM 写入，保证 "打包版" 这种路径能正确解析。
    script.write_bytes(b"\xef\xbb\xbf" + ("\r\n".join(lines)).encode("utf-8"))
    return str(script)


def cleanup_update_leftovers(root=None, max_age_hours=24):
    """清理 %TEMP% 里过期的更新临时文件（下载包/助手脚本/日志/解压目录）。

    只删自己命名规则、且超过 max_age_hours 的项；刚下载/刚取消的更新包不会被误删。
    返回删除数量。
    """
    base = Path(root or tempfile.gettempdir())
    cutoff = time.time() - max_age_hours * 3600
    patterns = ("vf_update_*.zip", "vf_update_*.log", "vf_update_*.ps1", "vf_update_*.bat")
    removed = 0
    try:
        for item in base.iterdir():
            if not item.is_file():
                continue
            if not any(fnmatch.fnmatch(item.name, pattern) for pattern in patterns):
                continue
            if item.stat().st_mtime >= cutoff:
                continue
            item.unlink()
            removed += 1
        for item in base.glob("vf_update_stage_*"):
            if item.is_dir() and item.stat().st_mtime < cutoff:
                shutil.rmtree(item, ignore_errors=True)
                removed += 1
    except OSError:
        pass
    return removed


def launch_update_helper(helper_path):
    """用隐藏窗口的 PowerShell 启动更新助手，随后当前程序退出。"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-File", str(helper_path)],
        cwd=str(Path(helper_path).parent),
        creationflags=creationflags,
        close_fds=True,
    )


def update_message(result):
    """拼提示文案（抽出来便于测试断言）。"""
    if result.error:
        return ""
    return (f"发现新版本 {result.remote_version}（当前版本 {result.current_version}）。\n\n"
            f"是否打开下载页面？\n{result.download_url}")


def notify_update(parent, result):
    """有新版本时询问是否打开下载页面；返回 True 表示打开了浏览器。"""
    if not result.has_update or not result.download_url:
        return False
    message = update_message(result)
    if not message:
        return False
    answer = QMessageBox.question(
        parent, "发现新版本", message,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    )
    if answer != QMessageBox.StandardButton.Yes:
        return False
    QDesktopServices.openUrl(QUrl(result.download_url))
    return True


def report_check_failure(parent, result):
    """手动检查失败时的提示（自动检查不弹，只在日志里留一句）。"""
    QMessageBox.information(parent, "检查更新失败",
                            f"{result.error}\n\n"
                            "如果本机访问 GitHub 需要代理，可点主界面底部状态栏的「设置」填写代理地址"
                            "（留空=自动探测环境变量 / Windows 系统代理 / 直连），保存后再试。")
