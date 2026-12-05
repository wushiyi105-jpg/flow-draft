import unittest
from app import domain


class FlowDraftTest(unittest.TestCase):
    def test_topological_order(self):
        result = domain.create({"title": "t", "goal": "g", "steps": "a\nb | a\nc | b"})
        self.assertEqual(result["order"], ["a", "b", "c"])

    def test_cycle_rejected(self):
        with self.assertRaises(ValueError):
            domain.create({"title": "t", "steps": "a | b\nb | a"})

    def test_publish_increments_version(self):
        result = domain.create({"title": "t", "steps": "a"})
        published = domain.act({"result": result}, "publish", {})
        self.assertEqual(published["version"], 2)
        self.assertEqual(published["status"], "published")
