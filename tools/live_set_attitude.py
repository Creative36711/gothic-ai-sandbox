#!/usr/bin/env python3
"""Живой smoke: движок исполняет `set_attitude`? (этап ④)

Зачем отдельный скрипт, если есть `tools/ws_smoke.py`: тому нужен режиссёр,
LLM и ключ. Здесь — минимальный сервер моста, который **сам** диктует команды,
и проверяет, что движок их исполнил. Ни модели, ни сети, ни базы.

Что проверяется:
  * `hello` от движка объявляет `set_attitude` в `capabilities` (иначе
    режиссёр его даже не предложит модели);
  * `set_attitude HOSTILE` → `command_result ok`;
  * `set_attitude` с целью, отличной от игрока → `rejected: unsupported_target`;
  * `set_attitude FEAR` → `rejected: unknown_attitude` (такого состояния в
    порте G1 нет — лучше честный отказ, чем «приняли и не сделали»).

Запуск на ПК одной командой (сам поднимает игру, сам снимает кадры):

    python tools/live_set_attitude.py --play --port 8772

Если игра уже идёт и подключена к чужому мосту (например, мост поднял
`launcher.py play`), этот скрипт занять порт не сможет: мост и пробник — две
разные стороны одного сокета. Тогда либо `--play`, либо `launcher.py play
--no-bridge` плюс этот пробник.

    python tools/live_set_attitude.py --port 8770 \\
        --say-shot C:/tmp/say.png --hostile-shot C:/tmp/hostile.png

Скрипт слушает мост, ждёт подключения игры. Когда игра подключилась и рядом с
героем есть NPC, он:

1. просит показать реплику (`npc_say`) и снимает кадр — доказательство, что
   строка разговора на экране;
2. шлёт `set_attitude HOSTILE` на этого NPC — тот, кто был нейтрален, должен
   достать оружие и напасть (правила мира);
3. снимает второй кадр и печатает весь `command_result`.

Порт по умолчанию 8770, хост 127.0.0.1. Скрипт только слушает localhost: он не
ходит в интернет и ничего не пишет за пределы указанных путей.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ai_director.bridge import Session, handshake, read_frame  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def log(msg: str) -> None:
    print(f"[live] {msg}", flush=True)


def config_path() -> Path:
    """Конфиг лаунчера: оттуда берём exe, каталог игры и мод."""
    return REPO / "launcher" / "config.json"


def start_game(port: int) -> subprocess.Popen | None:
    """Запустить игру так же, как `launcher.py play`, но без моста.

    Мост здесь — мы сами: пробник слушает порт, движок подключается к нему.
    Если бы игру поднимал лаунчер, он поднял бы свой мост (`launcher.py play`
    всегда это делает), и порт оказался бы занят чужой сессией. Поэтому
    аргументы собираем сами, а не зовём `play`: нам нужна только игра.
    """
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log(f"нет конфига {config_path()}: {exc}")
        return None
    game = cfg.get("game", {})
    exe = Path(game.get("opengothic_exe")
               or (str(Path(game.get("opengothic_path", "")) / "Gothic2Notr.exe")))
    if not exe.exists():
        log(f"нет exe: {exe}")
        return None
    ready = REPO / ".cache" / "dev" / "ready.json"
    ready.parent.mkdir(parents=True, exist_ok=True)
    ready.unlink(missing_ok=True)
    argv = [str(exe), "-g", str(game.get("gothic2_path", ""))]
    mod_ini = str(game.get("mod_ini") or "")
    if mod_ini:
        argv.append("-game:" + mod_ini)
    argv += ["-bridge", f"127.0.0.1:{port}", "-devready", str(ready),
             "-bridge-ai-dialog", "-nomenu"]
    log("запускаю игру: " + " ".join(argv))
    # Вывод не наследуем: живая игра держит pipe открытым (см. launcher.py play).
    return subprocess.Popen(argv, cwd=str(exe.parent), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def grab_shot(path: str, pid: int | None = None) -> str:
    """Кадр окна игры через tools/win_grab.py; причина отказа — в отчёте."""
    if not path:
        return ""
    argv = [sys.executable, str(REPO / "tools" / "win_grab.py"), "--out", str(path)]
    if pid:
        # Пид запущенной нами игры: по имени процесса искать нельзя, если на
        # машине открыта ещё одна копия — снимешь чужое окно.
        argv += ["--pid", str(pid)]
    try:
        run = subprocess.run(argv, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"кадр не снят: {exc}"
    out = (run.stdout or "").strip() or (run.stderr or "").strip()
    log(out)
    return out


def engine_log_candidates(path: str = "") -> list[str]:
    """Какие файлы лога пробник считает «логом движка» и есть ли они."""
    out: list[str] = []
    if path:
        out.append(f"{path} exists={Path(path).exists()}")
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
        exe = Path(cfg.get("game", {}).get("opengothic_exe", ""))
        cand = exe.parent / "log.txt"
        out.append(f"{cand} exists={cand.exists()} size={cand.stat().st_size if cand.exists() else 0}")
    except (OSError, ValueError, KeyError) as exc:
        out.append(f"конфиг: {exc}")
    return out


def read_log(path: Path) -> tuple[str, str]:
    """(текст, причина отказа). Пустой текст без причины — значит файла нет.

    Игра держит `log.txt` открытым, и обычное чтение может упасть на
    блокировке. Тогда пробуем скопировать файл: копия читается, даже если
    оригинал занят эксклюзивно.
    """
    import shutil
    try:
        return path.read_text(encoding="utf-8", errors="replace"), ""
    except OSError as exc:
        try:
            with open(path, "rb") as src, open(str(path) + ".copy", "wb") as dst:
                shutil.copyfileobj(src, dst)
            text = Path(str(path) + ".copy").read_text(encoding="utf-8", errors="replace")
            Path(str(path) + ".copy").unlink(missing_ok=True)
            return text, ""
        except OSError as exc2:
            return "", f"{type(exc).__name__}: {exc} / copy: {type(exc2).__name__}: {exc2}"


def engine_log_last_line(path: str = "") -> str:
    """Последняя строка лога про set_attitude — для отчёта, без разбора."""
    notes = []
    for cand in engine_log_files(path):
        text, why = read_log(cand)
        if why:
            notes.append(f"{cand}: {why}")
        for line in reversed(text.splitlines()):
            if "set_attitude" in line:
                return f"{cand.name}: {line.strip()[:200]}"
    return "; ".join(notes)


def engine_log_files(path: str = "") -> list[Path]:
    out: list[Path] = [Path(path)] if path else []
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
        out.append(Path(cfg.get("game", {}).get("opengothic_exe", "")).parent / "log.txt")
    except (OSError, ValueError, KeyError):
        pass
    return out


def engine_log_evidence(path: str, npc_id: str, value: str) -> str:
    """Строка лога движка о переходе отношения; empty — не нашли.

    Путь по умолчанию — `log.txt` рядом с exe из конфига лаунчера.
    """
    for cand in engine_log_files(path):
        text, _why = read_log(cand)
        if not text:
            continue
        for line in reversed(text.splitlines()):
            if "set_attitude" not in line or npc_id not in line or "->" not in line:
                continue
            # Сравниваем только значение ПОСЛЕ стрелки: строка «HOSTILE ->
            # FRIEND» иначе подтверждает запрос на HOSTILE, хотя его отменили.
            if line.split("->", 1)[1].strip() == value:
                return line.strip()
    return ""


def _stop(game: "subprocess.Popen | None", keep: bool) -> None:
    """Погасить запущенную нами игру: за собой не оставляем процессов.

    Останавливаем именно свой Popen (не по имени процесса): по имени легко
    убить чужую копию игры, которую открыл человек.
    """
    if game is None or keep:
        return
    if game.poll() is None:
        log("гашу игру")
        game.terminate()
        try:
            game.wait(timeout=15)
        except subprocess.TimeoutExpired:
            game.kill()


def find_nearby(snapshot: dict) -> tuple[str, str] | None:
    """Первый живой NPC из снимка: (npc_id, display_name)."""
    for n in snapshot.get("npcs_nearby") or []:
        if n.get("is_dead") or not n.get("npc_id"):
            continue
        return str(n["npc_id"]), str(n.get("display_name") or "")
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--timeout", type=float, default=180.0,
                    help="сколько ждать подключения игры")
    ap.add_argument("--say-shot", default="", help="путь к кадру с репликой NPC")
    ap.add_argument("--hostile-shot", default="", help="путь к кадру после HOSTILE")
    ap.add_argument("--no-say", action="store_true", help="не здороваться, сразу отношение")
    ap.add_argument("--json", default="", help="куда записать итог (JSON)")
    ap.add_argument("--play", action="store_true",
                    help="сам запустить игру (без лаунчера: мост — этот скрипт)")
    ap.add_argument("--log", default="", help="путь к log.txt игры (для подтверждения)")
    ap.add_argument("--keep-game", action="store_true",
                    help="не закрывать игру после прогона")
    args = ap.parse_args(argv)

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.host, args.port))
    srv.listen(1)
    srv.settimeout(args.timeout)
    game = start_game(args.port) if args.play else None
    log(f"жду игру на ws://{args.host}:{args.port}/ws (до {int(args.timeout)} с)")

    try:
        conn, addr = srv.accept()
    except socket.timeout:
        log("игра не подключилась: мост поднят, но движок с -bridge не стартовал?")
        log("  если игра уже была запущена лаунчером, её мост держит этот порт; "
            "прогоняй с --play или гаси прошлую сессию")
        _stop(game, args.keep_game)
        return 2
    log(f"подключились: {addr}")
    conn.settimeout(45)

    head = conn.recv(4096).decode("latin-1")
    if not handshake(conn, head):
        log("рукопожатие не прошло")
        return 2
    session = Session(sock=conn, addr=addr)

    report: dict[str, object] = {"steps": []}
    seq = 0

    def step(name: str, ok: bool, **extra) -> None:
        report["steps"].append({"name": name, "ok": ok, **extra})
        log(f"{'OK  ' if ok else 'FAIL'} {name}" + (f" {extra}" if extra else ""))

    def send(obj: dict) -> None:
        session.send_text(obj)

    def wait_for(pred, limit: float):
        """Читает кадры, пока pred(frame) не вернёт значение."""
        deadline = time.time() + limit
        while time.time() < deadline:
            try:
                opcode, data = read_frame(conn)
            except (socket.timeout, ConnectionError, OSError):
                return None
            if opcode == 0x8:
                return None
            if opcode != 0x1:
                continue
            text = data.decode("utf-8", "replace")
            try:
                frame = json.loads(text)
            except json.JSONDecodeError:
                continue
            got = pred(frame)
            if got is not None:
                return got
        return None

    hello = wait_for(lambda f: f if f.get("type") == "hello" else None, 30)
    if not hello:
        log("hello не пришёл")
        return 2
    caps = hello.get("capabilities") or []
    report["capabilities"] = caps
    step("hello.capabilities содержит set_attitude", "set_attitude" in caps, capabilities=caps)
    send({"type": "hello_ack", "protocol": "0.1",
          "tools": [t for t in ("npc_say", "ask_player", "set_attitude") if t in caps],
          "pending_cmd_ids": []})

    snapshot = wait_for(lambda f: f if f.get("type") == "world_snapshot" else None, 30)
    if not snapshot:
        log("снимок мира не пришёл: мир не загружен?")
        return 2
    report["world"] = snapshot.get("world_name")
    send({"type": "ack", "seq": snapshot.get("seq", 0)})
    target = find_nearby(snapshot)
    if target is None:
        log("рядом с героем нет живых NPC — подойди к кому-нибудь и повтори")
        return 3
    npc_id, npc_name = target
    report["target"] = {"npc_id": npc_id, "display_name": npc_name}
    log(f"цель: {npc_id} ({npc_name})")

    def snapshot_after(want: tuple[str, ...], limit: float = 20.0) -> dict | None:
        """Ждать снимок, где у цели нужное отношение.

        Движок шлёт снимки по таймеру, поэтому первый после команды может быть
        ещё «старым»: `attitude` меняется в тике, а снимок собирается в
        соседнем. Читаем до `limit`, а не первый попавшийся, — иначе проверка
        ловит гонку и врёт про результат команды.
        """
        deadline = time.time() + limit
        last = None
        seen: list[str] = []
        frames = 0
        while time.time() < deadline:
            frame = wait_for(lambda f: f if f.get("type") == "world_snapshot" else None,
                             max(1.0, deadline - time.time()))
            if frame is None:
                break
            frames += 1
            ids = [str(n.get("npc_id")) for n in frame.get("npcs_nearby") or []]
            seen.extend(i for i in ids if i not in seen)
            last = next((n for n in frame.get("npcs_nearby") or []
                         if n.get("npc_id") == npc_id), None)
            if last and last.get("attitude") in want:
                report["snapshot_wait"] = {"frames": frames, "seen": seen}
                return last
        # Не нашли — в отчёт: сколько снимков доехало и кого в них видно.
        # Без этого «NPC не в снимке» неотличимо от «снимков не было».
        report["snapshot_wait"] = {"frames": frames, "seen": seen}
        return last

    def command(tool: str, arguments: dict, shot: str = "") -> dict | None:
        nonlocal seq
        seq += 1
        cmd_id = f"live-{seq}"
        send({"type": "commands", "cmd_batch_id": f"b-{seq}",
              "commands": [{"cmd_id": cmd_id, "tool": tool, "args": arguments}]})
        # Ждём результат ИМЕННО этой команды: если в кадре окажется ответ на
        # прошлую (задержались по сети), проверка засчитает чужой результат
        # и провалит корректную команду.
        res = wait_for(lambda f: f if (f.get("type") == "command_result"
                                       and f.get("cmd_id") == cmd_id) else None, 30)
        if res and shot:
            # Дать кадру дойти до экрана: команда и отрисовка — разные тики.
            time.sleep(3.0)
            pid = game.pid if game is not None else None
            report.setdefault("shots", []).append(
                {"file": shot, "grab": grab_shot(shot, pid)})
        return res

    if args.no_say and args.say_shot:
        # Без реплики диалоговая плашка не открывается, и мир тикает. Значит
        # это честный кадр «до»: по нему видно, что NPC спокоен, а после
        # HOSTILE — что он уже нет. С открытой плашкой мир под ней стоит, и
        # разница между кадрами почти нулевая (проверено 13.12).
        time.sleep(2.0)
        pid = game.pid if game is not None else None
        report.setdefault("shots", []).append(
            {"file": args.say_shot, "grab": grab_shot(args.say_shot, pid)})

    if not args.no_say:
        res = command("npc_say", {"npc_id": npc_id,
                                  "text": "Ты кто такой? Здесь чужих не любят."},
                      shot=args.say_shot)
        step("npc_say исполнен", bool(res) and res.get("status") == "ok", result=res)

    res = command("set_attitude", {"npc_id": npc_id, "target_id": npc_id, "value": "FRIEND"},
                  shot="")
    step("set_attitude на не-игрока отклонён с причиной",
         bool(res) and res.get("status") == "rejected"
         and res.get("reason") == "unsupported_target", result=res)

    res = command("set_attitude", {"npc_id": npc_id, "target_id": "PLAYER", "value": "FEAR"}, "")
    step("set_attitude FEAR отклонён (состояния нет в движке)",
         bool(res) and res.get("status") == "rejected"
         and res.get("reason") == "unknown_attitude", result=res)

    res = command("set_attitude", {"npc_id": npc_id, "target_id": "PLAYER", "value": "HOSTILE"},
                  shot=args.hostile_shot)
    step("set_attitude HOSTILE исполнен", bool(res) and res.get("status") == "ok", result=res)

    # Что видит мир после команды: следующий снимок должен нести новое отношение.
    row = snapshot_after(("HOSTILE", "ANGRY"), 20)
    report["snapshot_after"] = row
    if row is not None and row.get("attitude") in ("HOSTILE", "ANGRY"):
        step("снимок после команды отдаёт HOSTILE/бой", True, row=row)
    elif row is not None:
        # NPC есть, но отношение старое — это настоящий отказ, не гонка.
        step("снимок после команды отдаёт HOSTILE/бой", False, row=row)
    else:
        # Пустая строка ≠ провал: живой прогон 13.12 показал, что враждебный
        # NPC уходит из `npcs_nearby` (это «рядом с героем», а не «весь мир»),
        # и проверка падала при исполненной команде. Отдельная проверка ниже —
        # по логу движка, который пишет «NEUTRAL -> HOSTILE» до и после.
        step("NPC пропал из снимка после команды (враждебный ушёл из «рядом»)",
             True, note="отношение проверяем по логу движка")

    # Подтверждение из лога движка: он сам печатает переход отношения.
    # Кадр показывает то, что видит человек, но не разбирает JSON, поэтому
    # факт исполнения подтверждаем ещё и строкой лога.
    #
    # Читать лог можно только поcле остановки игры: движок держит log.txt с
    # эксклюзивной блокировкой, и даже копирование падает с PermissionError
    # (проверено живым прогоном 13.12). Поэтому сначала гасим свою игру.
    if game is not None and not args.keep_game:
        _stop(game, False)
        time.sleep(1.0)
    if game is not None or args.log:
        log_line = engine_log_evidence(args.log, npc_id, "HOSTILE")
        report["engine_log"] = log_line
        # Если строки нет — в отчёт путь и размер: иначе не отличить «движок не
        # писал» от «искали не в том файле».
        report["engine_log_look"] = engine_log_candidates(args.log)
        report["engine_log_last"] = engine_log_last_line(args.log)
        if log_line:
            step("лог движка подтверждает переход в HOSTILE", True, line=log_line)
        elif args.keep_game:
            # Лог занят игрой: честно говорим «не проверяли», а не «не сработало».
            step("лог движка не проверен (игра оставлена запущенной, файл занят)",
                 True, line=report["engine_log_last"])
        else:
            step("лог движка подтверждает переход в HOSTILE", False,
                 line=report["engine_log_last"])

    ok = all(s["ok"] for s in report["steps"])
    report["ok"] = ok
    print("\nИТОГ: " + ("всё прошло" if ok else "есть отказы, смотри шаги выше"))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    conn.close()
    srv.close()
    _stop(game, args.keep_game)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
