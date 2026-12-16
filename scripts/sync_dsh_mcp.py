"""Copy the MCP stdio adapter into the DSH plugin package.

Run this before packing or publishing ``dsh_plugin/visionflow`` whenever the
root ``mcp_server.py`` changes. The plugin ships a copy of that standalone
adapter so users do not need a VisionFlow source checkout.
"""
from pathlib import Path
import hashlib
import shutil
import sys


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "mcp_server.py"
TARGET = ROOT / "dsh_plugin" / "visionflow" / "python" / "mcp_server.py"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE, TARGET)
    if digest(SOURCE) != digest(TARGET):
        print("copy verification failed", file=sys.stderr)
        return 1
    print(f"synced {TARGET} ({digest(TARGET)[:16]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
