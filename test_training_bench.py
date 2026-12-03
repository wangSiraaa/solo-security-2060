"""训练工作台的标准库 unittest 回归检查。

运行：

    python3 -m unittest -v test_training_bench.py
"""
from __future__ import annotations

import unittest

import training_bench as tb


class ProtocolCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.protocols = tb.load_canonical_protocols()
        cls.mapping = tb.Correspondence.load(tb.TEACHER_MAPPING_PATH)

    def test_correct_merged_graph_preserves_old_contract(self) -> None:
        report = tb.compare_protocols(
            self.protocols["old_first_duty_v1"],
            self.protocols["new_correct_merged_v2"],
        )
        self.assertTrue(report["compatible"])
        relation = {tuple(pair) for pair in report["relation_pairs"]}
        self.assertIn(("object_attached", "n_object_attached"), relation)
        self.assertFalse(report["counterexample"]["exposes_incompatibility"])

    def test_faulty_monitor_widening_has_concrete_witness(self) -> None:
        report = tb.compare_protocols(
            self.protocols["old_first_duty_v1"],
            self.protocols["new_faulty_monitor_any_v2"],
        )
        self.assertFalse(report["compatible"])
        counterexample = report["counterexample"]
        self.assertTrue(counterexample["exposes_incompatibility"])
        witness_step = counterexample["trace"][-1]
        self.assertFalse(witness_step["old"]["accepted"])
        self.assertTrue(witness_step["new"]["accepted"])
        self.assertEqual(witness_step["event"]["actor_role"], "monitor")
        self.assertEqual(witness_step["new"]["transition_id"], "faulty-confirm-any-identity")

    def test_adapter_is_weakly_compatible_despite_extra_layer(self) -> None:
        report = tb.compare_protocols(
            self.protocols["old_first_duty_v1"],
            self.protocols["adapter_old_language_v1"],
        )
        self.assertTrue(report["compatible"])
        relation = {tuple(pair) for pair in report["relation_pairs"]}
        self.assertIn(("first_duty_confirmed", "a_independent_old_confirmed"), relation)

    def test_teacher_aliased_diagram_matches_under_correspondence(self) -> None:
        report = tb.compare_protocols(
            self.protocols["old_first_duty_v1"],
            self.protocols["teacher_alt_course_v3"],
            self.mapping,
        )
        self.assertTrue(report["compatible"])
        self.assertTrue(all(check["registered"] for check in tb.read_ledger(tb.ROOT / "workshop.db")["protocol_model_checks"]))


class SimulationAndOfficeTests(unittest.TestCase):
    def test_correct_graph_rejects_monitor_confirmation(self) -> None:
        season = tb.load_json(tb.SEASON_PATH)
        office = tb.validation_office(season, [{"id": "H-M", "status": "free"}], [{"id": "OBJ-M"}])
        session = tb.TrainingSession(
            office,
            tb.load_protocol("new_correct_merged_v2"),
            {"ticket_id": "T-TEST-MON", "applicant_id": "A", "order_id": "O", "course_id": "C", "hood_id": "H-M"},
        )
        for event in tb.course_events("DUTY-01", "TRAINER-02", "OBJ-M")[:2]:
            session.send(event)
        session.send({
            "action": "actual_confirm",
            "actor_role": "monitor",
            "actor_id": "MON-07",
            "credential": "real",
        })
        self.assertEqual(session.status, "blocked_protocol")
        self.assertIsNone(session.receipt)
        self.assertEqual(session.allocated_hoods, [])

    def test_occupied_hood_blocks_continuation_even_with_valid_confirmation(self) -> None:
        season = tb.load_json(tb.SEASON_PATH)
        office = tb.validation_office(season, [{"id": "H-C", "status": "free"}], [{"id": "OBJ-C"}])
        session = tb.TrainingSession(
            office,
            tb.load_protocol("new_recertified_tight_v2"),
            {"ticket_id": "T-TEST-HOOD", "applicant_id": "A", "order_id": "O", "course_id": "C", "hood_id": "H-C"},
        )
        for event in tb.course_events("DUTY-01", "TRAINER-02", "OBJ-C")[:3]:
            session.send(event)
        self.assertEqual(session.status, "running")
        self.assertEqual(session.confirmation["actor_role"], tb.ROLE_FIRST_DUTY)
        office.occupy_practice("P-OTHER", ["H-C"], "另一已签练习")
        session.send({
            "action": "open_next_hood",
            "actor_role": tb.ROLE_FIRST_DUTY,
            "actor_id": "DUTY-01",
            "credential": "real",
        })
        self.assertEqual(session.status, "waiting_hood")
        self.assertIsNone(session.receipt)
        self.assertEqual(office.hoods["H-C"]["occupied_by"], "P-OTHER")

    def test_unreadable_confirmation_stops_at_intake(self) -> None:
        self.assertIsNone(tb.read_readable_confirmation({"credential": "real", "actor_role": "monitor", "actor_id": "MON-07"}))
        evidence = {"credential": "real", "actor_role": tb.ROLE_FIRST_DUTY, "actor_id": "DUTY-01", "readable": True}
        self.assertEqual(tb.read_readable_confirmation(evidence)["actor_id"], "DUTY-01")


class SeasonConflictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.scenario = tb.load_json(tb.SEASON_PATH)
        cls.protocols = tb.load_canonical_protocols()

    def test_recertify_method_completes_all_orders_without_resource_leak(self) -> None:
        result = tb.run_season(self.scenario, "recertify", self.protocols)
        self.assertTrue(result["ok"], result["checks"])
        statuses = {a["applicant_id"]: a["status"] for a in result["applicants"]}
        self.assertEqual(statuses["A-NORMAL-01"], "completed")
        self.assertEqual(statuses["A-INFLIGHT-42"], "completed")
        self.assertEqual(statuses["A-DUAL-09"], "completed")
        inflight = result["applicants"][1]["trainings"][0]
        self.assertEqual(inflight["remaining_steps"], [])
        self.assertEqual(inflight["hood_ids"], ["H1"])
        dual = result["applicants"][2]["trainings"]
        self.assertEqual([track["hood_id"] for track in dual], ["H1", "H2"])
        final_hoods = {h["id"]: h for h in result["resource_final"]["hoods"]}
        self.assertEqual(final_hoods["H0-EXTRA"]["occupied_by"], "P-OTHER-SIGNED-13")
        self.assertEqual(final_hoods["H1"]["status"], "free")
        self.assertEqual(final_hoods["H2"]["status"], "free")
        self.assertEqual(result["resource_final"]["receipt_ids"], ["RCPT-0001", "RCPT-0002", "RCPT-0003", "RCPT-0004"])

    def test_adapter_method_uses_two_hoods_for_inflight_and_also_completes(self) -> None:
        result = tb.run_season(self.scenario, "adapter", self.protocols)
        self.assertTrue(result["ok"], result["checks"])
        inflight = result["applicants"][1]["trainings"][0]
        self.assertEqual(inflight["method"], "adapter")
        self.assertEqual(set(inflight["hood_ids"]), {"H1", "H2"})
        self.assertEqual(inflight["remaining_steps"], [])

    def test_full_demo_report_passes_all_cases(self) -> None:
        report = tb.run_demo()
        self.assertTrue(report["overall_ok"])
        self.assertTrue(report["season_selected_recertify"]["ok"])
        self.assertTrue(report["season_alternative_adapter_comparison"]["ok"])
        self.assertTrue(report["ledger"]["exists"])
        self.assertTrue(all(case["passed"] for case in report["validation_cases"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
