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


def model_review(result, verdict="review"):
    return {
        "verdict": verdict,
        "reason": "合成模型判断",
        "model": "synthetic",
        "run_id": "run0000000000",
        "request_digest": "0" * 64,
        "core_digest": domain.core_digest(result),
        "version": int(result.get("version", 0)),
        "revision": int(result.get("revision", 0)),
    }


def model_observed(result):
    observed = domain.act(
        {"result": result},
        "observe",
        {"output": "\n".join(f"PASS {name}" for name in result["order"])},
    )
    observed["verification"]["model_supported"] = True
    observed["verification"]["source"] = "model-observation"
    return observed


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
        with self.assertRaisesRegex(ValueError, "演练证据"):
            domain.act({"result": result}, "publish", {"confirm": "1"})
        observed = model_observed(result)
        published = domain.act(
            {"result": observed}, "publish", {"confirm": "1", "note": "首发"}, model_review=model_review(observed)
        )
        self.assertEqual(published["version"], 1)
        self.assertEqual(published["status"], "published")
        self.assertEqual(published["publication_gate"]["provider"], "model")
        with self.assertRaisesRegex(ValueError, "已发布"):
            domain.act(
                {"result": published}, "publish", {"confirm": "1"}, model_review=model_review(published)
            )

    def test_publish_requires_model_observation_and_judgment(self):
        result = domain.create(flow())
        local = domain.act(
            {"result": result}, "observe", {"output": "\n".join(f"PASS {name}" for name in result["order"])}
        )
        with self.assertRaisesRegex(ValueError, "模型观察"):
            domain.act({"result": local}, "publish", {"confirm": "1"}, model_review=model_review(local))
        observed = model_observed(result)
        with self.assertRaisesRegex(ValueError, "模型判断"):
            domain.act({"result": observed}, "publish", {"confirm": "1"})
        with self.assertRaisesRegex(ValueError, "旧流程摘要"):
            stale_review = model_review(observed)
            stale_review["core_digest"] = "f" * 64
            domain.act({"result": observed}, "publish", {"confirm": "1"}, model_review=stale_review)
        with self.assertRaisesRegex(ValueError, "阻断"):
            domain.act(
                {"result": observed}, "publish", {"confirm": "1"}, model_review=model_review(observed, "blocked")
            )

    def test_publish_rejects_stale_evidence(self):
        result = domain.create(flow())
        observed = model_observed(result)
        stale = dict(observed)
        stale["verification"] = dict(observed["verification"])
        stale["verification"]["order"] = list(reversed(observed["order"]))
        with self.assertRaisesRegex(ValueError, "节点顺序"):
            domain.act({"result": stale}, "publish", {"confirm": "1"}, model_review=model_review(stale))

    def test_revise_then_publish_v2(self):
        result = domain.create(flow())
        observed = model_observed(result)
        published = domain.act({"result": observed}, "publish", {"confirm": "1"}, model_review=model_review(observed))
        revised = domain.revise({"result": published}, flow(goal="新的目标"))
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(revised["version"], 1)
        self.assertEqual(revised["revision"], 1)
        self.assertEqual(revised["verification"]["status"], "unverified")
        with self.assertRaisesRegex(ValueError, "演练证据"):
            domain.act({"result": revised}, "publish", {"confirm": "1"})
        observed2 = model_observed(revised)
        v2 = domain.act({"result": observed2}, "publish", {"confirm": "1"}, model_review=model_review(observed2))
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
        self.assertEqual(passed["order"], result["order"])
        self.assertEqual(passed["flow_version"], 0)
        failed = domain.observe(result, "PASS 提交退款申请\nFAIL 主管审批 - 审批人请假")
        self.assertEqual(failed["status"], "failed")
        self.assertIn("主管审批", failed["failed"])
        self.assertTrue(failed["missing"])
        self.assertIn("审批人请假", " ".join(failed["notes"]))

    def test_observe_conflict_and_unknown_are_not_passed(self):
        result = domain.create(flow())
        conflict = domain.observe(result, "PASS 提交退款申请\nFAIL 提交退款申请 - 冲突")
        self.assertEqual(conflict["status"], "failed")
        self.assertIn("提交退款申请", conflict["conflicts"])
        self.assertNotIn("提交退款申请", conflict["passed"])
        unknown = domain.observe(result, "PASS 不存在的节点")
        self.assertEqual(unknown["status"], "unverified")
        self.assertEqual(unknown["unknown"], ["不存在的节点"])
        self.assertEqual(len(unknown["missing"]), len(result["order"]))
        mixed = domain.observe(
            result,
            "\n".join(f"PASS {name}" for name in result["order"]) + "\nPASS 不存在的节点",
        )
        self.assertEqual(mixed["status"], "partial")
        self.assertIn("不存在的节点", mixed["unknown"])

    def test_model_judge_cannot_exceed_deterministic_gate(self):
        result = domain.create(flow())
        governed = domain.govern_judge({"verdict": "ready", "reason": "模型自称通过"}, result)
        self.assertEqual(governed["verdict"], "review")
        self.assertIn("演练", governed["reason"])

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
