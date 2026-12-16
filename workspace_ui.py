"""Shared editor tools for the list and blueprint windows."""
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QSize, QTimer, QEventLoop
from PySide6.QtGui import QShortcut, QKeySequence, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLineEdit,
    QListWidget, QListWidgetItem, QLabel, QMessageBox, QWidget, QCheckBox,
    QStyle, QToolButton, QFileDialog, QScrollArea, QRubberBand, QInputDialog,
    QAbstractItemView,
)
import config
import recognition_debug
from core import template_match as tm


def fit_desktop(window):
    screen = window.screen()
    if screen:
        space = screen.availableGeometry().size() - QSize(24, 50)
        if space.width() < 980:
            return
        window.setMinimumSize(window.minimumSize().boundedTo(space))
        window.resize(window.size().boundedTo(space))


def button(row, title, slot):
    btn = QPushButton(title)
    btn.clicked.connect(lambda: slot())
    row.addWidget(btn)
    return btn


def shortcut(owner, key, slot):
    action = QShortcut(QKeySequence(key), owner)
    action.activated.connect(slot)
    if key == "Home":
        action.setContext(Qt.WidgetWithChildrenShortcut)


def section(layout, title):
    toggle = QToolButton()
    toggle.setText(title)
    toggle.setIconSize(QSize(12, 12))
    toggle.setCursor(Qt.PointingHandCursor)
    toggle.setStyleSheet(
        "QToolButton { min-height: 0; padding: 0; border: none; "
        "background: transparent; font-weight: bold; }"
        "QToolButton:hover, QToolButton:focus { color: palette(link); }"
    )
    toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    toggle.setCheckable(True)
    layout.addWidget(toggle)
    start = layout.count()

    def expand(checked):
        toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        for i in range(start, layout.count()):
            row = layout.itemAt(i).layout()
            if row is None:
                break
            for j in range(row.count()):
                widget = row.itemAt(j).widget()
                if widget is not None:
                    widget.setVisible(checked)

    toggle.toggled.connect(expand)
    toggle.setChecked(True)
    return layout


def root(editor):
    return editor if hasattr(editor, "mode_combo") else editor.parent() or editor


def busy(editor):
    thread = getattr(root(editor), "worker_thread", None)
    return bool(thread and thread.isRunning())


def draft(editor):
    import main
    task = deepcopy(editor._capture_current_task())
    if not task or task.get("type", "normal") not in ("normal", "advanced", "click_until_gone"):
        raise ValueError("请选中一个识别步骤。")
    if task.get("type") == "click_until_gone":
        task["templates"] = main.normalize_template_names(editor.click_until_template_edit.text())
        task["ocr_enabled"] = False
    else:
        editor._apply_common_editor_fields(task)
        if not task["ocr_enabled"] and not editor.template_edit.text().strip():
            raise ValueError("请先绑定模板。")
        if task["ocr_enabled"] and not task["ocr_text"]:
            raise ValueError("请输入要识别的文字。")
    return task


def probe(task, frame):
    """No task execution, callbacks, or persistent position writes."""
    import main
    text = task.get("ocr_enabled")
    threshold = task.get("ocr_min_confidence", 0) if text else main.get_task_threshold(task)
    with recognition_debug.measure("OCR" if text else "模板") as details, tm.preview_only():
        if text:
            name, center, score = main._recognize_text_step(task, frame)
            name = name or task["ocr_text"]
        else:
            names = main.normalize_template_names(task.get("templates") if task.get("type") in
                                                  ("advanced", "click_until_gone") else task.get("template"))
            if not names or not any(n in main.templates for n in names):
                raise ValueError("未找到绑定的模板，请检查模板名称。")
            results = main.match_task_templates(task, frame, names)
            name, center, score = main.find_match_by_strategy(results, names, main.get_task_match_strategy(task))
            if center is None and results:
                name, (_, score) = max(results.items(), key=lambda pair: pair[1][1])
    if score is not None and score >= 0 and (not text or center is not None):
        details["score"] = score
    if center is None:
        details["reason"] = ("请检查文字与识别区域" if text else
                             "请检查阈值、模板颜色和识别区域")
    return dict(frame=frame, template=name, center=center, hit=center is not None,
                confidence=score if center is not None else 0, threshold=threshold,
                task="测试 · " + str(task.get("description", "")), details=details)


