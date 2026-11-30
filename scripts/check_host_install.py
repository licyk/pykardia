"""Exercise the published host extras in fresh environments using the built wheels."""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
import venv
from pathlib import Path


def main() -> None:
    """Check the base, Python host, native host, both backends and a broken native install."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("main_dist", type=Path)
    parser.add_argument("native_dist", type=Path)
    args = parser.parse_args()
    (wheel,) = args.main_dist.glob("pykardia-*-py3-none-any.whl")
    root = Path(__file__).resolve().parents[1]
    test = root / "tests/hmr/test_wasm_limits.py"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        for extra in ("", "host", "host-native"):
            env = work / (extra or "base")
            venv.EnvBuilder(with_pip=True).create(env)
            binary = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            pip = [
                str(binary),
                "-m",
                "pip",
                "install",
                "--find-links",
                str(args.native_dist.resolve()),
            ]
            package = str(wheel.resolve())
            subprocess.run(pip + [f"{package}[{extra}]" if extra else package], check=True)
            subprocess.run(
                [
                    str(binary),
                    "-I",
                    "-c",
                    """
import sys
from importlib.util import find_spec
import pykardia
extra = sys.argv[1]
assert bool(find_spec("wasmtime")) == (extra == "host")
assert bool(find_spec("pykardia_wasm_native")) == (extra == "host-native")
assert bool(find_spec("watchdog")) == bool(extra)
""",
                    extra,
                ],
                cwd=work,
                check=True,
            )
            if not extra:
                continue
            check = [
                str(binary),
                "-I",
                "-m",
                "unittest",
                "discover",
                "-s",
                str(test.parent),
                "-p",
                test.name,
                "-v",
            ]
            subprocess.run(check, cwd=work, check=True)
            if extra == "host-native":
                subprocess.run(pip + [f"{package}[host]"], check=True)
                subprocess.run(check, cwd=work, check=True)
                extension = subprocess.check_output(
                    [
                        str(binary),
                        "-I",
                        "-c",
                        "from pykardia_wasm_native import _wasm; print(_wasm.__file__)",
                    ],
                    text=True,
                )
                # Exercise the import failure in a fresh interpreter after unloading the DLL.
                Path(extension.strip()).unlink()
                broken = subprocess.run(
                    [str(binary), "-I", "-c", "import pykardia.hmr"],
                    cwd=work,
                    capture_output=True,
                    text=True,
                )
                assert (
                    broken.returncode
                    and "Installed pykardia-wasm-native could not load" in broken.stderr
                )


if __name__ == "__main__":
    main()
