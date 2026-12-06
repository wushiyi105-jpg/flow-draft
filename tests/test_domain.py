import unittest

from app import domain


def flow(**overrides):
    payload = {
        "title": "客户退款审批",
        "goal": "核对订单并给出退款建议",
        "owner": "客服运营",
        "refund_ceiling": "3000",
        "nodes": domain.DEFAULT_NODES,
    }
    payload.update(overrides)
    return payload


class FlowDraftDomainTest(unittest.TestCase):
    def test_legacy_topological_order(self):
        result = domain.create({"title": "t", "goal": "g", "steps": "a\nb | a\nc | b"})
        self.assertEqual(result["order"], ["a", "b", "c"])
        self.assertEqual([node["kind"] for node in result["nodes"]], ["start", "action", "end"])

    def test_new_node_format_and_metrics(self):
        result = domain.create(flow())
        self.assertEqual(result["version"], 0)
        self.assertEqual(result["metrics"]["approval_count"], 2)
        self.assertEqual(result["metrics"]["critical_path_minutes"], 155)
        self.assertEqual(result["risk"], "low")
        self.assertEqual(result["decision"], "ready")

    def test_cycle_rejected(self):
        with self.assertRaisesRegex(ValueError, "循环"):
            domain.create(flow(nodes="a | 客服 | b\nb | 财务 | a"))

    def test_duplicate_rejected(self):
        with self.assertRaisesRegex(ValueError, "重复"):
            domain.create(flow(nodes="a\nb | a\nb | a"))

    def test_missing_dependency_rejected(self):
        with self.assertRaisesRegex(ValueError, "依赖不存在"):
            domain.create(
                flow(
                    nodes="a | 客服 |  | 10 | start\nb | 客服 | a | 10 | action\nc | 财务 | missing | 10 | end"
                )
            )

    def test_multiple_roots_rejected(self):
        with self.assertRaisesRegex(ValueError, "只有一个起点"):
            domain.create(flow(nodes="a\nb\nc | a,b"))

    def test_single_node_rejected(self):
        with self.assertRaisesRegex(ValueError, "至少需要两个"):
            domain.create(flow(nodes="a"))

    def test_self_dependency_rejected(self):
        with self.assertRaisesRegex(ValueError, "依赖自己"):
            domain.create(flow(nodes="a | 客服 | a\nb | a"))

    def test_invalid_amount_and_sla(self):
        with self.assertRaisesRegex(ValueError, "退款上限"):
            domain.create(flow(refund_ceiling="-1"))
        with self.assertRaisesRegex(ValueError, "SLA"):
            domain.create(flow(nodes="a | 客服 |  | 0 | start\nb | 财务 | a | 10 | end"))

    def test_no_approval_is_high_risk(self):
        result = domain.create(flow(nodes="a | 客服 |  | 10 | start\nb | 客服 | a | 10 | end"))
        self.assertEqual(result["risk"], "high")
        self.assertEqual(result["checks"][2]["status"], "warn")

    def test_high_amount_adds_risk(self):
        result = domain.create(flow(refund_ceiling="20000"))
        self.assertEqual(result["risk"], "medium")
        self.assertIn("超过 10000", " ".join(result["findings"]))

    def test_publish_requires_confirmation_and_increments_version(self):
        result = domain.create(flow())
        with self.assertRaisesRegex(ValueError, "勾选确认"):
            domain.act({"result": result}, "publish", {})
        published = domain.act({"result": result}, "publish", {"confirm": "1", "note": "首发"})
        self.assertEqual(published["version"], 1)
        self.assertEqual(published["status"], "published")
        with self.assertRaisesRegex(ValueError, "已发布"):
            domain.act({"result": published}, "publish", {"confirm": "1"})

    def test_revise_then_publish_v2(self):
        result = domain.create(flow())
        published = domain.act({"result": result}, "publish", {"confirm": "1"})
        revised = domain.revise({"result": published}, flow(goal="新的目标"))
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(revised["version"], 1)
        self.assertEqual(revised["revision"], 1)
        self.assertEqual(revised["verification"]["status"], "unverified")
        v2 = domain.act({"result": revised}, "publish", {"confirm": "1"})
        self.assertEqual(v2["version"], 2)

    def test_simulation_is_cumulative(self):
        result = domain.create(flow())
        rows = domain.simulate(result)
        self.assertEqual(rows[-1]["cumulative_minutes"], 155)
        self.assertEqual([row["seq"] for row in rows], [1, 2, 3, 4, 5])

    def test_observe_all_pass_and_failure(self):
        result = domain.create(flow())
        all_pass = "\n".join(f"PASS {name}" for name in result["order"])
        passed = domain.observe(result, all_pass)
        self.assertEqual(passed["status"], "passed")
        self.assertEqual(passed["missing"], [])
        failed = domain.observe(result, "PASS 提交退款申请\nFAIL 主管审批 - 审批人请假")
        self.assertEqual(failed["status"], "failed")
        self.assertIn("主管审批", failed["failed"])
        self.assertTrue(failed["missing"])

    def test_local_capabilities(self):
        result = domain.create(flow())
        judged = domain.judge(result)
        self.assertIn(judged["verdict"], {"ready", "review"})
        explained = domain.explain(result)["narrative"]
        self.assertIn("关键路径", explained)
        generated = domain.generate(result)
        self.assertTrue(generated["checklist"])
        self.assertTrue(generated["cases"])
        observed = domain.capability(result, "observe", {"output": "PASS 提交退款申请"})
        self.assertEqual(observed["status"], "partial")

    def test_demo_is_ready(self):
        demo = domain.demo()
        self.assertEqual(demo["created"]["verification"]["status"], "passed")
        self.assertEqual(demo["judge"]["verdict"], "ready")
        self.assertIn("财务", demo["created"]["metrics"]["roles"])

    def test_archive_and_restore(self):
        result = domain.create(flow())
        archived = domain.act({"result": result}, "archive", {})
        self.assertEqual(archived["status"], "archived")
        restored = domain.act({"result": archived}, "restore", {})
        self.assertEqual(restored["status"], "draft")


if __name__ == "__main__":
    unittest.main()
