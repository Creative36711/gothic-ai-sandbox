# -*- coding: utf-8 -*-
"""Окно оркестратора на ПК.

Запуск:  python window.py

Что делает:
  * держит состояние процесса (Supabase) и рисует промпт текущей роли;
  * АВТОМАТИЧЕСКИ кладёт промпт в буфер обмена при каждом обновлении —
    человек открывает arena.ai и жмёт Paste; кнопка «Скопировать» — повторно;
  * кнопка «Обработать результат» двигает state machine по данным,
    которые записала завершившаяся сессия (план/статус карточки/вердикт/final);
  * опрашивает состояние раз в 5 секунд: сессия в Arena записала данные —
    окно само перерисовалось и перекопировало следующий промпт.
"""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Dict, Optional

import engine
import prompts
import store

POLL_MS = 5000

PHASE_TITLE = {
    "idle": "Фаза: план миссии (вставь промпт Ревьюеру)",
    "await_plan": "Фаза: план получен — проверка движком",
    "await_exec": "Фаза: исполнение карточки",
    "await_audit": "Фаза: независимый аудит",
    "await_arbiter": "Фаза: спор — арбитр",
    "await_final": "Фаза: финальная приёмка",
    "blocked": "Фаза: ЗАБЛОКИРОВАНО",
    "done": "Фаза: миссия принята",
}


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.cfg = store.load_config()
        try:
            self.store = store.make_store(self.cfg)
        except store.StoreError as exc:
            messagebox.showerror("Конфигурация", str(exc))
            raise
        self.state: Optional[Dict[str, Any]] = None
        self.last_updated: Optional[str] = None
        self._build()
        self.refresh(force=True)
        root.after(POLL_MS, self.poll)

    # ------------------------------------------------------------------ UI -- #
    def _build(self) -> None:
        self.root.title("Gothic AI — оркестратор процесса")
        self.root.geometry("980x760")
        self.root.minsize(760, 560)

        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        self.status_var = tk.StringVar(value="загрузка…")
        ttk.Label(top, textvariable=self.status_var, font=("Segoe UI", 11, "bold")).pack(
            side="left"
        )

        goal_row = ttk.Frame(self.root, padding=(10, 0))
        goal_row.pack(fill="x")
        ttk.Label(goal_row, text="Цель миссии:").pack(side="left")
        self.goal_var = tk.StringVar(value=self.cfg.get("mission_goal", ""))
        ttk.Entry(goal_row, textvariable=self.goal_var).pack(
            side="left", fill="x", expand=True, padx=(6, 0)
        )
        self.goal_var.trace_add("write", self._on_goal_changed)

        btns = ttk.Frame(self.root, padding=(10, 8))
        btns.pack(fill="x")
        self.copy_btn = ttk.Button(btns, text="📋 Скопировать промпт", command=self.copy_prompt)
        self.copy_btn.pack(side="left")
        self.process_btn = ttk.Button(btns, text="⚙ Обработать результат", command=self.process)
        self.process_btn.pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="🔄 Обновить", command=lambda: self.refresh(force=True)).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(btns, text="➕ Новый цикл", command=self.new_cycle).pack(side="left", padx=(8, 0))
        self.flash_var = tk.StringVar(value="")
        ttk.Label(btns, textvariable=self.flash_var, foreground="#2e7d32").pack(
            side="right", padx=4
        )

        body = ttk.PanedWindow(self.root, orient="vertical")
        body.pack(fill="both", expand=True, padx=10, pady=(0, 4))

        prompt_frame = ttk.LabelFrame(body, text="Промпт для вставки в Arena (скопирован в буфер)")
        body.add(prompt_frame, weight=3)
        self.prompt_text = tk.Text(
            prompt_frame, wrap="word", font=("Consolas", 10), state="disabled"
        )
        self.prompt_text.pack(fill="both", expand=True, padx=4, pady=4)

        log_frame = ttk.LabelFrame(body, text="Журнал процесса")
        body.add(log_frame, weight=1)
        self.log_text = tk.Text(log_frame, wrap="word", font=("Consolas", 9), state="disabled", height=8)
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

        self.root.bind("<Control-c>", lambda _e: self.copy_prompt())

    def _on_goal_changed(self, *_a: Any) -> None:
        self.cfg["mission_goal"] = self.goal_var.get()
        if self.state is not None and self.state.get("phase") in ("idle", "await_plan"):
            self.render_prompt(autocopy=False)

    # ------------------------------------------------------------- действия #
    def copy_prompt(self) -> None:
        text = self._current_prompt()
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        import datetime

        self.flash_var.set("скопировано " + datetime.datetime.now().strftime("%H:%M:%S"))

    def _current_prompt(self) -> str:
        if self.state is None:
            return ""
        return prompts.render(self.state, self.cfg)

    def render_prompt(self, autocopy: bool = True) -> None:
        text = self._current_prompt()
        self.prompt_text.configure(state="normal")
        self.prompt_text.delete("1.0", "end")
        self.prompt_text.insert("1.0", text)
        self.prompt_text.configure(state="disabled")
        self._render_status()
        self._render_log()
        if autocopy and text:
            self.copy_prompt()

    def _render_status(self) -> None:
        st = self.state or {}
        phase = st.get("phase", "?")
        bits = [PHASE_TITLE.get(phase, phase)]
        mission = st.get("mission") or {}
        if mission.get("id"):
            bits.append(f"миссия {mission.get('id')}: {mission.get('title', '')}")
        if st.get("current"):
            bits.append(f"карточка {st['current']}")
            bits.append(f"попытка {st.get('attempt', 1)}/{st.get('attempts_max', 3)}")
        self.status_var.set("  |  ".join(bits))
        self.process_btn.configure(state="normal" if phase not in ("blocked",) else "normal")

    def _render_log(self) -> None:
        st = self.state or {}
        lines = []
        for entry in (st.get("log") or [])[-40:]:
            lines.append(f"{entry.get('at','')}  {entry.get('event','')}  {entry.get('note','')}")
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", "\n".join(lines))
        self.log_text.configure(state="disabled")

    def refresh(self, force: bool = False) -> None:
        try:
            snap = self.store.get_state()
        except store.StoreError as exc:
            self.status_var.set(f"Ошибка хранилища: {exc}")
            return
        if force or snap.get("updated_at") != self.last_updated:
            self.last_updated = snap.get("updated_at")
            self.state = snap["value"]
            # цель из состояния (её записал план) — показываем в поле
            mission = self.state.get("mission") or {}
            if mission.get("goal") and not self.goal_var.get():
                self.goal_var.set(mission["goal"])
            self.render_prompt(autocopy=True)

    def poll(self) -> None:
        try:
            self.refresh(force=False)
        finally:
            self.root.after(POLL_MS, self.poll)

    def _save(self, by: str, event: str, note: str = "") -> None:
        engine.log(self.state, event, note)
        self.store.save_state(self.state, by)
        try:
            self.store.add_event(event, {"note": note, "phase": self.state.get("phase")})
        except store.StoreError:
            pass  # события — вспомогательный журнал, не критичны
        self.last_updated = None  # принять своё же состояние при следующем опросе
        self.render_prompt(autocopy=True)

    def process(self) -> None:
        """Кнопка «Обработать результат»: переход по данным из Supabase."""
        if self.state is None:
            self.refresh(force=True)
            if self.state is None:
                return
        st = self.state
        phase = st.get("phase")
        try:
            if phase == "idle":
                if not st.get("plan"):
                    raise engine.ProcessError(
                        "нет plan — вставь промпт Ревьюеру и дождись записи в process_state"
                    )
                st["phase"] = "await_plan"
                engine.apply_plan(st)  # валидация; при ошибках лог + остаёмся в await_plan
            elif phase == "await_plan":
                engine.apply_plan(st)
            elif phase == "await_exec":
                engine.apply_exec_done(st)
            elif phase in ("await_audit", "await_arbiter"):
                mission_id = (st.get("mission") or {}).get("id", "")
                verdict = self.store.latest_verdict(mission_id, st.get("current", ""), st.get("attempt", 1))
                if not verdict:
                    raise engine.ProcessError(
                        "вердикт не найден: сессия должна вставить строку в process_verdicts"
                    )
                findings = verdict.get("findings")
                if not isinstance(findings, str):
                    findings = json.dumps(findings, ensure_ascii=False)
                engine.apply_verdict(
                    st,
                    verdict.get("verdict", ""),
                    findings=findings,
                    evidence=str(verdict.get("evidence") or ""),
                )
            elif phase == "await_final":
                final = st.get("final")
                if not final:
                    raise engine.ProcessError(
                        "финальная сессия не записала value.final — перечитай промпт приёмки"
                    )
                engine.apply_final(st, bool(final.get("accepted")), str(final.get("note") or ""))
            elif phase in ("blocked", "done"):
                raise engine.ProcessError("цикл завершён — нажми «Новый цикл»")
            else:
                raise engine.ProcessError(f"нет обработки для фазы {phase}")
        except engine.ProcessError as exc:
            engine.log(st, "rejected", str(exc))
            self.store.save_state(st, "orchestrator")
            self.render_prompt(autocopy=False)
            messagebox.showinfo("Не выполнено", str(exc))
            return
        except store.StoreError as exc:
            messagebox.showerror("Хранилище", str(exc))
            return
        self._save("orchestrator", f"transition:{phase}->{st.get('phase')}")

    def new_cycle(self) -> None:
        if self.state is None:
            return
        if not messagebox.askyesno(
            "Новый цикл",
            "Сбросить состояние в idle и начать новую миссию?\n"
            "Текущее состояние уйдёт в журнал событий.",
        ):
            return
        try:
            self.store.add_event("reset_snapshot", {"state": self.state})
        except store.StoreError:
            pass
        self.state = engine.reset(self.state)
        self.store.save_state(self.state, "orchestrator")
        self.last_updated = None
        self.render_prompt(autocopy=True)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
