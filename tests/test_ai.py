import json
import unittest

from app import ai, domain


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

    def test_parse_remote_observe_filters_unknown_nodes(self):
        parsed = ai.parse_remote(
            '{"status":"passed","passed":["提交退款申请","不存在"],"failed":[],"notes":[]}',
            "observe",
            self.result,
        )
        self.assertEqual(parsed["passed"], ["提交退款申请"])
        self.assertIn("核对订单与金额", parsed["missing"])

    def test_preview_mentions_scope_and_no_network(self):
        text = ai.preview_text(self.result, "judge", {"model_name": "synthetic"})
        self.assertIn("确认前不会联网", text)
        self.assertIn("synthetic", text)


if __name__ == "__main__":
    unittest.main()
