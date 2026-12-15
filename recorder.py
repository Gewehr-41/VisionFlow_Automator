"""Windows global input capture. Records reviewable events and never injects input."""
from dataclasses import dataclass, field
import ctypes
import ctypes.wintypes as wt
import queue
import threading
import time
from collections import deque
import cv2

from core.screen import capture_screen, get_window_rect
import config

user32=ctypes.windll.user32
WH_KEYBOARD_LL=13;WH_MOUSE_LL=14
WM_QUIT=0x0012
WM_RECORDER_EVENT=0x8001
PM_NOREMOVE=0x0000
WM_LBUTTONDOWN=0x0201;WM_LBUTTONUP=0x0202
WM_RBUTTONDOWN=0x0204;WM_RBUTTONUP=0x0205
WM_MBUTTONDOWN=0x0207;WM_MBUTTONUP=0x0208
WM_KEYDOWN=0x0100;WM_KEYUP=0x0101;WM_SYSKEYDOWN=0x0104;WM_SYSKEYUP=0x0105
VK_ESCAPE=0x1B
VK_F8=0x77;VK_F9=0x78;VK_PAUSE=0x13
_MODIFIERS={0x10:"shift",0x11:"ctrl",0x12:"alt",0x5B:"win",0x5C:"win"}
_SPECIAL={0x0D:"enter",0x09:"tab",0x08:"backspace",0x20:"space",0x2E:"delete",
          0x25:"left",0x26:"up",0x27:"right",0x28:"down",0x1B:"esc"}
class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_=[("pt",wt.POINT),("mouseData",wt.DWORD),("flags",wt.DWORD),
              ("time",wt.DWORD),("dwExtraInfo",ctypes.c_size_t)]
class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_=[("vkCode",wt.DWORD),("scanCode",wt.DWORD),("flags",wt.DWORD),
              ("time",wt.DWORD),("dwExtraInfo",ctypes.c_size_t)]
