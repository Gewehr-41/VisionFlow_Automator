# -*- coding: utf-8 -*-
"""Current-user local IPC for the DSH MCP adapter.

Uses a loopback-only TCP socket with a random per-session token.  The small
endpoint file lives under the current user's temp directory and is removed when
the GUI exits.  This avoids named-pipe restrictions in constrained DSH shells.
"""
import hashlib
import hmac
import json
import os
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from agent_service import AgentService

_BASE_DIR = Path(tempfile.gettempdir()) / "VisionFlowAutomator"
_ENDPOINT_FILE = _BASE_DIR / "agent_ipc.json"


def _user_hash():
    try:
        import getpass
        name = getpass.getuser()
    except Exception:
        name = os.environ.get("USERNAME") or "user"
    return hashlib.sha256(str(name).encode("utf-8")).hexdigest()[:12]


def endpoint_path():
    return str(_ENDPOINT_FILE)


def read_endpoint():
    path = Path(endpoint_path())
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("port") or not data.get("token"):
        return None
    return data


def _write_endpoint(host, port, token):
    _BASE_DIR.mkdir(parents=True, exist_ok=True)
    path = _ENDPOINT_FILE
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"host": host, "port": port, "token": token},
                               ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class _Dispatcher(QObject):
    request = Signal(object)

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self._service = service
        self.request.connect(self._handle)

    def _handle(self, payload):
        try:
            method = str(payload.get("method") or "")
            params = payload.get("params") or {}
            if not isinstance(params, dict):
                params = {}
            payload["result"] = self._service.dispatch(method, params)
        except Exception as exc:
            payload["result"] = {"ok": False, "error": f"内部错误：{exc}"}
        finally:
            payload["event"].set()


class AgentIPCServer(QObject):
    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window = window
        self.service = AgentService(window)
        self.dispatcher = _Dispatcher(self.service, self)
        self.token = None
        self._socket = None
        self._thread = None
        self._running = False

    def start(self):
        self.token = secrets.token_hex(24)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        self._socket = sock
        port = sock.getsockname()[1]
        _write_endpoint("127.0.0.1", port, self.token)
        self._running = True
        self._thread = threading.Thread(target=self._serve, name="visionflow-agent-ipc",
                                        daemon=True)
        self._thread.start()
        return self

    def _serve(self):
        while self._running:
            try:
                connection, _address = self._socket.accept()
            except OSError:
                break
            except Exception:
                continue
            threading.Thread(target=self._handle_connection, args=(connection,),
                             daemon=True, name="visionflow-agent-request").start()

    def _handle_connection(self, connection):
        try:
            connection.settimeout(125.0)
            buffer = b""
            while b"\n" not in buffer and len(buffer) < 4 * 1024 * 1024:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                buffer += chunk
            if not buffer:
                return
            try:
                request = json.loads(buffer.split(b"\n", 1)[0].decode("utf-8"))
            except (ValueError, UnicodeError):
                response = {"ok": False, "error": "无效请求"}
            else:
                token = str(request.get("token") or "")
                if not self.token or not hmac.compare_digest(token, self.token):
                    response = {"ok": False, "error": "本地桥接认证失败。"}
                else:
                    event = threading.Event()
                    payload = {
                        "method": request.get("method"),
                        "params": request.get("params") or {},
                        "event": event,
                    }
                    self.dispatcher.request.emit(payload)
                    if not event.wait(120.0):
                        response = {"ok": False, "error": "VisionFlow 主线程响应超时"}
                    else:
                        response = payload.get("result")
            connection.sendall((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        except (OSError, EOFError):
            pass
        except Exception:
            pass
        finally:
            try:
                connection.close()
            except Exception:
                pass

    def stop(self):
        self._running = False
        try:
            if self._socket is not None:
                self._socket.close()
        except Exception:
            pass
        try:
            endpoint = read_endpoint()
            if endpoint and int(endpoint.get("port") or 0) == \
                    int(self._socket.getsockname()[1] if self._socket else 0):
                Path(endpoint_path()).unlink(missing_ok=True)
        except Exception:
            pass


def start_agent_ipc(window):
    """Start the bridge; returns None when startup fails."""
    try:
        server = AgentIPCServer(window)
        server.start()
        return server
    except Exception as exc:
        try:
            window.append_log(f"DSH 本地桥接未启动：{exc}")
        except Exception:
            pass
        return None