def test_step(editor):
    import main
    from recognition_debug_window import RecognitionDebugWindow
    if busy(editor) or getattr(editor, "_testing", False):
        return
    host = root(editor)
    title = host.window_combo.currentText().strip() if hasattr(host, "window_combo") else ""
    try:
        task = draft(editor)
        if title and not host._target_window_exists(title):
            raise ValueError("目标窗口已关闭，请重新选择。")
    except ValueError as exc:
        QMessageBox.information(editor, "测试识别", str(exc))
        return
    editor._testing = True
    previous = config.TARGET_WINDOW_TITLE, config.USE_WINDOW_MODE
    visible = [w for w in QApplication.topLevelWidgets() if w.isVisible() and not w.isMinimized()
               and w.windowType() in (Qt.Window, Qt.Dialog, Qt.Tool)]
    try:
        for w in visible:
            w.hide()
        loop = QEventLoop()
        QTimer.singleShot(220, loop.quit)
        loop.exec(QEventLoop.ExcludeUserInputEvents)
        config.TARGET_WINDOW_TITLE, config.USE_WINDOW_MODE = title or None, bool(title)
        frame = main.capture_screen()
        result = probe(task, frame)
    except Exception as exc:
        result = str(exc)
    finally:
        config.TARGET_WINDOW_TITLE, config.USE_WINDOW_MODE = previous
        for w in visible:
            w.show()
        editor._testing = False
        editor.activateWindow()
    if isinstance(result, str):
        QMessageBox.warning(editor, "测试失败", result)
        return
    panel = getattr(editor, "_test_panel", None)
    if panel is None:
        panel = RecognitionDebugWindow(editor, preview=True)
        panel.setAttribute(Qt.WA_QuitOnClose, False)
        editor._test_panel = panel
        panel.setWindowTitle("测试识别 · 不执行动作")
        panel.resize(950, 700)
        panel.pause_checkbox.setChecked(True)
        for widget in (panel.pause_checkbox, panel.refresh_button, panel.clear_button):
            widget.hide()
        retest = button(panel.preview_actions, "重新测试当前编辑值   F6", lambda: test_step(editor))
        retest.setMinimumWidth(220)
        retest.setStyleSheet("QPushButton:enabled {background:#1d4ed8;color:white;border-color:#1d4ed8;} QPushButton:hover {background:#1e40af;}")
        retest.setDefault(True)
        shortcut(panel, "F6", lambda: test_step(editor))
    import time
    result.update(timestamp=time.time(), elapsed=result["details"]["ms"] / 1000)
    panel.show()
    panel._render(result)
    panel.raise_()


def locate(owner, index):
    if hasattr(owner, "view"):
        node = owner._node_items.get(index)
        if node is None or not node.isVisible():
            QMessageBox.information(owner, "定位", "节点不在当前视图，请展开分组或返回根层。")
            return
        owner.view.scene().clearSelection()
        node.setSelected(True)
        owner.view.centerOn(node)
    else:
        item = owner._find_task_item(index)
        if item:
            owner.task_list.setCurrentItem(item)
            owner.task_list.scrollToItem(item)


def palette(owner, commands=False):
    if busy(owner):
        return
    dialog = QDialog(owner)
    dialog.setWindowTitle("快速操作" if commands else "定位步骤")
    dialog.resize(540, 420)
    layout = QVBoxLayout(dialog)
    query = QLineEdit()
    query.setPlaceholderText("输入名称、序号、模板或文字，回车定位")
    query.setClearButtonEnabled(True)
    layout.addWidget(query)
    rows = QListWidget()
    layout.addWidget(rows)
    choices = []
    if commands:
        choices.extend([("测试识别    F6", lambda: test_step(owner)),
                        ("模板资源库", lambda: library(owner)), ("新增步骤", owner.add_task)])
        for label, method in (("打开蓝图", "open_blueprint"), ("识别调试", "open_recognition_debug"),
                              ("设置", "open_settings_dialog"), ("自动排列", "auto_arrange")):
            if hasattr(owner, method):
                choices.append((label, getattr(owner, method)))
    for i, task in enumerate(owner._capture_task_list()):
        label = f"{i+1:02d}   {task.get('description') or task.get('type', '')}    "
        label += str(task.get("ocr_text") if task.get("ocr_enabled") else
                     task.get("templates") or task.get("template") or "")
        choices.append((label, lambda i=i: locate(owner, i)))
    rows.addItems([label for label, _ in choices])

    def filter_rows(value):
        first = -1
        for i, (label, _) in enumerate(choices):
            match = value.casefold() in label.casefold()
            rows.item(i).setHidden(not match)
            if first < 0 and match:
                first = i
        rows.setCurrentRow(first)

    filter_rows("")
    query.textChanged.connect(filter_rows)
    query.returnPressed.connect(dialog.accept)
    rows.itemActivated.connect(dialog.accept)
    if dialog.exec() and rows.currentRow() >= 0 and not rows.currentItem().isHidden():
        choices[rows.currentRow()][1]()


