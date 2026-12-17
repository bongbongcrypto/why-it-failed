"""Turn OpenMinion's own uv.lock into a pip hash lock for one Linux CPython.

Reads the uv.lock of the pinned OpenMinion tag (a TOML data file), walks the
dependency closure of ``openminion[blockchain]`` for the target environment,
and prints ``name==version --hash=...`` lines for ``pip install
--require-hashes --no-deps --only-binary=:all:``. Nothing is resolved against
an index and nothing is installed.

Usage: python ci/lockgen.py <uv.lock> [version, default 0.1.22] > ci/openminion.lock.txt
"""

from __future__ import annotations

import re
import sys
import tomllib

# The GitHub-hosted ubuntu-24.04 runner's system Python.
TARGET = {
    "python_full_version": "3.12.3",
    "python_version": "3.12",
    "sys_platform": "linux",
    "platform_machine": "x86_64",
    "platform_system": "Linux",
    "os_name": "posix",
    "implementation_name": "cpython",
    "platform_python_implementation": "CPython",
}

ROOT_EXTRAS = ("blockchain",)

# One entry per locked release: the tag's commit, the wheel hash PyPI publishes, and any requirement the
# published wheel declares but the tag's uv.lock does not list (pinned by hand, hash from PyPI).
RELEASES = {
    "0.1.22": {
        "commit": "bf7cc18d15abd059ec130f50aa80ecb2ec5c5305",
        "wheel": "5f3ec671b74febf07818350aadcd4bfbf4c54d0706fcbfba6572605781683f4b",
        "extra_pins": {
            "send2trash": (
                "2.1.0",
                ["0da2f112e6d6bb22de6aa6daa7e144831a4febf2a87261451c4ad849fe9a873c"],
            ),
        },
    },
    # Used only by the repro workflow: does a finding still hold on the newest release?
    "0.1.27": {
        "commit": "0bdf9fc8768e578a6b8394cae791bd13e4bdc7f9",
        "wheel": "801da1b7e78a13567b96212af613e6bae7441a049cee6b501a29601c1dffc1d2",
        "extra_pins": {},
    },
}


def _version_tuple(text: str) -> tuple:
    parts = []
    for piece in re.split(r"[.]", text):
        match = re.match(r"(\d+)", piece)
        parts.append(int(match.group(1)) if match else 0)
    return tuple(parts)


def _compare(left: str, op: str, right: str) -> bool:
    if op in ("==", "!=") and right.endswith(".*"):
        prefix = right[:-2]
        hit = left == prefix or left.startswith(prefix + ".")
        return hit if op == "==" else not hit
    numeric = re.fullmatch(r"[\d.]+", left) and re.fullmatch(r"[\d.]+", right)
    if numeric:
        a, b = _version_tuple(left), _version_tuple(right)
        width = max(len(a), len(b))
        a, b = a + (0,) * (width - len(a)), b + (0,) * (width - len(b))
    else:
        a, b = left, right
    return {
        "==": a == b,
        "!=": a != b,
        "<": a < b,
        "<=": a <= b,
        ">": a > b,
        ">=": a >= b,
    }[op]


_TOKEN = re.compile(r"\s*(\(|\)|and\b|or\b|[a-z_]+|'[^']*'|\"[^\"]*\"|==|!=|<=|>=|<|>)")


def evaluate_marker(marker: str, extras: frozenset[str] = frozenset()) -> bool:
    """Evaluate a PEP 508 marker of the shapes found in uv.lock."""
    tokens: list[str] = []
    position = 0
    while position < len(marker):
        match = _TOKEN.match(marker, position)
        if not match:
            if marker[position:].strip() == "":
                break
            raise ValueError(f"cannot parse marker: {marker!r}")
        tokens.append(match.group(1))
        position = match.end()

    def value(token: str) -> str:
        if token[0] in "'\"":
            return token[1:-1]
        if token == "extra":
            return "\x00extra"
        if token not in TARGET:
            raise ValueError(f"unknown marker variable {token!r}")
        return TARGET[token]

    index = 0

    def atom() -> bool:
        nonlocal index
        if tokens[index] == "(":
            index += 1
            result = disjunction()
            index += 1  # ')'
            return result
        left, op, right = tokens[index], tokens[index + 1], tokens[index + 2]
        index += 3
        if left == "extra" or right == "extra":
            name = value(right if left == "extra" else left)
            hit = name in extras
            return hit if op == "==" else not hit
        return _compare(value(left), op, value(right))

    def conjunction() -> bool:
        nonlocal index
        result = atom()
        while index < len(tokens) and tokens[index] == "and":
            index += 1
            rhs = atom()
            result = result and rhs
        return result

    def disjunction() -> bool:
        nonlocal index
        result = conjunction()
        while index < len(tokens) and tokens[index] == "or":
            index += 1
            rhs = conjunction()
            result = result or rhs
        return result

    return disjunction()


def _hashes(package: dict) -> list[str]:
    out = []
    for wheel in package.get("wheels", []):
        out.append(wheel["hash"].split(":", 1)[1])
    return sorted(set(out))


def build(lock: dict, version: str) -> list[str]:
    packages: dict[str, list[dict]] = {}
    for package in lock["package"]:
        packages.setdefault(package["name"], []).append(package)

    def pick(name: str, version: str | None) -> dict:
        candidates = packages[name]
        if version:
            candidates = [p for p in candidates if p.get("version") == version]
        if len(candidates) != 1:
            raise SystemExit(f"ambiguous or missing lock entry for {name} {version}")
        return candidates[0]

    root = pick("openminion", None)
    edges = list(root.get("dependencies", []))
    for extra in ROOT_EXTRAS:
        edges += root.get("optional-dependencies", {}).get(extra, [])

    chosen: dict[str, dict] = {}
    queue = list(edges)
    while queue:
        edge = queue.pop()
        marker = edge.get("marker")
        if marker and not evaluate_marker(marker):
            continue
        package = pick(edge["name"], edge.get("version"))
        key = package["name"]
        if key in chosen:
            if chosen[key]["version"] != package["version"]:
                raise SystemExit(f"two versions of {key} selected")
            continue
        chosen[key] = package
        queue.extend(package.get("dependencies", []))
        for extra in edge.get("extra", []):
            queue.extend(package.get("optional-dependencies", {}).get(extra, []))

    lines = []
    for name in sorted(chosen):
        package = chosen[name]
        hashes = _hashes(package)
        if not hashes:
            raise SystemExit(f"{name} has no wheel in the lock; refusing an sdist build")
        lines.append(f"{name}=={package['version']} " + " ".join(f"--hash=sha256:{h}" for h in hashes))
    release = RELEASES[version]
    for name, (pinned, hashes) in sorted(release["extra_pins"].items()):
        if name in chosen:
            raise SystemExit(f"{name} is now in the lock; drop the manual pin")
        lines.append(f"{name}=={pinned} " + " ".join(f"--hash=sha256:{h}" for h in hashes))
    lines.append(f"openminion=={version} --hash=sha256:{release['wheel']}")
    return lines


def main() -> int:
    with open(sys.argv[1], "rb") as handle:
        lock = tomllib.load(handle)
    version = sys.argv[2] if len(sys.argv) > 2 else "0.1.22"
    header = [
        f"# Generated by ci/lockgen.py from the uv.lock of openminion v{version}",
        f"# (commit {RELEASES[version]['commit']}) for CPython 3.12 on Linux x86_64.",
        "# Install with: pip install --require-hashes --no-deps --only-binary=:all: -r <this file>",
    ]
    sys.stdout.write("\n".join(header + build(lock, version)) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
