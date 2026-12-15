from datetime import datetime
import os
import re
import base64
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal, QObject, QTimer
from PySide6.QtGui import QImage, QPixmap, QWheelEvent, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget,
    QLineEdit, QTableWidget, QTableWidgetItem, QHeaderView, QGroupBox, QScrollArea, QSpinBox)

import config
import paths
import main
from recorder import Recorder, Session, VK_ESCAPE, VK_F8, VK_F9, VK_PAUSE

class Signals(QObject):
    event = Signal(object)
    stopped = Signal(str)
    warning = Signal(str)

class ZoomSelection(QWidget):
    """Full-resolution image canvas with wheel zoom, pan, and optional selection."""
    selected = Signal(tuple)
    def __init__(self,pixmap,parent=None,scroll=None,select_mode=False):
        super().__init__(parent)
        self.pixmap=pixmap;self.scale=1.0;self.origin=None;self.current=None
        self.pan_origin=None;self.scroll=scroll;self.select_mode=select_mode;self.setMouseTracking(True)
        self.setMinimumSize(1,1)
    def sizeHint(self):
        return self.pixmap.size()
    def paintEvent(self,event):
        painter=QPainter(self)
        painter.scale(self.scale,self.scale)
        painter.drawPixmap(0,0,self.pixmap)
        painter.scale(1/self.scale,1/self.scale)
        painter.setPen(QPen(Qt.red,2))
        if self.origin is not None and self.current is not None:
            x1,y1=self.origin;x2,y2=self.current
            painter.drawRect(round(min(x1,x2)*self.scale),round(min(y1,y2)*self.scale),
                             max(1,round(abs(x2-x1)*self.scale)),max(1,round(abs(y2-y1)*self.scale)))
    def _point(self,pos):return (pos.x()/self.scale,pos.y()/self.scale)
    def wheelEvent(self,event):
        self.scale=max(.1,min(5.0,self.scale*(1.2 if event.angleDelta().y()>0 else 1/1.2)))
        self.resize(round(self.pixmap.width()*self.scale),round(self.pixmap.height()*self.scale));self.update()
    def mousePressEvent(self,event):
        if event.button()==Qt.MiddleButton or (event.button()==Qt.LeftButton and not self.select_mode):
            self.pan_origin=event.globalPosition().toPoint()
        elif event.button()==Qt.LeftButton:
            self.origin=self._point(event.position().toPoint());self.current=self.origin;self.update()
    def mouseMoveEvent(self,event):
        if self.pan_origin is not None:
            delta=event.globalPosition().toPoint()-self.pan_origin;self.pan_origin=event.globalPosition().toPoint()
            if self.scroll:
                bar=self.scroll.horizontalScrollBar();bar.setValue(bar.value()-delta.x())
                bar=self.scroll.verticalScrollBar();bar.setValue(bar.value()-delta.y())
        elif self.origin is not None and event.buttons() & Qt.LeftButton:self.current=self._point(event.position().toPoint());self.update()
    def mouseReleaseEvent(self,event):
        if self.pan_origin is not None:
            self.pan_origin=None
            return
        if event.button()!=Qt.LeftButton:return
        if self.origin is None:return
        self.current=self._point(event.position())
        rect=self.selected_rect()
        self.origin=self.current=None
        self.update()
        self.selected.emit(rect)
    def selected_rect(self):
        if self.origin is None or self.current is None:return None
        x1,y1=self.origin;x2,y2=self.current
        return (max(0,int(min(x1,x2))),max(0,int(min(y1,y2))),
                min(self.pixmap.width(),int(max(x1,x2))),min(self.pixmap.height(),int(max(y1,y2))))

