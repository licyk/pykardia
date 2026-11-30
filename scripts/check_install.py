"""Install both distribution artifacts into clean environments and exercise public entry points."""

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

import async_timeout


async def cli(command: list[str], directory: Path, environment: dict[str, str]) -> None:
    """Load a real WAT example with no source tree or Cargo in the runtime search path."""
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=directory,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    output: list[str] = []
    try:
        assert process.stdout is not None
        async with async_timeout.timeout(15):
            while True:
                line = (await process.stdout.readline()).decode()
                output.append(line)
                if "hello from wasm" in line:
                    break
                if not line:
                    raise RuntimeError("installed CLI failed to apply WAT: " + "".join(output))
        await asyncio.sleep(0.15)
        process.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT)
        _, stderr = await asyncio.wait_for(process.communicate(), 10)
        if process.returncode != 0 or stderr:
            raise RuntimeError(f"installed CLI failed: {process.returncode}, {stderr.decode()}")
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()


async def process_guest(python: Path, work: Path, environment: dict[str, str]) -> None:
    """Negotiate the current protocol and call the counter from an installed base package."""
    process = await asyncio.create_subprocess_exec(
        str(python),
        "-I",
        "counter.py",
        cwd=work,
        env=environment,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert process.stdin and process.stdout
    writer, reader = process.stdin, process.stdout

    def send(record: dict[str, object]) -> None:
        """Write a host request or callback reply to the guest."""
        writer.write(json.dumps(record).encode() + b"\n")

    async def request(identity: int, name: str, payload: dict[str, object]) -> object:
        """Complete an export, acknowledging the counter's service registration."""
        send({"id": identity, "export": name, "input": payload})
        output = None
        while True:
            record = json.loads(await reader.readline())
            assert record["id"] == identity, record
            if record.get("call") == "provide":
                send({"seq": record["seq"], "result": None})
            if "output" in record:
                output = json.loads(record["output"])
            if "done" in record:
                assert record["done"] == 0, record
                return output

    try:
        async with async_timeout.timeout(15):
            send({"export": "hello", "input": {"protocol": "kardia-guest/3"}})
            assert json.loads(await reader.readline()) == {"ready": "kardia-guest/3"}
            await request(1, "apply", {"config": {"initial": 4}, "imports": {}})
            assert (
                await request(2, "call", {"key": "counter", "method": "increment", "args": 3}) == 7
            )
            await request(3, "dispose", {})
            writer.close()
            assert await process.wait() == 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def main() -> None:
    """Build isolated Python environments and validate wheel and sdist independently."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    artifacts = [*args.directory.glob("*.whl"), *args.directory.glob("*.tar.gz")]
    if len(artifacts) != 2:
        raise ValueError("expected exactly one wheel and one sdist in the artifact directory")
    for artifact in artifacts:
        with tempfile.TemporaryDirectory(prefix="pykardia-install-") as directory:
            base = Path(directory)
            environment = base / "venv"
            venv.EnvBuilder(with_pip=True, symlinks=sys.platform != "win32").create(environment)
            bin_dir = environment / ("Scripts" if sys.platform == "win32" else "bin")
            python = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
            subprocess.run(
                [str(python), "-m", "pip", "install", str(artifact.resolve())], check=True
            )
            work = base / "work"
            work.mkdir()
            (work / "hello.wat").write_bytes((root / "examples/plugins/hello.wat").read_bytes())
            (work / "pykardia.yml").write_text('- name: "hello.wat"\n')
            (work / "counter.py").write_bytes((root / "examples/guest_counter.py").read_bytes())
            runtime = {
                key: value
                for key, value in os.environ.items()
                if key not in {"PYTHONPATH", "PYTHONHOME"}
            }
            runtime["PATH"] = str(bin_dir)
            runtime["PYTHONNOUSERSITE"] = "1"
            asyncio.run(process_guest(python, work, runtime))
            subprocess.run(
                [
                    str(python),
                    "-I",
                    "-c",
                    """
import importlib.metadata
import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
import zipfile
import pykardia
import pykardia.guest.export
import pykardia.prelude
assert shutil.which("cargo") is None
assert shutil.which("kardia") is None
assert importlib.util.find_spec("kardia") is None
metadata = importlib.metadata.distribution("pykardia")
assert metadata.metadata["Name"] == "pykardia"
base_requirements = [r for r in metadata.requires if ";" not in r]
assert len(base_requirements) == 1 and base_requirements[0].startswith("typing-extensions<")
assert {entry.name for entry in metadata.entry_points if entry.group == "console_scripts"} == {
    "pykardia"
}
assert pathlib.Path(pykardia.__file__).is_relative_to(pathlib.Path(sys.prefix))
assert pykardia.Context().fiber()
for module in ("yaml", "watchdog", "wasmtime", "pykardia_wasm_native", "cffi"):
    assert importlib.util.find_spec(module) is None
assert not {"pykardia.hmr", "pykardia.fs", "pykardia.include"} & sys.modules.keys()
assert importlib.metadata.version("pykardia") == pykardia.__version__
template = pathlib.Path(pykardia.guest.export.__file__).with_name("templates") / "wasm.c"
assert template.is_file()
pykardia.guest.export.export_process(pathlib.Path("counter.py"), "Counter", pathlib.Path("counter"))
pathlib.Path("counter.py").rename("source.py")
with zipfile.ZipFile("counter") as bundle:
    assert b"MIT License" in bundle.read("LICENSES/pykardia-guest-LICENSE-MIT")
    assert b"Apache License" in bundle.read("LICENSES/pykardia-guest-LICENSE-APACHE")
    assert bundle.read("LICENSES/pykardia-NOTICE")
    assert b"Python Software Foundation" in bundle.read("LICENSES/typing_extensions-LICENSE")
guest = subprocess.run(
    [sys.executable, "-I", "-S", "counter"],
    input='{"export":"meta"}\\n{"export":"dispose"}\\n',
    text=True, capture_output=True, check=True, timeout=10,
)
records = [json.loads(line) for line in guest.stdout.splitlines()]
assert [record["done"] for record in records if "done" in record] == [0, 0]
assert json.loads(records[0]["output"])["plugin"]["name"] == "counter"
assert not guest.stderr
print("Installed", pykardia.__version__, pykardia.__file__)
""",
                ],
                cwd=work,
                env=runtime,
                check=True,
            )
            command = str(bin_dir / ("pykardia.exe" if sys.platform == "win32" else "pykardia"))
            for entry in ([command], [str(python), "-m", "pykardia"]):
                missing = subprocess.run(
                    entry, cwd=work, env=runtime, capture_output=True, text=True
                )
                assert missing.returncode == 1 and "pykardia[host]" in missing.stderr
                assert "Traceback" not in missing.stderr
            subprocess.run(
                [str(python), "-m", "pip", "install", f"{artifact.resolve()}[host]"], check=True
            )
            asyncio.run(cli([command], work, runtime))
            asyncio.run(cli([str(python), "-m", "pykardia"], work, runtime))
            with tempfile.TemporaryDirectory(prefix="pykardia-export-") as export_dir:
                export_env = Path(export_dir)
                venv.EnvBuilder(with_pip=True, symlinks=sys.platform != "win32").create(export_env)
                export_python = export_env / bin_dir.name / python.name
                subprocess.run(
                    [str(export_python), "-m", "pip", "install", f"{artifact.resolve()}[export]"],
                    check=True,
                )
                subprocess.run(
                    [
                        str(export_python),
                        "-I",
                        "-m",
                        "pykardia.guest.export",
                        "dylib",
                        "source.py",
                        "Counter",
                        "counter.so",
                    ],
                    cwd=work,
                    check=True,
                )
            print(
                f"Accepted {artifact.name}: imports, process export, licenses, CLI, WAT, SIGINT",
                flush=True,
            )


if __name__ == "__main__":
    main()