def install_search(owner, row):
    button(row, "查找  Ctrl+F", lambda: palette(owner))
    button(row, "命令  Ctrl+K", lambda: palette(owner, True))
    shortcut(owner, "Ctrl+F", lambda: palette(owner))
    shortcut(owner, "Ctrl+K", lambda: palette(owner, True))
    if hasattr(owner, "view"):
        def fit():
            rect = owner.view.scene().itemsBoundingRect()
            if not rect.isEmpty():
                owner.view.fitInView(rect.adjusted(-30, -30, 30, 30), Qt.KeepAspectRatio)
                owner.view.zoom_changed.emit(owner.view.transform().m11())
        button(row, "全览", fit)
        owner.follow_check = QCheckBox("跟随执行")
        row.addWidget(owner.follow_check)
        overview = QCheckBox("小地图")
        row.addWidget(overview)
        from PySide6.QtWidgets import QGraphicsView
        mini = QGraphicsView(owner.view.scene(), owner.view.viewport())
        mini.setFixedSize(180, 115)
        mini.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        mini.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        mini.setInteractive(False)
        mini.setFocusPolicy(Qt.NoFocus)
        mini.hide()

        def update_map():
            if not overview.isChecked() or not owner.isVisible():
                return
            mini.move(max(0, owner.view.viewport().width()-192), 10)
            bounds = owner.view.scene().itemsBoundingRect()
            if not bounds.isEmpty():
                mini.fitInView(bounds, Qt.KeepAspectRatio)

        def jump(event):
            owner.view.centerOn(mini.mapToScene(event.position().toPoint()))

        mini.mousePressEvent = jump
        timer = QTimer(mini)
        timer.timeout.connect(update_map)

        def display_map(on):
            mini.setVisible(on)
            if on:
                update_map()
                timer.start(600)
            else:
                timer.stop()

        overview.toggled.connect(display_map)
        shortcut(owner.view, "Home", fit)
    else:
        owner.detailed = QCheckBox("详情")
        owner.detailed.toggled.connect(lambda: toggle_details(owner))
        row.addWidget(owner.detailed)
        owner.float_option = QCheckBox("悬浮控制")
        owner.float_option.setToolTip("运行时置顶显示，可能遮挡识别目标。请移到识别区域外。")
        row.addWidget(owner.float_option)
    row.addStretch()


def install_probe(editor, grid):
    btn = QPushButton("测试识别   F6")
    btn.setIcon(editor.style().standardIcon(QStyle.SP_FileDialogContentsView))
    btn.setToolTip("读取当前编辑值并截图，不点击、不发送按键、不执行后续步骤")
    btn.clicked.connect(lambda: test_step(editor))
    btn.setShortcut("F6")
    btn.setStyleSheet("QPushButton:enabled {background:#1d4ed8;color:white;border-color:#1d4ed8;} QPushButton:hover {background:#1e40af;}")
    grid.addWidget(btn, 2, 0)
    assets = QPushButton("模板资源库")
    assets.clicked.connect(lambda: library(editor))
    grid.addWidget(assets, 2, 1)


def floating(owner, running):
    bar = getattr(owner, "_float_bar", None)
    if bar:
        bar.hide()
    if not running or not owner.float_option.isChecked():
        return
    if not bar:
        bar = QWidget(None, Qt.Tool | Qt.WindowStaysOnTopHint)
        owner._float_bar = bar
        bar.setWindowTitle("VisionFlow · 运行控制")
        bar.setAttribute(Qt.WA_ShowWithoutActivating)
        row = QHBoxLayout(bar)
        bar.clock = QLabel()
        row.addWidget(bar.clock)
        bar.info = QLabel()
        bar.info.setMaximumWidth(270)
        row.addWidget(bar.info)
        button(row, "暂停 / 继续", owner.toggle_pause)
        button(row, "停止", owner.stop_script)
        button(row, "收起", bar.hide)
        owner.destroyed.connect(bar.close)
    bar.info.setText("准备执行")
    bar.show()