class Review(QDialog):
    def __init__(self, parent, session, window_title=""):
        super().__init__(parent)
        self.session=session
        self.window_title=window_title
        self.setWindowTitle("整理录制 · 可从点击画面裁剪稳定识别图")
        self.resize(1140,760)
        root=QVBoxLayout(self)
        bar=QHBoxLayout();root.addLayout(bar)
        self.status=QLabel(f"共录到 {len(session.events)} 项。按键内容已做隐藏处理，画面只保留在当前整理窗口。")
        bar.addWidget(self.status,1)
        button=QPushButton("保存录制文件");button.clicked.connect(self.save_json);bar.addWidget(button)
        body=QHBoxLayout();root.addLayout(body,1)
        self.items=QListWidget();self.items.setMinimumWidth(290);body.addWidget(self.items)
        panel=QVBoxLayout();body.addLayout(panel,1)
        self.which=QComboBox();self.which.addItems(["点击前","点击后","差异","识别模板"]);panel.addWidget(self.which)
        self.preview_scroll=QScrollArea();self.preview_scroll.setWidgetResizable(False)
        self.preview_scroll.setAlignment(Qt.AlignCenter)
        self.image=ZoomSelection(QPixmap(1,1),scroll=self.preview_scroll)
        self.image.setStyleSheet("background:#101820;color:white")
        self.preview_scroll.setWidget(self.image)
        panel.addWidget(self.preview_scroll,1)
        self.info=QLabel();self.info.setWordWrap(True);panel.addWidget(self.info)
        self.mode=QComboBox()
        self.mode.addItems(["保留并生成识别点击","保留为固定坐标点击","保留为窗口聚焦","忽略此操作"])
        self.mode_label=QLabel("点击用途（识别图可手动裁剪；悬停态不稳定时选固定坐标）")
        panel.addWidget(self.mode_label);panel.addWidget(self.mode)
        self.step_type_label=QLabel("创建的步骤类型")
        panel.addWidget(self.step_type_label)
        self.step_type=QComboBox()
        self.step_type.addItem("普通识别点击", "normal")
        self.step_type.addItem("坐标点击", "mouse_click")
        self.step_type.addItem("持续点击直到图标消失", "click_until_gone")
        self.step_type.setToolTip("可在插入前为当前点击选择生成的步骤类型")
        panel.addWidget(self.step_type)
        self.crop_template=QPushButton("从当前画面框选识别图")
        self.crop_template.setToolTip("选中稳定且有辨识度的图标区域。点击前画面可能处于鼠标悬停状态，也可查看点击后画面。")
        self.crop_template.clicked.connect(self.choose_template_crop)
        panel.addWidget(self.crop_template)
        self.template_images={}
        self.template_sources={}
        self.items.currentRowChanged.connect(self.show_row)
        self.which.currentIndexChanged.connect(self.change_view)
        self.items.currentRowChanged.connect(self.load_mode)
        self.mode.currentIndexChanged.connect(self.save_mode)
        self.step_type.currentIndexChanged.connect(self.save_step_type)
        self.capture=QCheckBox("为手动裁剪的识别图创建模板文件");self.capture.setChecked(True);panel.addWidget(self.capture)
        self.mask=QCheckBox("按键文本导出时脱敏（可打印按键默认仅记录占位符）");self.mask.setChecked(True);panel.addWidget(self.mask)
        self.insert=QPushButton("插入已选操作为步骤");self.insert.clicked.connect(self.accept);root.addWidget(self.insert)
        self.apply_marks=QPushButton("全部保留");self.apply_marks.clicked.connect(lambda:self.mark_all("keep"));bar.addWidget(self.apply_marks)
        self.ignore_marks=QPushButton("全部忽略");self.ignore_marks.clicked.connect(lambda:self.mark_all("ignore"));bar.addWidget(self.ignore_marks)
        for i,e in enumerate(session.events):
            label={"click":"点击","drag":"拖动","key_down":"按键按下","key_up":"按键松开"}.get(e.kind,e.kind)
            key_label="可打印按键（内容隐藏）" if e.key=="<key>" else e.key
            row=QListWidgetItem(f"{i+1:03d} · {label} · {e.button or key_label}")
            row.setFlags(row.flags()|Qt.ItemIsUserCheckable|Qt.ItemIsSelectable|Qt.ItemIsEnabled)
            row.setCheckState(Qt.Checked if e.kind in ("click","drag","key_down") else Qt.Unchecked)
            if e.kind=="click":row.setData(Qt.UserRole+2,0)
            self.items.addItem(row)
        self.items.itemChanged.connect(self._update_selection_status)
        if session.events:self.items.setCurrentRow(0)
        self._update_selection_status()

    def _update_selection_status(self,*_args):
        selected=sum(1 for i,event in enumerate(self.session.events)
                     if event.kind in ("click","drag","key_down")
                     and self.items.item(i).checkState()==Qt.Checked
                     and not (event.kind=="click" and (self.items.item(i).data(Qt.UserRole+2) or 0)==3)
                     and event.key!="<key>")
        self.insert.setText(f"插入已选操作为步骤（{selected}）")
        self.insert.setEnabled(selected>0)

    def load_mode(self,index):
        if 0<=index<self.items.count():
            is_click=self.session.events[index].kind=="click"
            self.mode.setVisible(is_click);self.mode_label.setVisible(is_click)
            self.step_type.setVisible(is_click);self.step_type_label.setVisible(is_click)
            self.mode.blockSignals(True)
            stored=self.items.item(index).data(Qt.UserRole+2)
            self.mode.setCurrentIndex(stored if stored is not None else 1)
            step_type=self.items.item(index).data(Qt.UserRole+3) or "normal"
            self.step_type.setCurrentIndex(max(0,self.step_type.findData(step_type)))
            self.mode.blockSignals(False)

    def save_mode(self,index):
        row=self.items.currentRow()
        if row>=0:
            self.items.item(row).setData(Qt.UserRole+2,index)
            self._update_selection_status()

    def save_step_type(self,index):
        row=self.items.currentRow()
        if row>=0:
            self.items.item(row).setData(Qt.UserRole+3,self.step_type.itemData(index))

    def mark_all(self,state):
        for i in range(self.items.count()):
            item=self.items.item(i)
            if self.session.events[i].kind in ("click","drag","key_down"):
                item.setCheckState(Qt.Checked if state=="keep" else Qt.Unchecked)

    def show_row(self,index):
        if index<0:return
        self.which.blockSignals(True)
        self.which.setCurrentIndex(self.items.item(index).data(Qt.UserRole+4) or 0)
        self.which.blockSignals(False)
        self.image.scale=1.0
        self.render(index)
        self.preview_scroll.horizontalScrollBar().setValue(0)
        self.preview_scroll.verticalScrollBar().setValue(0)

    def change_view(self,view):
        item=self.items.currentItem()
        if item is not None:
            item.setData(Qt.UserRole+4,view)
            self.render(self.items.currentRow())

    def render(self,index):
        if not 0<=index<len(self.session.events):return
        e=self.session.events[index];which=self.which.currentIndex()
        is_click=e.kind=="click"
        self.crop_template.setVisible(is_click and which in (0,1,3))
        self.crop_template.setText("重新框选" if index in self.template_images else "从当前画面框选识别图")
        if which==3:
            selected=self.template_images.get(index)
            if selected:
                image=selected[0]
            else:
                image=e.before
        else:
            image=e.before if which in (0,2) else e.after
        if which==2 and e.before is not None and e.after is not None:
            a,b=e.before,e.after
            if a.shape==b.shape:image=cv2.absdiff(a,b)
        if image is None:
            self.info.setText("此事件没有截图")
            self.image.pixmap=QPixmap(1,1);self.image.resize(1,1);self.image.update()
            return
        marked=image.copy()
        if e.kind=="click" and which!=3:
            cv2.drawMarker(marked,(e.x,e.y),(0,0,255),cv2.MARKER_CROSS,24,2)
        pix=QPixmap.fromImage(QImage(marked.data,marked.shape[1],marked.shape[0],marked.strides[0],QImage.Format_BGR888).copy())
        self.image.pixmap=pix;self.image.resize(max(1,round(pix.width()*self.image.scale)),
                                                max(1,round(pix.height()*self.image.scale)))
        self.image.select_mode=False;self.image.origin=None;self.image.current=None;self.image.update()
        elapsed=max(0.0,e.timestamp-self.session.start)
        template_note=" · 红十字为点击点" if is_click else ""
        source_note=" · 当前识别图为手动选区" if which==3 and index in self.template_images else ""
        self.info.setText(f"{e.kind} · {e.button or e.key} · 坐标 ({e.x},{e.y}) · 持续 {e.duration:.2f}s · 录制后 {elapsed:.1f}s{template_note}{source_note}")

    def choose_template_crop(self):
        index=self.items.currentRow()
        if not 0<=index<len(self.session.events):return
        event=self.session.events[index]
        view=self.which.currentIndex()
        if view==3:
            view=self.template_sources.get(index,0)
        source=event.before if view==0 else event.after
        if source is None:
            QMessageBox.information(self,"无法裁剪","当前画面不可用，请换另一张截图查看。")
            return
        from PySide6.QtGui import QImage
        pixmap=QPixmap.fromImage(QImage(source.data,source.shape[1],source.shape[0],
                                         source.strides[0],QImage.Format_BGR888).copy())
        dialog=QDialog(self);dialog.setWindowTitle("框选稳定的识别图像")
        dialog.resize(1100,760)
        layout=QVBoxLayout(dialog)
        hint=QLabel("左键拖动框选，松开即应用。滚轮缩放，中键拖动画面，Esc 取消。")
        layout.addWidget(hint)
        scroll=QScrollArea();scroll.setWidgetResizable(False);scroll.setAlignment(Qt.AlignCenter)
        canvas=ZoomSelection(pixmap,scroll=scroll,select_mode=True)
        canvas.setCursor(Qt.CrossCursor)
        scroll.setWidget(canvas);layout.addWidget(scroll,1)
        selection=None
        def commit(rect):
            nonlocal selection
            left,top,right,bottom=rect
            if right-left<3 or bottom-top<3:
                hint.setText("选区太小，请重新框选至少 3×3 像素。Esc 取消。")
                return
            selection=rect
            dialog.accept()
        canvas.selected.connect(commit)
        accepted=dialog.exec()
        dialog.deleteLater()
        if not accepted or selection is None:return
        left,top,right,bottom=selection
        crop=source[top:bottom,left:right].copy()
        self.template_images[index]=(crop,(event.x-left,event.y-top))
        self.template_sources[index]=view
        self.items.item(index).setData(Qt.UserRole+2,0)
        self.mode.blockSignals(True);self.mode.setCurrentIndex(0);self.mode.blockSignals(False)
        self._update_selection_status()
        if self.step_type.currentData()=="mouse_click":self.step_type.setCurrentIndex(0)
        if self.which.currentIndex()==3:
            self.render(index)
        else:
            self.which.setCurrentIndex(3)

    def save_json(self):
        path,_=QFileDialog.getSaveFileName(self,"保存录制记录",str(Path(paths.data_dir())/"recording.json"),"JSON (*.json)")
        if not path:return
        import json
        payload=[]
        for e in self.session.events:
            text=e.key
            if self.mask.isChecked() and text:
                parts=text.split("+")
                text="+".join(part if part.lower() in ("ctrl","alt","shift","win") or len(part)>1
                               else "<hidden>" for part in parts)
            item={"type":e.kind,"time":e.timestamp-self.session.start,"x":e.x,"y":e.y,
                  "x2":e.x2,"y2":e.y2,"button":e.button,"key":text,"duration":e.duration}
            if e.kind=="click":
                for field,image in (("before_image",e.before),("after_image",e.after)):
                    if image is not None:
                        ok,encoded=cv2.imencode(".png",image)
                        if ok:item[field]=base64.b64encode(encoded).decode("ascii")
                item["crop_click_position"]=[e.crop_x,e.crop_y]
            payload.append(item)
        with open(path,"w",encoding="utf8") as f:
            json.dump({"rect":self.session.rect,"warnings":self.session.warnings,"events":payload},
                      f,ensure_ascii=False,indent=2)

    def build_tasks(self):
        tasks=[];pending_templates=[];events=self.session.events
        icon_dir=Path(paths.ICON_DIR)
        used_names={path.stem for path in icon_dir.glob("*.png")}
        next_template_number=1
        for i,e in enumerate(events):
            row=self.items.item(i)
            if row.checkState()!=Qt.Checked:continue
            if e.kind not in ("click","drag","key_down"):continue
            mode=row.data(Qt.UserRole+2) if row.data(Qt.UserRole+2) is not None else 0
            step_type=row.data(Qt.UserRole+3) or "normal"
            if mode==3:continue
            wait=0
            for j,nxt in enumerate(events[i+1:],i+1):
                next_row=self.items.item(j)
                next_mode=next_row.data(Qt.UserRole+2) if next_row.data(Qt.UserRole+2) is not None else 0
                if (nxt.kind in ("click","drag","key_down") and next_row.checkState()==Qt.Checked
                        and not (nxt.kind=="click" and next_mode==3)):
                    wait=max(0,nxt.timestamp-e.timestamp-e.duration);break
            if e.kind=="key_down" and e.key=="<key>":
                continue
            if e.kind=="click":
                if step_type=="mouse_click":mode=1
                elif step_type=="click_until_gone":mode=0
                if mode==2:
                    tasks.append({"type":"mouse_click","description":"录制：激活目标窗口","focus_only":True,
                                  "click_x":e.x,"click_y":e.y,"button":e.button,
                                  "recorded_window_title":self.window_title,"after_wait":round(wait,2)})
                    continue
                if mode==1:
                    tasks.append({"type":"mouse_click","description":f"录制坐标点击 {e.x},{e.y}",
                                  "click_x":e.x,"click_y":e.y,"button":e.button,"after_wait":round(wait,2),
                                  "recorded_screen_rect":list(self.session.rect),
                                  "recorded_window_title":self.window_title,
                                  "recorded_window_coordinates":bool(self.window_title)})
                    continue
                task={"type":"normal","template":"","templates":[],"description":f"录制点击 {e.x},{e.y}",
                    "click":True,"click_requires_match":False,
                    "timeout":0,"retry_count":0,"after_wait":round(wait,2),
                    "recorded_screen_rect":list(self.session.rect),
                    "recorded_window_title":self.window_title,
                    "recorded_window_coordinates":False}
                selected_template=self.template_images.get(i)
                if selected_template:
                    template_image=selected_template[0]
                    template_click=selected_template[1]
                elif e.before is not None:
                    left=max(0,e.x-100);top=max(0,e.y-100)
                    right=min(e.before.shape[1],e.x+100);bottom=min(e.before.shape[0],e.y+100)
                    template_image=e.before[top:bottom,left:right].copy()
                    template_click=(e.x-left,e.y-top)
                else:
                    template_image=None;template_click=(0,0)
                if self.capture.isChecked() and template_image is not None:
                    while str(next_template_number) in used_names:
                        next_template_number+=1
                    name=str(next_template_number)
                    used_names.add(name)
                    next_template_number+=1
                    pending_templates.append((name,template_image))
                    task["template"]=name;task["templates"]=[name]
                    task["description"]=f"录制识别点击 {e.x},{e.y}"+("（手动裁剪）" if selected_template else "（点击点周围）")
                    task["click_requires_match"]=True
                    task["offset"]=(int(template_click[0]-template_image.shape[1]//2),
                                     int(template_click[1]-template_image.shape[0]//2))
                    task["recorded_mouse_button"]=e.button or "left"
                    left,top,right,bottom=self.session.rect
                    task["search_rect"]=(max(0,e.x-250),max(0,e.y-250),
                                          min(right-left,e.x+250),min(bottom-top,e.y+250))
                else:
                    task.update(click_x=e.x,click_y=e.y,recorded_position=True,
                                recorded_mouse_button=e.button or "left",
                                recorded_window_coordinates=False)
                if step_type=="click_until_gone":
                    task["type"]="click_until_gone"
                    task["description"]=f"录制持续点击 {e.x},{e.y}"
                    task["click_x"],task["click_y"]=e.x,e.y
                    task["stop_on_change"]=False
                    if selected_template:
                        task["template"]=task["templates"][0]
                    else:
                        task["type"]="mouse_click"
                    task["timeout"]=max(5.0, wait+5.0)
                    task["click_interval"]=0.5
                    task["recorded_window_coordinates"]=False
                tasks.append(task)
            elif e.kind=="drag":
                tasks.append({"type":"drag","description":"录制拖动","start_x":e.x,"start_y":e.y,
                    "end_x":getattr(e,"x2",e.x),"end_y":getattr(e,"y2",e.y),"duration":e.duration,
                    "recorded_window_title":self.window_title,
                    "recorded_window_coordinates":bool(self.window_title),"after_wait":round(wait,2)})
            elif e.kind=="key_down":
                tasks.append({"type":"key_press","description":f"录制按键 {e.key}","key":e.key,
                              "press_count":1,"after_wait":round(wait,2)})
        self.pending_templates=pending_templates
        return tasks

    def accept(self):
        self.tasks=self.build_tasks()
        if not self.tasks:
            QMessageBox.information(self,"没有可插入的操作","勾选左侧操作，并确认点击用途不是「忽略此操作」。")
            return
        super().accept()

class RecorderPanel(QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle("操作录制")
        self.setModal(False)
        self.resize(440,200)
        self.signals=Signals()
        self.signals.event.connect(self.on_event)
        self.signals.stopped.connect(self.on_stopped)
        self.signals.warning.connect(lambda s:QMessageBox.warning(self,"录制",s))
        self.recorder=Recorder(self.signals.event,self.signals.stopped,self.signals.warning)
        self.setWindowFlags(self.windowFlags()|Qt.WindowStaysOnTopHint)
        layout=QVBoxLayout(self)
        self.target=QComboBox();self.target.setEditable(True)
        layout.addWidget(self.target)
        self.refresh=QPushButton("刷新窗口");layout.addWidget(self.refresh)
        self.scope=QCheckBox("录制期间隐藏本软件窗口。普通操作只采集所选窗口，结束键在任意窗口均可使用。")
        self.scope.setChecked(True);layout.addWidget(self.scope)
        self.capture_keys=QCheckBox("记录可打印按键内容（可能包含敏感信息）")
        self.capture_keys.setChecked(False);layout.addWidget(self.capture_keys)
        stop_row=QHBoxLayout();stop_row.addWidget(QLabel("结束录制按键"))
        self.stop_key=QComboBox()
        for label,vk in (("Esc",VK_ESCAPE),("F8",VK_F8),("F9",VK_F9),("Pause",VK_PAUSE)):
            self.stop_key.addItem(label,vk)
        self.stop_key.setToolTip("按下所选键会停止录制，并截获该按键，不会传给游戏。")
        stop_row.addWidget(self.stop_key,1);layout.addLayout(stop_row)
        pre_row=QHBoxLayout();pre_row.addWidget(QLabel("记录点击前画面"))
        self.pre_click=QSpinBox();self.pre_click.setRange(0,5);self.pre_click.setValue(1);self.pre_click.setSuffix(" 秒")
        self.pre_click.setToolTip("从点击前缓存的画面中选取该时长之前最近的一帧")
        pre_row.addWidget(self.pre_click,1);layout.addLayout(pre_row)
        self.start=QPushButton("开始录制");self.start.clicked.connect(self.begin);layout.addWidget(self.start)
        self.refresh.clicked.connect(self.refresh_windows)
        self.refresh_windows()
        if parent is not None and hasattr(parent,"window_combo"):
            selected=parent.window_combo.currentText().strip()
            if selected and self.target.findText(selected)>=0:self.target.setCurrentText(selected)
        self._saved=None;self.session=None
        self._was_hidden=False
        self._close_after_stop=False
        self._close_main_after_stop=False
        self._stopping=False
        self._target_timer=QTimer(self);self._target_timer.timeout.connect(self.check_target)
        self.recorder.scope_checker=self._is_target_foreground

    def refresh_windows(self):
        import pygetwindow as gw
        current=self.target.currentText()
        self.target.clear();self.target.addItem("全屏")
        for title in sorted(set(w.title for w in gw.getAllWindows() if w.title.strip())):self.target.addItem(title)
        self.target.setCurrentText(current or "全屏")

    def _is_target_foreground(self):
        if not self.recorder.target_title:
            return True
        try:
            import ctypes
            user32=ctypes.windll.user32
            hwnd=user32.GetForegroundWindow();length=user32.GetWindowTextLengthW(hwnd)
            buffer=ctypes.create_unicode_buffer(length+1)
            user32.GetWindowTextW(hwnd,buffer,length+1)
            return self.recorder.target_title.casefold() in buffer.value.casefold()
        except Exception:
            return False

    @property
    def window_title(self):
        title=self.target.currentText().strip()
        return "" if title in ("","全屏") else title

    def begin(self):
        title=self.target.currentText().strip()
        if title and title!="全屏":
            import pygetwindow as gw
            if not gw.getWindowsWithTitle(title):
                QMessageBox.warning(self,"窗口不存在","刷新并选择一个当前打开的目标窗口。");return
        answer=QMessageBox.warning(self,"输入录制提示",
            f"录制会记录所选窗口中的点击、拖动和按键。切换到其他窗口时暂停记录，按 {self.stop_key.currentText()} 可在任意窗口停止录制并截获该按键。\n\n"
            "按键内容会被隐藏，但仍会记录按键次数和组合关系。请勿在密码框录制。录制数据只保存在本机。\n\n继续？",
            QMessageBox.Yes|QMessageBox.Cancel,QMessageBox.Cancel)
        if answer!=QMessageBox.Yes:return
        self._saved=config.TARGET_WINDOW_TITLE,config.USE_WINDOW_MODE
        config.TARGET_WINDOW_TITLE=None if title in ("","全屏") else title
        config.USE_WINDOW_MODE=bool(config.TARGET_WINDOW_TITLE)
        self._was_hidden=bool(self.scope.isChecked() and self.parent() and self.parent().isVisible())
        if self._was_hidden:self.parent().hide()
        self.hide();self.start.setEnabled(False)
        self.recorder.target_title=self.window_title
        self.recorder.capture_printable_keys=self.capture_keys.isChecked()
        self.recorder.stop_vk=int(self.stop_key.currentData())
        self.recorder.pre_click_seconds=float(self.pre_click.value())
        self.stop_key.setEnabled(False)
        self.pre_click.setEnabled(False)
        self.capture_keys.setEnabled(False)
        self.target.setEnabled(False)
        self.recorder.start();self._target_timer.start(300)
        self._stopping=False
        self.setWindowTitle(f"● 正在录制 · {self.stop_key.currentText()} 停止")

    def check_target(self):
        title=self.target.currentText().strip()
        if title and title!="全屏":
            import pygetwindow as gw
            if not gw.getWindowsWithTitle(title):
                self.recorder.session.warnings.append("录制目标窗口已关闭。")
                self.end()

    def on_event(self,event):
        """在录制面板中显示采集进度，实际审阅在停止后进行。"""
        count=len(self.recorder.session.events)
        self.setWindowTitle(f"● 正在录制 · 已记录 {count} 项 · {self.stop_key.currentText()} 停止")

    def on_warning(self,message):
        QMessageBox.warning(self,"录制",str(message))

    def _restore_recording_state(self):
        self._target_timer.stop()
        if self._saved:
            config.TARGET_WINDOW_TITLE,config.USE_WINDOW_MODE=self._saved;self._saved=None
        if self._was_hidden and self.parent():self.parent().show();self.parent().raise_()
        self._was_hidden=False

    def end(self):
        if self.recorder.running:
            if self._stopping:return
            self._stopping=True
            self.start.setEnabled(False)
            self.setWindowTitle("正在停止录制…")
            self.recorder.stop()
        else:
            self._restore_recording_state()

    def on_stopped(self,error):
        self._stopping=False
        self.start.setEnabled(True)
        self.stop_key.setEnabled(True);self.pre_click.setEnabled(True);self.capture_keys.setEnabled(True);self.target.setEnabled(True)
        self._restore_recording_state()
        self.session=self.recorder.session
        if self._close_main_after_stop:
            self._close_main_after_stop=False
            if self.parent():self.parent().close()
            return
        if self._close_after_stop:
            self._close_after_stop=False
            self.hide()
            return
        self.setWindowTitle("操作录制")
        self.show()
        if error:QMessageBox.warning(self,"录制启动失败",error)
        if self.session.events:self.review()

    def review(self):
        review=Review(self,self.session,self.window_title)
        if review.exec():
            tasks=review.tasks
            host=self.parent()
            for name,image in getattr(review,"pending_templates",[]):
                icon_dir=Path(paths.ICON_DIR)
                target=icon_dir / f"{name}.png"
                icon_dir.mkdir(parents=True,exist_ok=True)
                if not cv2.imwrite(str(target),image):
                    QMessageBox.warning(self,"模板保存失败",f"无法写入识别图像：{target}")
                    continue
            if getattr(review,"pending_templates",[]):
                main.reload_templates()
            from tasks import TASKS as active_tasks
            task_list=active_tasks
            mode=host.mode_combo.currentText() or "custom"
            if mode!="custom":
                task_list=host.mode_tasks.setdefault(mode,[])
                task_list[:] = active_tasks[:]
            index=host.current_task_index if host.current_task_index>=0 else len(task_list)-1
            host._push_history()
            for task in tasks:
                task.update(id=__import__("uuid").uuid4().__str__(),enabled=True,mode=mode)
                task_list.insert(index+1,task);index+=1
            if mode!="custom":
                active_tasks[:]=task_list
            host.current_task_index=index
            host.save_current_tasks();host.refresh_task_list()
            if index>=0:host.select_task_index(index)
            host.append_log(f"录制整理：插入 {len(tasks)} 个步骤")

    def closeEvent(self,event):
        if self.recorder.running:
            self._close_after_stop=True
            self.end()
            event.ignore()
            return
        super().closeEvent(event)

