"""把纯 Python 的 wheel 直接解包到 vendor/pylibs（避免 pip 在受限环境下写临时目录失败）。

用法：
    python tools/vendor_wheel.py opencc-python-reimplemented
    python tools/vendor_wheel.py --check opencc
"""

from __future__ import annotations

import json
import ssl
import sys
import urllib.request
import zipfile
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "vendor" / "pylibs"
UA = {"User-Agent": "Mozilla/5.0"}

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120, context=CTX) as r:
        return r.read()


def install(package: str) -> None:
    meta = json.loads(fetch(f"https://pypi.org/pypi/{package}/json"))
    wheels = [u for u in meta["urls"] if u["filename"].endswith(".whl")]
    if not wheels:
        raise SystemExit(f"{package} 没有 wheel，需要编译，放弃")
    wheel = wheels[0]
    print(f"[wheel] {wheel['filename']} ({wheel['size'] // 1024} KB)")
    data = fetch(wheel["url"])
    DEST.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(DEST)
    print(f"[wheel] 解包到 {DEST}")


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args[0] == "--check":
        sys.path.insert(0, str(DEST))
        mod = __import__(args[1])
        print(f"[wheel] {args[1]} 可用: {getattr(mod, '__file__', '?')}")
        return 0
    for pkg in args:
        install(pkg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