def references(host):
    import main
    from template_assets import FIELDS
    result = {}
    modes = dict(getattr(host, "mode_tasks", {}))
    if hasattr(host, "mode_combo"):
        modes[host.mode_combo.currentText()] = host._capture_task_list()
    def collect(data, label):
        if isinstance(data, dict):
            if data.get('type') == 'event' and not data.get('event_template') and data.get('key'):
                for name in main.normalize_template_names(data['key']):
                    result.setdefault(name, set()).add(label)
            for key, value in data.items():
                if key in FIELDS:
                    for name in main.normalize_template_names(value):
                        result.setdefault(name, set()).add(label)
                else:
                    collect(value, label)
        elif isinstance(data, (list, tuple)):
            for i, value in enumerate(data):
                description = value.get('description', '') if isinstance(value, dict) else ''
                collect(value, f"{label} · {i+1} {description}")
    for mode, tasks in modes.items():
        collect(tasks, mode)
    for label, attr in (("兜底步骤", "mode_fallback_steps"), ("片段库", "snippets")):
        collect(getattr(host, attr, {}), label)
    blueprint = getattr(host, 'blueprint_window', None)
    if blueprint is not None:
        collect(blueprint.tasks, "已打开蓝图")
    for owner in (host, blueprint):
        if owner is None:
            continue
        for attr in ('template_edit', 'next_template_edit', 'click_until_template_edit'):
            widget = getattr(owner, attr, None)
            if isinstance(widget, QLineEdit):
                collect({'template': widget.text()}, "当前编辑字段")
        for key, widget in getattr(owner, 'special_edits', {}).items():
            if key in FIELDS and isinstance(widget, QLineEdit):
                collect({key: widget.text()}, "当前编辑字段")
    return result


def rename_library_template(editor, old, new):
    """Update stored references, open editors, histories and clipboards together."""
    import tasks
    from template_assets import rename_template, replace_names, FIELDS
    host = root(editor)
    owners = [host]
    blueprint = getattr(host, 'blueprint_window', None)
    if blueprint is not None:
        owners.append(blueprint)
    containers = [tasks.TASKS, tasks.USER_PRESETS, tasks.SNIPPETS, tasks.FALLBACK_STEPS, tasks.TASK_PRESETS]
    for owner in owners:
        for attr in ('mode_tasks', 'mode_fallback_steps', 'snippets', 'blueprint_graphs',
                     'tasks', 'history', 'redo_history', 'clipboard', 'task_clipboard'):
            containers.append(getattr(owner, attr, None))
    # Save all files as a unit from the caller's perspective, restoring bytes on failure.
    files = [Path(tasks.TASKS_FILE), Path(tasks.PRESETS_FILE), Path(tasks.BLUEPRINT_GRAPH_FILE)]
    original = {path: path.read_bytes() if path.exists() else None for path in files}
    def persist():
        try:
            mode = host.mode_combo.currentText() or 'custom'
            host.mode_tasks[mode] = deepcopy(tasks.TASKS)
            tasks.save_tasks(host.mode_tasks.get('custom', tasks.TASKS))
            host._save_presets()
            tasks.save_blueprint_graphs(host.blueprint_graphs)
        except Exception:
            for path, content in original.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            raise
    rename_template(config.ICON_DIR, old, new, containers, persist)
    import main
    main.reload_templates()
    from PySide6.QtCore import QSignalBlocker
    for owner in owners:
        edits = [getattr(owner, attr, None) for attr in
                 ('template_edit', 'next_template_edit', 'click_until_template_edit')]
        edits.extend(widget for key, widget in getattr(owner, 'special_edits', {}).items() if key in FIELDS)
        for widget in edits:
            if isinstance(widget, QLineEdit):
                with QSignalBlocker(widget):
                    widget.setText(replace_names(widget.text(), old, new))
        if hasattr(owner, '_update_template_preview'):
            owner._update_template_preview(owner.template_edit.text())
    # Do not reload editors here, since they may contain unapplied edits.
    from PySide6.QtWidgets import QTreeWidgetItemIterator
    from PySide6.QtCore import QSignalBlocker
    with QSignalBlocker(host.task_list):
        iterator = QTreeWidgetItemIterator(host.task_list)
        while iterator.value():
            item = iterator.value()
            index = item.data(0, Qt.UserRole + 1)
            label = item.data(0, Qt.UserRole + 5)
            if label is not None and isinstance(index, int) and 0 <= index < len(tasks.TASKS):
                item.setText(0, label)
                describe_step(host, item, tasks.TASKS[index])
            iterator += 1
    host.task_list.viewport().update()
    if blueprint is not None:
        blueprint.scene.update()



