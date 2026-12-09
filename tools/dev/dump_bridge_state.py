"""Что мост записал в свою базу: последние события, ходы, команды.

Запуск (на ПК, рядом с репозиторием моста):

    python tools/dev/dump_bridge_state.py <путь к sim.sqlite3>

Печатает таблицы и по несколько последних строк в каждой. Нужен, когда в
игре «ничего не происходит» и непонятно, на каком шаге это застряло:
движок не отправил событие, режиссёр не сделал ход или валидатор отсёк
команды.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    db = Path(argv[1] if len(argv) > 1 else ".cache/sim.sqlite3")
    if not db.exists():
        print(f"нет файла {db}")
        return 1

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    tables = [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' order by name")]

    print(f"db={db}")
    print("tables:", ", ".join(tables))

    for t in tables:
        cols = [r[1] for r in con.execute(f"pragma table_info({t})")]
        try:
            rows = list(con.execute(f"select * from {t} order by rowid desc limit 5"))
        except sqlite3.Error as exc:  # без rowid таблица — не наша проблема
            print(f"--- {t}: {exc}")
            continue
        print(f"--- {t} ({len(rows)} строк, колонки: {', '.join(cols)})")
        for r in rows:
            shown = {k: r[k] for k in r.keys()}
            text = ", ".join(f"{k}={shown[k]!r}" for k in shown)
            print("   ", text[:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
