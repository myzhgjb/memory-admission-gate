"""memory-admission-gate 单元测试（纯标准库 unittest）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import memory_gate as mg


class TokenTests(unittest.TestCase):
    def test_chinese_tokenized(self):
        self.assertIn("深", mg.tokens("用户偏好深色主题"))

    def test_stopwords_removed(self):
        self.assertNotIn("的", mg.tokens("用户偏好的颜色"))

    def test_english_lowercase(self):
        self.assertIn("python", mg.tokens("I Love PYTHON"))

    def test_empty_text(self):
        self.assertEqual(mg.tokens(""), set())


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.mem = mg.GovernedMemory()
        self.mem.register_scope("pref", "用户偏好 颜色 主题 语言", threshold=0.35)

    def test_admit_relevant(self):
        d = self.mem.submit("pref", "用户偏好深色主题颜色", "human", 0.9)
        self.assertTrue(d.admitted)

    def test_decline_irrelevant(self):
        d = self.mem.submit("pref", "今天下雨天气很差", "self", 0.3)
        self.assertFalse(d.admitted)

    def test_source_trust(self):
        self.assertGreater(mg.SOURCE_TRUST["human"], mg.SOURCE_TRUST["self"])

    def test_conflict_detected(self):
        self.mem.register_scope("ops", "数据库 服务 宕机 报警", threshold=0.35)
        self.mem.submit("ops", "数据库宕机并触发报警", "tool", 0.9)
        d = self.mem.submit("ops", "数据库没有宕机服务正常", "tool", 0.9)
        self.assertFalse(d.admitted)
        self.assertGreater(len(d.conflicts), 0)

    def test_declined_retained(self):
        self.mem.submit("pref", "完全无关的内容xyz", "self", 0.1)
        self.assertEqual(len(self.mem.decline_log("pref")), 1)

    def test_unknown_scope_raises(self):
        with self.assertRaises(KeyError):
            self.mem.submit("nope", "内容", "tool", 0.9)

    def test_query_sorted_by_score(self):
        self.mem.submit("pref", "用户偏好深色主题颜色", "human", 0.9)
        self.mem.submit("pref", "用户喜欢中文语言", "human", 0.6)
        rows = self.mem.query("pref")
        self.assertGreaterEqual(rows[0].score, rows[1].score)

    def test_query_keyword_filter(self):
        self.mem.submit("pref", "用户偏好深色主题颜色", "human", 0.9)
        self.mem.submit("pref", "用户喜欢中文语言", "human", 0.9)
        rows = self.mem.query("pref", "中文")
        self.assertEqual(len(rows), 1)


class PolicyTests(unittest.TestCase):
    def test_min_confidence_precheck(self):
        mem = mg.GovernedMemory(mg.GovernancePolicy(min_confidence=0.7))
        mem.register_scope("p", "主题 偏好", threshold=0.1)
        d = mem.submit("p", "用户偏好主题", "human", 0.2)
        self.assertFalse(d.admitted)
        self.assertIn("预审", d.reason)

    def test_forbid_self_source(self):
        mem = mg.GovernedMemory(mg.GovernancePolicy(allow_self_source=False))
        mem.register_scope("p", "主题 偏好", threshold=0.1)
        d = mem.submit("p", "用户偏好主题", "self", 0.9)
        self.assertFalse(d.admitted)

    def test_require_tags(self):
        mem = mg.GovernedMemory(mg.GovernancePolicy(require_tags=True))
        mem.register_scope("p", "主题 偏好", threshold=0.1)
        d = mem.submit("p", "用户偏好主题", "human", 0.9, tags=["ui"])
        self.assertTrue(d.admitted)
        d2 = mem.submit("p", "用户偏好主题", "human", 0.9)
        self.assertFalse(d2.admitted)

    def test_capacity_limit(self):
        mem = mg.GovernedMemory(mg.GovernancePolicy(max_beliefs_per_scope=1))
        mem.register_scope("p", "主题 偏好 颜色 语言", threshold=0.1)
        mem.submit("p", "用户偏好主题", "human", 0.9)
        d = mem.submit("p", "用户偏好颜色", "human", 0.9)
        self.assertFalse(d.admitted)
        self.assertIn("容量", d.reason)


class OutputTests(unittest.TestCase):
    def test_stats(self):
        mem = mg.GovernedMemory()
        mem.register_scope("p", "主题 偏好", threshold=0.1)
        mem.submit("p", "用户偏好主题", "human", 0.9)
        mem.submit("p", "无关xyz", "self", 0.1)
        s = mem.stats()
        self.assertEqual(s["decisions"], 2)
        self.assertEqual(s["admitted"], 1)

    def test_export_json(self):
        import json
        mem = mg.GovernedMemory()
        mem.register_scope("p", "主题", threshold=0.1)
        mem.submit("p", "主题", "human", 0.9)
        data = json.loads(mem.export())
        self.assertIn("beliefs", data)

    def test_by_tag(self):
        mem = mg.GovernedMemory()
        mem.register_scope("p", "主题 偏好", threshold=0.1)
        mem.submit("p", "用户偏好主题", "human", 0.9, tags=["ui"])
        self.assertEqual(len(mem.by_tag("ui")), 1)

    def test_replay_audit(self):
        mem = mg.GovernedMemory()
        mem.register_scope("p", "主题 偏好", threshold=0.1)
        mem.submit("p", "用户偏好主题", "human", 0.9)
        lines = mem.replay_audit()
        self.assertEqual(len(lines), 1)
        self.assertIn("准入", lines[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