def toggle_details(owner):
    from PySide6.QtCore import QSignalBlocker
    from PySide6.QtWidgets import QTreeWidgetItemIterator
    with QSignalBlocker(owner.task_list):
        it = QTreeWidgetItemIterator(owner.task_list)
        while it.value():
            item = it.value()
            label = item.data(0, Qt.UserRole + 5)
            if label is not None:
                suffix = item.toolTip(0) if owner.detailed.isChecked() else ""
                item.setText(0, label + ("\n      " + suffix if suffix else ""))
            it += 1


def describe_step(owner, item, task):
    import main
    fields = []
    if task.get("ocr_enabled"):
        fields.append(str(task.get("ocr_text", "")))
    elif task.get("template"):
        fields.extend([str(task["template"]), f"阈值 {main.get_task_threshold(task):.2f}"])
    for key, label in (("timeout", "超时"), ("after_wait", "等待"), ("key", "按键"),
                       ("duration", "时长"), ("retry_count", "重试")):
        if task.get(key):
            fields.append(f"{label} {task[key]}")
    summary = "  ·  ".join(fields)
    item.setData(0, Qt.UserRole + 5, item.text(0))
    item.setToolTip(0, summary)
    if getattr(owner, "detailed", None) and owner.detailed.isChecked() and summary:
        item.setText(0, item.text(0) + "\n      " + summary)


def open_failure(owner):
    if busy(owner):
        owner.open_recognition_debug()
        return
    for index, task in enumerate(owner._capture_task_list()):
        if str(task.get("id")) == owner.failure_link.property("task_id"):
            locate(owner, index)
            return
    QMessageBox.information(owner, "定位失败步骤", "当前预设中找不到该步骤。")