HOOKPROC=ctypes.WINFUNCTYPE(ctypes.c_ssize_t,ctypes.c_int,wt.WPARAM,wt.LPARAM)
user32.SetWindowsHookExW.restype=ctypes.c_void_p
user32.SetWindowsHookExW.argtypes=[ctypes.c_int,HOOKPROC,ctypes.c_void_p,wt.DWORD]
user32.CallNextHookEx.restype=ctypes.c_ssize_t
user32.CallNextHookEx.argtypes=[ctypes.c_void_p,ctypes.c_int,wt.WPARAM,wt.LPARAM]
user32.UnhookWindowsHookEx.argtypes=[ctypes.c_void_p]
user32.PostThreadMessageW.argtypes=[wt.DWORD,wt.UINT,wt.WPARAM,wt.LPARAM]
user32.PostThreadMessageW.restype=wt.BOOL
user32.GetMessageW.argtypes=[ctypes.POINTER(wt.MSG),wt.HWND,wt.UINT,wt.UINT]
user32.GetMessageW.restype=ctypes.c_int
user32.PeekMessageW.argtypes=[ctypes.POINTER(wt.MSG),wt.HWND,wt.UINT,wt.UINT,wt.UINT]
user32.PeekMessageW.restype=wt.BOOL
user32.TranslateMessage.argtypes=[ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes=[ctypes.POINTER(wt.MSG)]
@dataclass
class Event:
    kind:str
    timestamp:float
    x:int=0
    y:int=0
    x2:int=0
    y2:int=0
    crop_x:int=0
    crop_y:int=0
    button:str=""
    key:str=""
    duration:float=0.0
    before:object=None
    after:object=None
    group:int=0
@dataclass
class Session:
    events:list=field(default_factory=list)
    rect:tuple=(0,0,0,0)
    start:float=0.0
    warnings:list=field(default_factory=list)
class Recorder:
    def __init__(self,on_event,on_stopped,on_warning,target_title=""):
        self.on_event,self.on_stopped,self.on_warning=on_event,on_stopped,on_warning
        self.target_title=target_title
        self.session=Session()
        self._quit=threading.Event();self._queue=queue.Queue()
        self._thread=None;self._hooks=[];self._callbacks=[];self._pending=None
        self._pressed=set();self._origin=(0,0);self._error=None
        self.scope_checker=None
        self.capture_printable_keys=False
        self.stop_vk=VK_ESCAPE
        self._thread_id=0
        self._stop_lock=threading.Lock()
        self._scope_cache=False
        self._scope_checked_at=0.0
        self.pre_click_seconds=1.0
        self._frame_buffer=deque()
        self._last_preview_at=0.0
    @property
    def active(self):
        return bool(self._thread and self._thread.is_alive() and not self._quit.is_set())
    @property
    def running(self):
        return bool(self._thread and self._thread.is_alive())
    def start(self):
        with self._stop_lock:
            if self.running:return
            self.session=Session(start=time.monotonic());self._quit.clear();self._error=None
            self._thread_id=0
            self._thread=threading.Thread(target=self._run,daemon=True,name="visionflow-recorder")
            self._thread.start()
    def stop(self):
        if not self.running:return
        self._quit.set()
        tid=getattr(self,"_thread_id",0)
        if tid:
            user32.PostThreadMessageW(tid,WM_QUIT,0,0)
    def _in_scope(self):
        if self.scope_checker is not None:
            try:return bool(self.scope_checker())
            except Exception:return False
        if not self.target_title:return True
        hwnd=user32.GetForegroundWindow()
        n=user32.GetWindowTextLengthW(hwnd)
        buf=ctypes.create_unicode_buffer(n+1)
        user32.GetWindowTextW(hwnd,buf,n+1)
        return self.target_title.casefold() in buf.value.casefold()
    def _refresh_scope(self):
        self._scope_cache=self._in_scope()
        self._scope_checked_at=time.monotonic()
    def _capture(self):
        try:
            # Record full desktop frames so review and template selection can
            # inspect areas beyond the target window.
            frame=capture_screen()
            rect={"left":0,"top":0,"width":frame.shape[1],"height":frame.shape[0]}
            ox,oy=rect["left"],rect["top"]
            self.session.rect=(ox,oy,ox+rect["width"],oy+rect["height"])
            return frame,ox,oy,rect
        except Exception as exc:
            self.session.warnings.append(f"截图失败: {exc}")
            return None,0,0,{"left":0,"top":0,"width":0,"height":0}
    def _remember_preview(self):
        now=time.monotonic()
        if now-self._last_preview_at<0.2:return
        frame,ox,oy,rect=self._capture()
        self._last_preview_at=now
        if frame is not None:
            self._frame_buffer.append((now,frame.copy(),ox,oy,rect))
            cutoff=now-max(0.0,float(self.pre_click_seconds))-0.5
            while self._frame_buffer and self._frame_buffer[0][0]<cutoff:
                self._frame_buffer.popleft()
    def _run(self):
        try:
            self._thread_id=ctypes.windll.kernel32.GetCurrentThreadId()
            # Create the thread message queue before installing hooks or posting
            # WM_QUIT from the keyboard callback.
            initial_msg=wt.MSG()
            user32.PeekMessageW(ctypes.byref(initial_msg),None,0,0,PM_NOREMOVE)
            self._refresh_scope()
            for hook_id,callback in ((WH_MOUSE_LL,self._mouse_proc),(WH_KEYBOARD_LL,self._keyboard_proc)):
                cb=HOOKPROC(callback);self._callbacks.append(cb)
                hook=user32.SetWindowsHookExW(hook_id,cb,None,0)
                if not hook:raise ctypes.WinError()
                self._hooks.append(hook)
            msg=wt.MSG()
            while not self._quit.is_set():
                if self._scope_cache and time.monotonic()-self._last_preview_at>=0.2:
                    try:self._remember_preview()
                    except Exception as exc:self.session.warnings.append(f"预览截图失败：{exc}")
                result=user32.MsgWaitForMultipleObjects(0,None,False,50,0x04FF)
                if result==0xFFFFFFFF:raise ctypes.WinError()
                while user32.PeekMessageW(ctypes.byref(msg),None,0,0,0x0001):
                    if msg.message==WM_QUIT:
                        self._quit.set()
                        break
                    if msg.message==WM_RECORDER_EVENT:
                        if time.monotonic()-self._scope_checked_at>=0.1:
                            try:self._refresh_scope()
                            except Exception as exc:self.session.warnings.append(f"目标窗口状态检查失败：{exc}")
                        try:
                            while True:self._handle(self._queue.get_nowait())
                        except queue.Empty:pass
                    else:
                        user32.TranslateMessage(ctypes.byref(msg));user32.DispatchMessageW(ctypes.byref(msg))
                if self._quit.is_set():break
        except Exception as exc:
            self._error=str(exc);self.on_warning.emit(f"录制启动失败: {exc}")
        finally:
            for hook in self._hooks:
                try:user32.UnhookWindowsHookEx(hook)
                except Exception:pass
            self._hooks.clear();self._callbacks.clear();self._quit.set();self._thread_id=0
            self.on_stopped.emit(self._error or "")
    def _mouse_proc(self,code,msg,lparam):
        try:
            in_scope=self._scope_cache and not self._quit.is_set()
            if code>=0 and in_scope:
                if msg in (WM_LBUTTONDOWN,WM_RBUTTONDOWN,WM_MBUTTONDOWN,WM_LBUTTONUP,WM_RBUTTONUP,WM_MBUTTONUP):
                    data=ctypes.cast(lparam,ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    names={WM_LBUTTONDOWN:("down","left"),WM_RBUTTONDOWN:("down","right"),WM_MBUTTONDOWN:("down","middle"),
                           WM_LBUTTONUP:("up","left"),WM_RBUTTONUP:("up","right"),WM_MBUTTONUP:("up","middle")}
                    kind,button=names[msg]
                    self._queue.put((kind,button,data.pt.x,data.pt.y,time.monotonic()))
                    self._wake_hook_thread()
        except BaseException:
            # Exceptions must never cross the ctypes callback boundary.
            pass
        return user32.CallNextHookEx(None,code,msg,lparam)
    def _wake_hook_thread(self):
        tid=self._thread_id
        if tid:
            user32.PostThreadMessageW(tid,WM_RECORDER_EVENT,0,0)
    def _key_name(self,vk):
        if vk in _MODIFIERS:return _MODIFIERS[vk]
        if vk in _SPECIAL:return _SPECIAL[vk]
        if 0x30<=vk<=0x5A:return chr(vk).lower()
        if 0x60<=vk<=0x69:return str(vk-0x60)
        if 0x70<=vk<=0x87:return f"f{vk-0x6f}"
        return ""
    def _keyboard_proc(self,code,msg,lparam):
        try:
            if code>=0 and msg in (WM_KEYDOWN,WM_SYSKEYDOWN,WM_KEYUP,WM_SYSKEYUP) and not self._quit.is_set():
                data=ctypes.cast(lparam,ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                # The stop key must remain available even when the game has focus
                # or the selected window title cannot be matched (for example,
                # exclusive fullscreen games). Ordinary input stays window scoped.
                if msg in (WM_KEYDOWN,WM_SYSKEYDOWN) and data.vkCode==self.stop_vk:
                    self._quit.set()
                    tid=self._thread_id
                    if tid:user32.PostThreadMessageW(tid,WM_QUIT,0,0)
                    return 1
                if self._scope_cache:
                    self._queue.put(("key",int(data.vkCode),msg in (WM_KEYDOWN,WM_SYSKEYDOWN),time.monotonic()))
                    self._wake_hook_thread()
        except BaseException:
            pass
        return user32.CallNextHookEx(None,code,msg,lparam)
    def _handle(self,event):
        kind=event[0]
        if kind in ("escape","stop"):self._quit.set();return
        if kind=="down":
            if self._pending is None:
                _,button,x,y,now=event
                now_mono=time.monotonic()
                frame,ox,oy,rect=self._capture();self._origin=(ox,oy)
                candidates=[entry for entry in self._frame_buffer
                            if entry[0]<=now_mono-max(0.0,float(self.pre_click_seconds))]
                if candidates:
                    _,frame,ox,oy,rect=candidates[-1]
                    frame=frame.copy()
                self.session.rect=(ox,oy,ox+rect["width"],oy+rect["height"])
                local_x,local_y=x-ox,y-oy
                self._pending={"button":button,"x":local_x,"y":local_y,"start":now,
                               "before":frame,"crop_offset":(max(0,local_x-100),max(0,local_y-100))}
        elif kind=="up":
            _,button,x,y,now=event
            if self._pending is None:return
            p=self._pending;self._pending=None
            ox,oy=self._origin
            time.sleep(.12)
            after,_,_,_=self._capture()
            dx,dy=x-ox,y-oy
            p["duration"]=max(0,now-p["start"]);p["x2"],p["y2"]=dx,dy;p["after"]=after
            moved=abs(dx-p["x"])+abs(dy-p["y"])>=8
            e=Event("drag" if moved else "click",p["start"],p["x"],p["y"],
                    button=button,duration=p["duration"],before=p["before"],after=after,x2=dx,y2=dy)
            if e.kind=="click":
                # Retain full screen images for review and crop default templates
                # separately around the click point.
                e.crop_x=e.x-p["crop_offset"][0];e.crop_y=e.y-p["crop_offset"][1]
            self.session.events.append(e);self.on_event.emit(e)
        elif kind=="key":
            _,vk,down,now=event;name=self._key_name(vk)
            if not name:return
            if down:
                if name in self._pressed:return
                self._pressed.add(name)
                if name not in _MODIFIERS.values():
                    mods=sorted(self._pressed & set(_MODIFIERS.values()))
                    key="+".join(mods+[name])
                    # Printable keys are represented as placeholders so typed content is
                    # never persisted to task JSON or exported recordings.
                    if len(name)==1 and name.isalnum() and not self.capture_printable_keys:key="<key>"
                    self.session.events.append(Event("key_down",now,key=key))
            else:self._pressed.discard(name)
    def _around(self,frame,x,y):
        if frame is None:return None
        h,w=frame.shape[:2];r=100;l,t=max(0,x-r),max(0,y-r);rr,b=min(w,x+r),min(h,y+r)
        return frame[t:b,l:rr].copy()

