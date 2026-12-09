"""Дым-тест C++-транспорта моста против настоящего `ai_director serve`.

Собирает `engine/integration/bridge_net.cpp` + `bridge_net_probe.cpp` обычным
g++/cl, поднимает мост в режиме `--fake` на свободном порту и проверяет, что
движок получает `hello_ack`.

    python tools/ws_cpp_smoke.py

Тест ничего не пишет в игру и не ходит в сеть: только localhost.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [ROOT / "engine/integration/bridge_net.cpp",
           ROOT / "engine/integration/bridge_net_probe.cpp"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def build(dest: Path) -> Path:
    cxx = os.environ.get("CXX") or shutil.which("g++") or shutil.which("clang++")
    if not cxx:
        raise SystemExit("нет g++/clang++ — собрать пробу нечем")
    exe = dest / ("wsprobe.exe" if os.name == "nt" else "wsprobe")
    cmd = [cxx, "-std=c++17", "-Wall", "-Wextra", *map(str, SOURCES), "-o", str(exe)]
    subprocess.run(cmd, check=True)
    return exe


def wait_health(port: int, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return True
        except OSError:
            time.sleep(0.2)
    return False


def main() -> int:
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        exe = build(Path(tmp))
        server = subprocess.Popen(
            [sys.executable, "-m", "ai_director", "serve", "--fake", "--port", str(port)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            if not wait_health(port):
                print("мост не поднялся:", server.stdout.read()[-800:] if server.stdout else "")
                return 1
            run = subprocess.run([str(exe), "127.0.0.1", str(port), "/ws", "4"],
                                 capture_output=True, text=True, timeout=30)
            print(run.stdout.strip())
            if run.returncode != 0:
                print("проба вернула", run.returncode, run.stderr.strip())
                return 1
            frames = [ln.split(": ", 1)[1] for ln in run.stdout.splitlines() if ln.startswith("frame ")]
            if not frames:
                print("кадров нет")
                return 1
            first = json.loads(frames[0])
            if first.get("type") != "hello_ack":
                print("первый кадр не hello_ack:", first)
                return 1
            if "npc_say" not in first.get("tools", []):
                print("мост не согласовал npc_say:", first)
                return 1
            print("OK: hello_ack, инструменты:", first.get("tools"))
            return 0
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    raise SystemExit(main())
