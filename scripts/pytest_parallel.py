from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
TEST_GROUPS = {
    "core": ("tests/unit", "tests/integration"),
    "nonebot": ("tests/nonebot",),
}
CHIFFON_FONTS = Path("src/plugins/chiffon_bot/shared/render_templates/fonts")
PRICONNE_FONT = Path("src/plugins/priconne/fonts/SourceHanSansCN-Medium.otf")


def _working_tree_files() -> list[Path]:
    tracked = subprocess.check_output(["git", "ls-files", "--recurse-submodules", "-z"], cwd=ROOT)
    added = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard", "-z", "--", "src", "tests", "scripts", "tools", "web", "deploy"],
        cwd=ROOT,
    )
    paths = {Path(os.fsdecode(item)) for item in (tracked + added).split(b"\0") if item}
    files = []
    for path in sorted(paths):
        if path.parts[0] == "data":
            continue
        if path.name == ".env" or (path.name.startswith(".env.") and not path.name.endswith(".example")):
            continue
        source = ROOT / path
        if source.is_file() or source.is_symlink():
            files.append(path)
    return files


def _dejavu_font() -> Path:
    matplotlib = find_spec("matplotlib")
    if matplotlib is None or matplotlib.origin is None:
        raise SystemExit("Install the project dependencies with uv sync --group dev.")
    return Path(matplotlib.origin).parent / "mpl-data/fonts/ttf/DejaVuSans.ttf"


def _prepare_workspace(workspace: Path, files: list[Path], dejavu: Path) -> None:
    for path in files:
        destination = workspace / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, destination, follow_symlinks=False)

    # The render tests need file-backed fonts even on a minimal development host.
    shutil.copyfile(dejavu, workspace / "DejaVuSans.ttf")
    priconne = workspace / PRICONNE_FONT
    if not priconne.is_file():
        priconne.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(workspace / CHIFFON_FONTS / "思源黑体CN-Bold.otf", priconne)


def _worker_environment(folder: Path, workspace: Path) -> dict[str, str]:
    data = folder / "xdg-data"
    cache = folder / "xdg-cache"
    config = folder / "xdg-config"
    return dict(
        os.environ,
        PYTHONPATH=str(workspace),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONIOENCODING="utf-8",
        XDG_DATA_HOME=str(data),
        XDG_CACHE_HOME=str(cache),
        XDG_CONFIG_HOME=str(config),
        MPLCONFIGDIR=str(folder / "matplotlib"),
        LOCALSTORE_DATA_DIR=str(data / "nonebot2"),
        LOCALSTORE_CACHE_DIR=str(cache / "nonebot2"),
        LOCALSTORE_CONFIG_DIR=str(config / "nonebot2"),
    )


def _terminate(process: subprocess.Popen, *, force: bool = False) -> None:
    if os.name == "posix":
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
    elif force:
        process.kill()
    else:
        process.terminate()


def _stop_workers(processes: list[subprocess.Popen]) -> None:
    running = [process for process in processes if process.poll() is None]
    for process in running:
        _terminate(process)
    for process in running:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _terminate(process, force=True)
            process.wait()


def _run_parallel() -> int:
    files = _working_tree_files()
    dejavu = _dejavu_font()
    plan = ROOT / "docs" / "plan"
    plan.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="pytest-", dir=plan) as directory:
        root = Path(directory)
        print("Preparing isolated pytest workspaces", flush=True)
        for name in TEST_GROUPS:
            _prepare_workspace(root / name / "project", files, dejavu)

        workers: dict[str, subprocess.Popen] = {}
        try:
            for name, paths in TEST_GROUPS.items():
                folder = root / name
                workspace = folder / "project"
                print(f"[{name}] Running {' '.join(paths)}", flush=True)
                with (folder / "pytest.log").open("w", encoding="utf-8") as output:
                    workers[name] = subprocess.Popen(
                        [sys.executable, "-m", "pytest", *paths, "-q", "-rs", f"--basetemp={folder / 'tmp'}"],
                        cwd=workspace,
                        env=_worker_environment(folder, workspace),
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        start_new_session=os.name == "posix",
                    )

            exit_code = 0
            for name, process in workers.items():
                status = process.wait()
                print(f"\n[{name}] pytest exit {status}", flush=True)
                log = root / name / "pytest.log"
                print(log.read_text(encoding="utf-8", errors="replace"), end="", flush=True)
                exit_code = exit_code or status
            return exit_code
        finally:
            _stop_workers(list(workers.values()))


def main() -> int:
    argparse.ArgumentParser(description="Run the DreamRain-Bot test suite in two isolated processes.").parse_args()
    started = perf_counter()
    try:
        status = _run_parallel()
    except KeyboardInterrupt:
        print("Parallel pytest interrupted", file=sys.stderr)
        return 130
    print(f"Parallel pytest finished in {perf_counter() - started:.2f}s", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
