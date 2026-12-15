"""Optional Windows elevation for interactive launches."""
import ctypes
import os
import subprocess
import sys

import settings_store


def relaunch_if_needed():
    if sys.platform != "win32" or "--smoke-test" in sys.argv or not settings_store.get_run_as_admin():
        return False
    shell = ctypes.windll.shell32
    if shell.IsUserAnAdmin():
        return False
    args = sys.argv[1:]
    if not getattr(sys, "frozen", False):
        args.insert(0, os.path.abspath(sys.argv[0]))
    launch = shell.ShellExecuteW
    launch.restype = ctypes.c_ssize_t
    result = launch(None, "runas", sys.executable, subprocess.list2cmdline(args), os.getcwd(), 1)
    # Keep the original process if Windows declines the request.
    return result > 32
