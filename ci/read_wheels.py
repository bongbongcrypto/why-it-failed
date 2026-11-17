"""Print what a wheel contains, for a static read in the job log. Nothing in the wheel is imported or run.

Usage: python3 ci/read_wheels.py WHEEL [WHEEL ...]

For each wheel: every file with its size; the metadata, entry points and any .pth file in full;
any file that is not Python source (binaries are a red flag); every __init__.py in full (code there
runs on import); and each line that uses a primitive worth a careful look (processes, network,
dynamic code, native code, deserialisation, environment, home folder), with two lines of context.
"""

from __future__ import annotations

import re
import sys
import zipfile

RISKY = re.compile(
    r"\b(subprocess|os\.system|os\.popen|os\.exec\w*|os\.spawn\w*|pty\.|shlex"
    r"|socket|urllib|http\.client|httpx|requests|aiohttp|websocket|ftplib|smtplib"
    r"|exec\(|eval\(|compile\(|__import__|importlib|runpy|marshal|pickle|dill|cloudpickle"
    r"|ctypes|cffi|base64\.b64decode|codecs\.decode|zlib\.decompress|bytes\.fromhex"
    r"|os\.environ|getenv|expanduser|Path\.home|atexit|sys\.modules|setattr\(sys|builtins"
    r"|shutil\.rmtree|os\.remove|os\.unlink|chmod|tempfile)\b"
)


def read(path: str) -> None:
    print(f"===== {path}")
    with zipfile.ZipFile(path) as wheel:
        infos = wheel.infolist()
        total = sum(i.file_size for i in infos)
        print(f"{len(infos)} files, {total} bytes uncompressed")
        for info in infos:
            print(f"  {info.file_size:>8}  {info.filename}")
        for info in infos:
            name = info.filename
            if name.endswith((".dist-info/METADATA", ".dist-info/entry_points.txt", ".pth", ".dist-info/RECORD")):
                text = wheel.read(name).decode("utf-8", "replace")
                if name.endswith("RECORD"):
                    print(f"----- {name}: {len(text.splitlines())} lines (not printed)")
                    continue
                if name.endswith("METADATA"):
                    text = "\n".join(line for line in text.splitlines() if not line.startswith(" ") and ":" in line[:40])
                print(f"----- {name}\n{text}")
        others = [i.filename for i in infos if not i.filename.endswith((".py", ".typed", "/")) and ".dist-info/" not in i.filename]
        print(f"----- non-Python files: {others}")
        for info in infos:
            name = info.filename
            if not name.endswith(".py"):
                continue
            lines = wheel.read(name).decode("utf-8", "replace").splitlines()
            if name.endswith("__init__.py"):
                print(f"----- {name} (full, {len(lines)} lines)")
                for number, line in enumerate(lines, start=1):
                    print(f"{number:>5}  {line}")
                continue
            hits = [n for n, line in enumerate(lines) if RISKY.search(line)]
            if not hits:
                continue
            print(f"----- {name}: {len(hits)} line(s) to read")
            shown: set[int] = set()
            for n in hits:
                for k in range(max(0, n - 2), min(len(lines), n + 3)):
                    if k not in shown:
                        shown.add(k)
                        print(f"{k + 1:>5}  {lines[k]}")
                print("      ...")


def main(paths: list[str]) -> int:
    for path in paths:
        read(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
