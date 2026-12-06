import json
import unittest

from app import ai, domain
from app.model import ModelResult


def model_result(content):
    return ModelResult(content=content, input_tokens=3, output_tokens=2, latency_ms=4)


class FlowDraftAITest(unittest.TestCase):
    def setUp(self):
        self.result = domain.create(
            {
                "title": "客户退款审批",
                "goal": "核对订单",
                "nodes": domain.DEFAULT_NODES,
            }
        )

    def test_messages_do_not_include_secret(self):
        messages = ai.messages_for(self.result, "judge")
        text = json.dumps(messages, ensure_ascii=False)
        self.assertIn("客户退款审批", text)
        self.assertNotIn("api_key", text.lower())
        self.assertIn("read_checks", text)

    def test_parse_remote_judge(self):
        parsed = ai.parse_remote(
            '```json\n{"verdict":"review","reason":"缺演练","evidence":["证据"]}\n```',
            "judge",
            self.result,
        )
        self.assertEqual(parsed["verdict"], "review")
        self.assertEqual(parsed["evidence"], ["证据"])

    def test_parse_remote_rejects_unknown_verdict(self):
        with self.assertRaisesRegex(ValueError, "verdict"):
            ai.parse_remote('{"verdict":"ok"}', "judge", self.result)

    def test_parse_remote_observe_is_only_a_model_claim(self):
        parsed = ai.parse_remote(
            '{"status":"passed","passed":["提交退款申请","不存在"],"failed":[],"notes":[]}',
            "observe",
            self.result,
        )
        self.assertEqual(parsed["status"], "unverified")
        self.assertEqual(parsed["passed"], [])
        self.assertEqual(len(parsed["missing"]), len(self.result["order"]))
        self.assertFalse(parsed["authoritative"])
        self.assertEqual(parsed["model_claim"]["passed"], ["提交退款申请"])

    def test_parse_step_tool_and_finish(self):
        tool = ai.parse_step('{"action":"tool","tool":"read_checks","arguments":{},"reason":"先看检查"}')
        self.assertEqual(tool["tool"], "read_checks")
        finish = ai.parse_step('{"action":"finish","result":{"verdict":"review"},"reason":"够了"}')
        self.assertEqual(finish["result"]["verdict"], "review")
        with self.assertRaises(ai.ModelPlanError):
            ai.parse_step('{"action":"tool","tool":"shell","arguments":{}}')

    def test_execute_tool_rejects_unregistered(self):
        with self.assertRaises(ai.ModelPlanError):
            ai.execute_tool("shell", self.result, {})

    def test_observe_messages_do_not_embed_the_raw_text(self):
        messages = ai.messages_for(self.result, "observe", {"output": "PASS 提交退款申请"})
        self.assertNotIn("PASS 提交退款申请", json.dumps(messages, ensure_ascii=False))
        self.assertTrue(json.loads(messages[1]["content"])["observed_output_available"])

    def test_run_model_step_exposes_full_tool_observation(self):
        text = "PASS 提交退款申请\nTAIL-STEP-OBSERVATION"
        messages = ai.messages_for(self.result, "observe", {"output": text})
        calls = []

        def complete(*, messages, max_tokens):
            calls.append(messages)
            return model_result(
                '{"action":"tool","tool":"read_validation_output","arguments":{},"reason":"读取完整演练文本"}'
            )

        outcome = ai.run_model_step(
            self.result,
            "observe",
            {"output": text},
            messages=messages,
            step=1,
            max_steps=3,
            trace=[],
            complete=complete,
            max_tokens=200,
        )
        self.assertEqual(outcome["action"], "tool")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(outcome["messages"]), 4)
        self.assertIn("TAIL-STEP-OBSERVATION", outcome["messages"][-1]["content"])
        self.assertEqual(outcome["messages"][-1]["role"], "user")

    def test_model_loop_reads_observation_before_finish(self):
        def complete(*, messages, max_tokens):
            if len(messages) == 2:
                return model_result('{"action":"tool","tool":"read_checks","arguments":{},"reason":"看检查"}')
            return model_result(
                '{"action":"finish","result":{"verdict":"review","reason":"合成","evidence":[]},"reason":"完成"}'
            )

        output = ai.run_model_loop(self.result, "judge", {}, complete=complete, max_tokens=200)
        self.assertEqual(output["verdict"], "review")
        self.assertEqual(output["_trace"][0]["tool"], "read_checks")
        self.assertEqual(output["_trace"][-1]["termination"], "finish")
        self.assertEqual(output["_usage"]["steps"], 2)

    def test_two_observations_lead_to_different_next_tools(self):
        def complete(*, messages, max_tokens):
            last = messages[-1]["content"]
            if len(messages) == 2:
                return model_result('{"action":"tool","tool":"read_validation_output","arguments":{},"reason":"读文本"}')
            if "FAIL" in last and "read_flow" not in last:
                return model_result('{"action":"tool","tool":"read_flow","arguments":{},"reason":"失败后再看节点"}')
            return model_result('{"action":"finish","result":{"notes":["合成解释"]},"reason":"完成"}')

        passing = ai.run_model_loop(
            self.result,
            "observe",
            {"output": "\n".join(f"PASS {name}" for name in self.result["order"])},
            complete=complete,
            max_tokens=200,
        )
        failing = ai.run_model_loop(
            self.result,
            "observe",
            {"output": f"PASS {self.result['order'][0]}\nFAIL {self.result['order'][1]} - 合成失败"},
            complete=complete,
            max_tokens=200,
        )
        self.assertEqual([step.get("tool") for step in passing["_trace"] if step.get("tool")], ["read_validation_output"])
        self.assertEqual(
            [step.get("tool") for step in failing["_trace"] if step.get("tool")],
            ["read_validation_output", "read_flow"],
        )
        self.assertEqual(failing["status"], "unverified")
        self.assertEqual(failing["model_claim"], {"status": "", "passed": [], "failed": []})

    def test_model_cannot_finish_before_reading_a_tool(self):
        def complete(*, messages, max_tokens):
            return model_result('{"action":"finish","result":{"notes":[]},"reason":"跳步"}')

        with self.assertRaisesRegex(ai.ModelPlanError, "登记工具"):
            ai.run_model_loop(self.result, "observe", {"output": "PASS x"}, complete=complete, max_tokens=200)

    def test_model_step_budget_is_bounded(self):
        def complete(*, messages, max_tokens):
            return model_result('{"action":"tool","tool":"read_checks","arguments":{},"reason":"重复"}')

        with self.assertRaises(ai.ModelPlanError) as caught:
            ai.run_model_loop(self.result, "judge", {}, complete=complete, max_tokens=200)
        self.assertEqual(len(caught.exception.trace), 4)

    def test_preview_mentions_scope_and_no_network(self):
        text = ai.preview_text(self.result, "judge", {"model_name": "synthetic"})
        self.assertIn("确认前不会联网", text)
        self.assertIn("synthetic", text)
        self.assertIn("第 1/3 次模型请求", text)


if __name__ == "__main__":
    unittest.main()