class Selection(QLabel):
    def __init__(self, image):
        super().__init__()
        self.band = QRubberBand(QRubberBand.Rectangle, self)
        self.origin = None
        self.update_image(image)

    def update_image(self, image):
        self.image = image
        self.band.hide()
        self.zoom = max(1, min(6, 700 // image.width(), 440 // image.height()))
        self.setFixedSize(image.size() * self.zoom)
        self.setPixmap(image.scaled(self.size()))

    def mousePressEvent(self, event):
        self.origin = event.position().toPoint()
        self.band.setGeometry(self.origin.x(), self.origin.y(), 1, 1)
        self.band.show()

    def mouseMoveEvent(self, event):
        from PySide6.QtCore import QRect
        if self.origin is not None:
            self.band.setGeometry(QRect(self.origin, event.position().toPoint()).normalized().intersected(self.rect()))

    def mouseReleaseEvent(self, event):
        self.mouseMoveEvent(event)
        self.origin = None

    def apply_selection(self, mask):
        from PySide6.QtGui import QPainter
        from PySide6.QtCore import QRect
        if self.band.isHidden():
            return
        r = self.band.geometry()
        area = QRect(r.left() // self.zoom, r.top() // self.zoom,
                     r.right() // self.zoom - r.left() // self.zoom + 1,
                     r.bottom() // self.zoom - r.top() // self.zoom + 1)
        if area.isEmpty():
            return
        if mask:
            from PySide6.QtGui import QImage
            image = self.image.toImage().convertToFormat(QImage.Format_RGBA8888)
            painter = QPainter(image)
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
            painter.fillRect(area, Qt.transparent)
            painter.end()
            self.update_image(QPixmap.fromImage(image))
        else:
            self.update_image(self.image.copy(area))


def edit_asset(dialog, path):
    image = QPixmap(str(path))
    if image.isNull():
        QMessageBox.warning(dialog, "模板", "无法读取图片。")
        return
    win = QDialog(dialog)
    win.setWindowTitle("编辑副本")
    win.resize(760, 530)
    layout = QVBoxLayout(win)
    layout.addWidget(QLabel("拖动选区后裁剪或遮罩。遮罩内的内容将被忽略。原图保留。"))
    canvas = Selection(image)
    scroll = QScrollArea()
    scroll.setAlignment(Qt.AlignCenter)
    scroll.setWidget(canvas)
    layout.addWidget(scroll)
    row = QHBoxLayout()
    layout.addLayout(row)
    button(row, "裁剪", lambda: canvas.apply_selection(False))
    button(row, "遮罩", lambda: canvas.apply_selection(True))
    button(row, "还原", lambda: canvas.update_image(image))
    button(row, "保存副本", win.accept)
    button(row, "取消", win.reject)
    if win.exec():
        from PySide6.QtGui import QImage
        import numpy as np
        rgba = canvas.image.toImage().convertToFormat(QImage.Format_RGBA8888)
        pixels = np.frombuffer(rgba.constBits(), np.uint8).reshape(rgba.height(), rgba.width(), 4)
        if min(rgba.width(), rgba.height()) < 3 or (pixels[:, :, 3] > 8).sum() < 9:
            QMessageBox.warning(dialog, "模板", "请保留至少 3×3 像素的有效内容。")
            return
        prefix = "masked_" if (pixels[:, :, 3] <= 8).any() else "edited_"
        name = prefix + uuid4().hex[:12]
        if canvas.image.save(str(Path(config.ICON_DIR) / (name + ".png")), "PNG"):
            return name
        QMessageBox.warning(dialog, "模板", "保存失败，请检查模板目录。")


def library(editor):
    import main
    if busy(editor):
        return
    win = QDialog(editor)
    win.setWindowTitle("模板资源库")
    win.resize(820, 560)
    layout = QVBoxLayout(win)
    query = QLineEdit()
    query.setPlaceholderText("搜索模板名、预设或引用步骤")
    query.setClearButtonEnabled(True)
    layout.addWidget(query)
    rows = QListWidget()
    rows.setSelectionMode(QAbstractItemView.ExtendedSelection)
    rows.setIconSize(QSize(100, 52))
    layout.addWidget(rows)
    refs = references(root(editor))
    info = QLabel("支持 Ctrl / Shift 多选。删除前会提示引用，确认后永久删除图片文件。")
    info.setWordWrap(True)
    layout.addWidget(info)
    row = QHBoxLayout()
    layout.addLayout(row)
    unused = QCheckBox("无引用")
    row.addWidget(unused)

    def filter_items():
        for i in range(rows.count()):
            item = rows.item(i)
            item.setHidden((unused.isChecked() and bool(refs.get(item.data(Qt.UserRole)))) or
                           query.text().casefold() not in (item.text()+item.toolTip()).casefold())

    def populate(selected=None):
        from collections import Counter
        refs.clear()
        refs.update(references(root(editor)))
        rows.clear()
        signatures = {name: tm._template_signature(tpl) for name, tpl in main.templates.items()}
        counts = Counter(signatures.values())
        for name in sorted(main.templates):
            h, w = main.templates[name].shape[:2]
            targets = refs.get(name, set())
            duplicate = "   有重复图" if counts[signatures[name]] > 1 else ""
            item = QListWidgetItem(QIcon(str(Path(config.ICON_DIR)/(name+".png"))),
                                   f"{name}    {w} × {h}    引用 {len(targets)}{duplicate}")
            item.setData(Qt.UserRole, name)
            item.setToolTip("\n".join(sorted(targets)) or "无引用")
            rows.addItem(item)
            if name == selected:
                rows.setCurrentItem(item)
        filter_items()

    def selected():
        items = [item for item in rows.selectedItems() if not item.isHidden()]
        return items[0].data(Qt.UserRole) if len(items) == 1 else None

    def rename():
        if busy(editor) or not selected():
            return
        old = selected()
        new, accepted = QInputDialog.getText(win, "重命名模板", "新模板名称（不含 .png）", text=old)
        if not accepted or new == old:
            return
        try:
            rename_library_template(editor, old, new)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(win, "重命名失败", str(exc))
            return
        query.clear()
        unused.setChecked(False)
        populate(new)

    def delete():
        if busy(editor):
            return
        names = [item.data(Qt.UserRole) for item in rows.selectedItems() if not item.isHidden()]
        if not names:
            return
        current_refs = references(root(editor))
        affected = [name for name in names if current_refs.get(name)]
        text = f"确定删除选中的 {len(names)} 个模板？\n\n" + "、".join(names[:20])
        if len(names) > 20:
            text += " 等"
        if affected:
            text += "\n\n以下模板仍被引用，删除后相关步骤可能识别失败。步骤引用不会被清除。\n"
            text += "\n".join(f"{name} — " + "、".join(sorted(current_refs[name])[:5]) for name in affected[:10])
        text += "\n\n确认后将永久删除图片文件，无法撤销。"
        if QMessageBox.question(win, "删除模板", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        from template_assets import delete_templates
        try:
            delete_templates(config.ICON_DIR, names)
        except (OSError, ValueError) as exc:
            main.reload_templates()
            populate()
            QMessageBox.warning(win, "删除失败", str(exc))
            return
        main.reload_templates()
        populate()

    def edit():
        if selected():
            name = edit_asset(win, Path(config.ICON_DIR)/(selected()+".png"))
            if name:
                main.reload_templates()
                query.clear()
                unused.setChecked(False)
                populate(name)

    def load():
        if busy(editor):
            return
        paths, _ = QFileDialog.getOpenFileNames(win, "导入模板", "",
            "图片与 ZIP 压缩包 (*.png *.jpg *.jpeg *.bmp *.webp *.zip);;图片 (*.png *.jpg *.jpeg *.bmp *.webp);;ZIP 压缩包 (*.zip)")
        if not paths:
            return
        from template_assets import import_templates
        try:
            imported, failures = import_templates(config.ICON_DIR, paths)
        except OSError as exc:
            QMessageBox.warning(win, "导入失败", str(exc))
            return
        main.reload_templates()
        query.clear()
        unused.setChecked(False)
        populate(imported[-1] if imported else None)
        if failures:
            QMessageBox.warning(win, "导入结果", f"成功导入 {len(imported)} 张图片。\n\n" + "\n".join(failures[:30]))

    def export():
        names = [item.data(Qt.UserRole) for item in rows.selectedItems() if not item.isHidden()]
        if names:
            filters = "ZIP 压缩包 (*.zip)" + (";;PNG 图片 (*.png)" if len(names) == 1 else "")
            dest, file_filter = QFileDialog.getSaveFileName(win, "导出模板", (names[0] if len(names) == 1 else "模板资源")+".zip", filters)
            if dest:
                import shutil
                try:
                    if file_filter.startswith('PNG'):
                        if not dest.lower().endswith('.png'):
                            dest += '.png'
                        shutil.copyfile(Path(config.ICON_DIR)/(names[0]+".png"), dest)
                    else:
                        from template_assets import export_templates
                        if not dest.lower().endswith('.zip'):
                            dest += '.zip'
                        export_templates(config.ICON_DIR, names, dest)
                except (OSError, ValueError) as exc:
                    QMessageBox.warning(win, "导出失败", str(exc))

    query.textChanged.connect(filter_items)
    unused.toggled.connect(filter_items)
    rows.currentItemChanged.connect(lambda item, old: info.setText(item.toolTip()[:200] if item else ""))
    rows.itemDoubleClicked.connect(win.accept)
    button(row, "导入", load)
    export_button = button(row, "导出", export)
    edit_button = button(row, "编辑副本", edit)
    rename_button = button(row, "重命名", rename)
    delete_button = button(row, "删除所选", delete)
    bind_button = button(row, "替换当前绑定", win.accept)
    def update_selection():
        count = sum(not item.isHidden() for item in rows.selectedItems())
        rename_button.setEnabled(count == 1)
        export_button.setEnabled(count > 0)
        edit_button.setEnabled(count == 1)
        bind_button.setEnabled(count == 1)
        delete_button.setEnabled(count > 0)
        delete_button.setText(f"删除所选（{count}）" if count else "删除所选")
    rows.itemSelectionChanged.connect(update_selection)
    query.textChanged.connect(update_selection)
    unused.toggled.connect(update_selection)
    populate()
    update_selection()
    if win.exec() and selected() and editor._capture_current_task() and editor._capture_current_task().get("type", "normal") in ("normal", "advanced", "click_until_gone"):
        editor._set_template_binding_widgets([selected()])
        editor._capture_mark_editor_dirty()
