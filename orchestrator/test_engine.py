# -*- coding: utf-8 -*-
"""Тесты движка оркестратора. Запуск:  python -m unittest test_engine -v"""
from __future__ import annotations

import unittest

import engine


def make_plan() -> dict:
    return {
        "cards": [
            {
                "id": "C1",
                "title": "Карточка 1",
                "role": "executor",
                "criteria": ["критерий 1"],
                "evidence": ["тест 1"],
                "depends_on": [],
            },
            {
                "id": "C2",
                "title": "Карточка 2",
                "role": "executor",
                "criteria": ["критерий 2"],
                "evidence": ["тест 2"],
                "depends_on": ["C1"],
            },
        ]
    }


def started_state() -> dict:
    st = engine.new_state()
    st["mission"] = {"id": "M1", "title": "Тест", "goal": "цель", "repo": "r", "branch": "b"}
    st["plan"] = make_plan()
    st["phase"] = "await_plan"
    engine.apply_plan(st)
    return st


def mark_review(st: dict) -> None:
    for c in st["plan"]["cards"]:
        if c["id"] == st["current"]:
            c["status"] = "review"


class ValidatePlanTest(unittest.TestCase):
    def test_good_plan(self):
        self.assertEqual(engine.validate_plan(make_plan()), [])

    def test_empty_plan(self):
        self.assertTrue(engine.validate_plan({"cards": []}))
        self.assertTrue(engine.validate_plan(None))

    def test_duplicate_id(self):
        p = make_plan()
        p["cards"][1]["id"] = "C1"
        self.assertTrue(any("дублирующийся" in e for e in engine.validate_plan(p)))

    def test_unknown_dep(self):
        p = make_plan()
        p["cards"][1]["depends_on"] = ["C9"]
        self.assertTrue(any("неизвестный" in e for e in engine.validate_plan(p)))

    def test_self_dep(self):
        p = make_plan()
        p["cards"][0]["depends_on"] = ["C1"]
        self.assertTrue(any("саму себя" in e for e in engine.validate_plan(p)))

    def test_cycle(self):
        p = make_plan()
        p["cards"][0]["depends_on"] = ["C2"]  # C1->C2->C1
        self.assertTrue(any("цикл" in e for e in engine.validate_plan(p)))

    def test_empty_criteria(self):
        p = make_plan()
        p["cards"][0]["criteria"] = []
        self.assertTrue(any("criteria" in e for e in engine.validate_plan(p)))

    def test_bad_role(self):
        p = make_plan()
        p["cards"][0]["role"] = "king"
        self.assertTrue(any("role" in e for e in engine.validate_plan(p)))


class TransitionTest(unittest.TestCase):
    def test_plan_requires_phase(self):
        st = engine.new_state()
        st["plan"] = make_plan()
        with self.assertRaises(engine.ProcessError):
            engine.apply_plan(st)  # phase всё ещё idle

    def test_invalid_plan_stays(self):
        st = engine.new_state()
        st["plan"] = {"cards": []}
        st["phase"] = "await_plan"
        with self.assertRaises(engine.ProcessError):
            engine.apply_plan(st)
        self.assertEqual(st["phase"], "await_plan")
        self.assertTrue(any(e["event"] == "plan_invalid" for e in st["log"]))

    def test_happy_path_two_cards(self):
        st = started_state()
        self.assertEqual(st["phase"], "await_exec")
        self.assertEqual(st["current"], "C1")
        mark_review(st)
        engine.apply_exec_done(st)
        self.assertEqual(st["phase"], "await_audit")
        engine.apply_verdict(st, "pass", findings="ок")
        # C2 зависит от C1 -> следующая карточка
        self.assertEqual(st["phase"], "await_exec")
        self.assertEqual(st["current"], "C2")
        self.assertEqual(st["attempt"], 1)
        mark_review(st)
        engine.apply_exec_done(st)
        engine.apply_verdict(st, "pass", findings="ок")
        self.assertEqual(st["phase"], "await_final")
        engine.apply_final(st, accepted=True, note="принято")
        self.assertEqual(st["phase"], "done")
        self.assertTrue(st["final"]["accepted"])

    def test_rework_increments_attempt(self):
        st = started_state()
        mark_review(st)
        engine.apply_exec_done(st)
        engine.apply_verdict(st, "rework", findings="нашли баг")
        self.assertEqual(st["phase"], "await_exec")
        self.assertEqual(st["attempt"], 2)
        self.assertEqual(st["current"], "C1")

    def test_three_strikes_blocked(self):
        st = started_state()
        for expected_attempt in (1, 2, 3):
            self.assertEqual(st["attempt"], expected_attempt)
            mark_review(st)
            engine.apply_exec_done(st)
            engine.apply_verdict(st, "rework", findings=f"попытка {expected_attempt} не удалась")
        self.assertEqual(st["phase"], "blocked")
        self.assertIn("лимит попыток", st["blocked_reason"])
        # после blocked переходы запрещены
        with self.assertRaises(engine.ProcessError):
            engine.apply_verdict(st, "pass")

    def test_dispute_then_arbiter(self):
        st = started_state()
        mark_review(st)
        engine.apply_exec_done(st)
        engine.apply_verdict(st, "dispute", findings="спор")
        self.assertEqual(st["phase"], "await_arbiter")
        # повторный dispute из арбитра — нельзя
        with self.assertRaises(engine.ProcessError):
            engine.apply_verdict(st, "dispute")
        engine.apply_verdict(st, "pass", findings="арбитр за исполнителя")
        self.assertEqual(st["phase"], "await_exec")  # карточка C1 done, дальше C2
        self.assertEqual(st["current"], "C2")

    def test_arbiter_rework_counts_attempt(self):
        st = started_state()
        mark_review(st)
        engine.apply_exec_done(st)
        engine.apply_verdict(st, "dispute", findings="спор")
        engine.apply_verdict(st, "rework", findings="арбитр за аудитора")
        self.assertEqual(st["attempt"], 2)
        self.assertEqual(st["phase"], "await_exec")

    def test_final_reject_blocked(self):
        st = started_state()
        mark_review(st)
        engine.apply_exec_done(st)
        engine.apply_verdict(st, "pass")
        mark_review(st)
        engine.apply_exec_done(st)
        engine.apply_verdict(st, "pass")
        self.assertEqual(st["phase"], "await_final")
        engine.apply_final(st, accepted=False, note="цель не достигнута")
        self.assertEqual(st["phase"], "blocked")

    def test_exec_done_requires_review(self):
        st = started_state()  # C1 в статусе todo
        with self.assertRaises(engine.ProcessError):
            engine.apply_exec_done(st)

    def test_reset(self):
        st = started_state()
        st2 = engine.reset(st)
        self.assertEqual(st2["phase"], "idle")
        self.assertIsNone(st2["plan"])
        self.assertTrue(any(e["event"] == "reset" for e in st2["log"]))


class ReadyCardsTest(unittest.TestCase):
    def test_ready_order(self):
        st = started_state()
        # C1 done -> C2 готова
        st["plan"]["cards"][0]["status"] = "done"
        ready = engine.ready_cards(st)
        self.assertEqual([c["id"] for c in ready], ["C2"])

    def test_blocked_by_dependency(self):
        st = engine.new_state()
        st["plan"] = make_plan()
        st["phase"] = "await_plan"
        engine.apply_plan(st)  # назначена C1; C2 ждёт C1
        ready = engine.ready_cards(st)
        self.assertEqual([c["id"] for c in ready], ["C1"])


if __name__ == "__main__":
    unittest.main()
