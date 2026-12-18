"""Offline tests for the T2 plugin fixes (erasure, outer profile privacy, bind_by_nick).

Run: python -B -X utf8 -m unittest tests.test_t2_plugin_fixes -v
No network, no real personal data, no 0o700 temp directories.
"""
from __future__ import annotations

import ast
import sqlite3
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "astrbot_plugin_relations"
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

try:
    from tests._helpers import cleanup, new_workdir
except ImportError:  # running from inside tests/
    from _helpers import cleanup, new_workdir

from companion_state import CompanionState, _hash as companion_hash
from contact_preferences import ContactPreferences
from conversation_focus import FocusStore
from delivery_ledger import DeliveryLedger
from emotion import EmotionStore
from graph import GraphStore
from life_state import LifeStateStore
from memory_erasure import ERASE_ALL_TABLES, erase_all, erase_user
from profile import (
    PROFILE_SYSTEM, _filter_outer, render_card, sanitize_profile, summary_line,
)
from profile_memory import CLAIM_SYSTEM
from share_progress import ShareProgress
from short_state import ShortStateStore


def _count(db: Path, table: str) -> int:
    with closing(sqlite3.connect(str(db))) as con:
        return int(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _count_where(db: Path, table: str, column: str, value) -> int:
    with closing(sqlite3.connect(str(db))) as con:
        return int(con.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {column}=?", (value,)).fetchone()[0])


def _populate_state(db: Path, now: float):
    """Create two users across every personal state table plus global sentinels."""
    scope_a = "napcat:FriendMessage:10001"
    scope_b = "napcat:FriendMessage:10002"
    state = CompanionState(db)
    state.observe("A", scope_a, "src-a1", "我这次信任你",
                  viewer="A", occurred_at=now - 20)
    state.observe("A", scope_a, "src-a2", "我这次信任你",
                  viewer="A", occurred_at=now - 10)
    state.forget_source("A", scope_a, "src-a2", viewer="A")
    state.observe("B", scope_b, "src-b", "我这次信任你",
                  viewer="B", occurred_at=now - 10)

    short = ShortStateStore(db)
    short.save(scope_a, {"topic": "A", "updated_at": now, "expire_at": now + 3600})
    short.save(scope_b, {"topic": "B", "updated_at": now, "expire_at": now + 3600})
    emotion = EmotionStore(db)
    emotion.save({"person_qq": "A", "mood": "happy"})
    emotion.save({"person_qq": "B", "mood": "happy"})
    focus = FocusStore(db)
    focus.record(scope_a, "主动分享 A", sent_at=now)
    focus.record(scope_a + "::expression_image", "图片 A", sent_at=now)
    focus.record(scope_b, "主动分享 B", sent_at=now)
    share = ShareProgress(db)
    share.delivered(scope_a, {"kind": "event", "text": "A 的小事"},
                    "读到一个细节：A 的小事", now)
    share.delivered(scope_b, {"kind": "event", "text": "B 的小事"},
                    "读到一个细节：B 的小事", now)
    ledger = DeliveryLedger(db)
    ledger.prepare("del-a", scope_a, "life_share", {"text": "A"})
    ledger.prepare("del-b", scope_b, "life_share", {"text": "B"})
    prefs = ContactPreferences(db)
    prefs.observe("A", "以后不要联系我")
    prefs.observe("B", "以后不要联系我")
    life = LifeStateStore(db)
    life.save(life.get(now), now)
    with closing(sqlite3.connect(str(db))) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS unrelated_keep(k TEXT PRIMARY KEY)")
        con.execute("INSERT OR REPLACE INTO unrelated_keep VALUES('keep')")
        con.execute("CREATE TABLE IF NOT EXISTS world_spoiler_preferences("
                    "scope TEXT,topic TEXT,allowed INTEGER,PRIMARY KEY(scope,topic))")
        con.execute("INSERT OR REPLACE INTO world_spoiler_preferences "
                    "VALUES('scope-a','topic',1)")
    return state, scope_a, scope_b


class BindByNickTests(unittest.TestCase):
    def setUp(self):
        self.workdir = new_workdir("bind")
        self.db = self.workdir / "graph.db"

    def tearDown(self):
        cleanup(self.workdir)

    def test_main_default_is_false(self):
        tree = ast.parse((PLUGIN / "main.py").read_text(encoding="utf-8"))
        cfg = None
        for node in tree.body:
            if (isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "DEFAULT_CONFIG"
                            for t in node.targets)):
                cfg = ast.literal_eval(node.value)
                break
        self.assertIsNotNone(cfg)
        self.assertIs(cfg["bind_by_nick"], False)

    def test_default_does_not_merge_orphan_by_nickname(self):
        store = GraphStore(self.db)
        orphan = store.person_for_name("小明")
        self.assertIsNotNone(orphan)
        pid = store.touch_person("20001", "小明")
        self.assertIsNotNone(pid)
        self.assertNotEqual(pid, orphan)
        with closing(sqlite3.connect(str(self.db))) as con:
            rows = con.execute(
                "SELECT id, qq FROM persons WHERE name=?", ("小明",)).fetchall()
        self.assertEqual({r[0] for r in rows}, {orphan, pid})
        by_id = {r[0]: r[1] for r in rows}
        self.assertIsNone(by_id[orphan])
        self.assertEqual(by_id[pid], "20001")
        # The orphan name still resolves to the orphan; no silent identity merge.
        self.assertEqual(store.person_for_name("小明"), orphan)

    def test_explicit_true_merges_orphan_by_nickname(self):
        store = GraphStore(self.db, {"bind_by_nick": True})
        orphan = store.person_for_name("小红")
        self.assertIsNotNone(orphan)
        pid = store.touch_person("20002", "小红")
        self.assertEqual(pid, orphan)
        with closing(sqlite3.connect(str(self.db))) as con:
            rows = con.execute(
                "SELECT id, qq FROM persons WHERE name=?", ("小红",)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "20002")


class ProfileOuterPrivacyTests(unittest.TestCase):
    def test_filter_outer_keeps_school_and_public_style(self):
        text = "在安徽大学读计算机专业，说话客气，会用礼貌用语"
        self.assertEqual(_filter_outer(text), text)
        interest = "在安徽大学读计算机专业，喜欢听弦乐"
        self.assertEqual(_filter_outer(interest), interest)

    def test_filter_outer_drops_sensitive_categories(self):
        sensitive = (
            "最近在医院住院", "最近情绪很差", "和前任分手了",
            "暗恋一个同学", "住在幸福小区", "边界是不想聊家里",
            "传闻他转学了", "最近抑郁失眠", "手机号是 12345678901",
            "听说他换工作了", "和男朋友吵架了", "最近身体不舒服",
            "和暗恋的人表白了", "住址在幸福小区",
        )
        for item in sensitive:
            out = _filter_outer("在安徽大学读计算机专业，" + item)
            self.assertEqual(out, "在安徽大学读计算机专业", item)

    def test_prompts_require_public_only_outer(self):
        self.assertIn("只放可对第三人说的公开安全信息", PROFILE_SYSTEM)
        self.assertNotIn("默认放所有内容", PROFILE_SYSTEM)
        self.assertNotIn("可以写关系、近况、健康、感情", PROFILE_SYSTEM)
        self.assertIn("只写内层", PROFILE_SYSTEM)
        self.assertIn("外层只放公开安全信息", CLAIM_SYSTEM)
        self.assertIn("健康", CLAIM_SYSTEM)

    def test_summary_line_outer_never_falls_back_to_inner(self):
        legacy = {
            "summary": "前女友在医院住院",
            "recent": [{"text": "最近心情很差"}],
            "style": [{"text": "说话直接"}],
        }
        self.assertEqual(summary_line(legacy, layer="outer"), "")
        self.assertIn("前女友", summary_line(legacy, layer="inner"))
        full = {
            "outer_summary": "在安徽大学读计算机专业，说话客气",
            "outer_identity": "学生 / 安徽大学",
            "outer_style": [{"text": "说话客气"}],
            "summary": "前女友住院",
            "recent": [{"text": "最近心情差"}],
        }
        out = summary_line(full, layer="outer")
        self.assertIn("安徽大学", out)
        self.assertNotIn("前女友", out)
        self.assertNotIn("心情", out)

    def test_sanitize_profile_filters_outer_and_keeps_inner(self):
        raw = {
            "outer_summary": "在安徽大学读计算机专业，最近抑郁住院",
            "outer_identity": "学生 / 安徽大学",
            "outer_style": [{"text": "说话客气"}, {"text": "最近和前任吵架"}],
            "summary": "前女友住院",
        }
        out = sanitize_profile(raw)
        self.assertIn("安徽大学", out["outer_summary"])
        self.assertNotIn("抑郁", out["outer_summary"])
        self.assertNotIn("住院", out["outer_summary"])
        self.assertEqual(len(out["outer_style"]), 1)
        self.assertIn("说话客气", out["outer_style"][0]["text"])
        self.assertIn("前女友", out["summary"])

    def test_render_card_outer_hides_legacy_inner(self):
        legacy = {
            "summary": "前女友在医院住院",
            "recent": [{"text": "最近心情很差"}],
            "style": [{"text": "说话直接"}],
        }
        card = render_card("小明", None, [], legacy, layer="outer")
        self.assertIn("暂无公开信息", card)
        self.assertNotIn("前女友", card)
        self.assertNotIn("心情", card)


class GraphPrivateBlockTests(unittest.TestCase):
    def setUp(self):
        self.workdir = new_workdir("graph-blocks")
        self.db = self.workdir / "graph.db"
        self.store = GraphStore(self.db)

    def tearDown(self):
        cleanup(self.workdir)

    def _insert(self, rows):
        with closing(sqlite3.connect(str(self.db))) as con, con:
            con.executemany(
                "INSERT INTO private_memory_blocks(person,umo,kind,digest) "
                "VALUES(?,?,?,?)", rows)

    def test_forget_removes_only_that_users_blocks(self):
        self._insert([
            ("10001", "scope-a", "input", "digest-a"),
            ("10002", "scope-b", "input", "digest-b"),
        ])
        self.store.forget("10001")
        self.assertEqual(_count_where(
            self.db, "private_memory_blocks", "person", "10001"), 0)
        self.assertEqual(_count_where(
            self.db, "private_memory_blocks", "person", "10002"), 1)

    def test_forget_without_person_node_still_clears_blocks(self):
        self._insert([("10001", "scope-a", "mid", "digest-a")])
        self.store.forget("10001")
        self.assertEqual(_count(self.db, "private_memory_blocks"), 0)

    def test_clear_all_removes_every_block(self):
        self._insert([
            ("10001", "scope-a", "input", "digest-a"),
            ("10002", "scope-b", "input", "digest-b"),
        ])
        self.store.clear_all()
        self.assertEqual(_count(self.db, "private_memory_blocks"), 0)


class CompanionEraseTests(unittest.TestCase):
    def setUp(self):
        self.workdir = new_workdir("companion-erase")
        self.db = self.workdir / "state.db"
        self.state = CompanionState(self.db)
        self.now = time.time()
        self.scope_a = "napcat:FriendMessage:10001"
        self.scope_b = "napcat:FriendMessage:10002"

    def tearDown(self):
        cleanup(self.workdir)

    def test_erase_person_clears_rows_and_blocks_old_source_replay(self):
        self.assertTrue(self.state.observe(
            "A", self.scope_a, "src-a1", "我这次信任你",
            viewer="A", occurred_at=self.now - 20))
        self.assertTrue(self.state.observe(
            "A", self.scope_a, "src-a2", "我这次信任你",
            viewer="A", occurred_at=self.now - 10))
        self.assertEqual(self.state.forget_source(
            "A", self.scope_a, "src-a2", viewer="A"), 1)
        self.assertTrue(self.state.observe(
            "B", self.scope_b, "src-b", "我这次信任你",
            viewer="B", occurred_at=self.now - 10))

        result = self.state.erase_person("A")
        self.assertEqual(result["observations"], 2)
        self.assertEqual(result["withdrawals"], 1)
        self.assertGreater(result["tombstones"], 0)
        self.assertEqual(_count_where(
            self.db, "companion_observations", "person", companion_hash("A")), 0)
        self.assertEqual(_count_where(
            self.db, "companion_withdrawals", "person", companion_hash("A")), 0)
        self.assertEqual(_count_where(
            self.db, "companion_observations", "person", companion_hash("B")), 1)
        self.assertEqual(_count(self.db, "companion_withdrawals"), 0)

        # Replaying the old source (even with its original time) must not revive it.
        self.assertFalse(self.state.observe(
            "A", self.scope_a, "src-a1", "我这次信任你",
            viewer="A", occurred_at=self.now - 20))
        self.assertFalse(self.state.observe(
            "A", self.scope_a, "src-a2", "我这次信任你",
            viewer="A", occurred_at=self.now - 10))
        # A brand-new source after the erase is still accepted.
        self.assertTrue(self.state.observe(
            "A", self.scope_a, "src-new", "我这次信任你",
            viewer="A", occurred_at=self.now))
        self.assertTrue(self.state.status("B", self.scope_b, viewer="B")["dimensions"])

    def test_erase_person_blocks_replay_across_paired_webchat_sessions(self):
        account = "xiaochuang_abcdefgh1234"
        session_1 = f"webchat:FriendMessage:webchat!{account}!11111111-1111-4111-8111-111111111111"
        session_2 = f"webchat:FriendMessage:webchat!{account}!22222222-2222-4222-8222-222222222222"
        self.assertTrue(self.state.observe(
            "A", session_1, "web-src", "我这次信任你",
            viewer="A", occurred_at=self.now - 10))
        self.state.erase_person("A")
        self.assertFalse(self.state.observe(
            "A", session_2, "web-src", "我这次信任你",
            viewer="A", occurred_at=self.now - 10))
        # A new source in the other paired session remains allowed.
        self.assertTrue(self.state.observe(
            "A", session_2, "web-src-new", "我这次信任你",
            viewer="A", occurred_at=self.now))

    def test_erase_person_invalid_key_is_noop(self):
        self.assertEqual(
            self.state.erase_person(""),
            {"observations": 0, "withdrawals": 0, "tombstones": 0})


class MemoryErasureTests(unittest.TestCase):
    def setUp(self):
        self.workdir = new_workdir("erasure")
        self.db = self.workdir / "state.db"
        self.now = time.time()
        self.state, self.scope_a, self.scope_b = _populate_state(self.db, self.now)

    def tearDown(self):
        cleanup(self.workdir)

    def test_erase_user_removes_only_a_and_keeps_b_and_global_state(self):
        result = erase_user(self.db, "A", self.scope_a,
                            companion=self.state, scopes=(self.scope_a,))
        self.assertEqual(result["companion_observations"], 2)
        self.assertEqual(result["companion_withdrawals"], 1)
        self.assertGreater(result["tombstones_added"], 0)
        self.assertEqual(result["short_state"], 1)
        self.assertEqual(result["emotion"], 1)
        self.assertEqual(result["conversation_focus"], 2)
        self.assertEqual(result["contact_preferences"], 1)
        self.assertEqual(result["proactive_share_receipts"], 1)
        self.assertEqual(result["unified_deliveries"], 1)
        self.assertEqual(result["total"], sum(
            result[name] for name in ERASE_ALL_TABLES))

        # A is gone from every personal table; B still has exactly one row.
        self.assertEqual(_count_where(
            self.db, "short_state", "conversation_id", self.scope_a), 0)
        self.assertEqual(_count_where(
            self.db, "short_state", "conversation_id", self.scope_b), 1)
        self.assertEqual(_count_where(self.db, "emotion", "person_qq", "A"), 0)
        self.assertEqual(_count_where(self.db, "emotion", "person_qq", "B"), 1)
        self.assertEqual(_count_where(
            self.db, "conversation_focus", "scope", self.scope_a), 0)
        self.assertEqual(_count_where(
            self.db, "conversation_focus", "scope", self.scope_a + "::expression_image"), 0)
        self.assertEqual(_count_where(
            self.db, "conversation_focus", "scope", self.scope_b), 1)
        self.assertEqual(_count_where(
            self.db, "contact_preferences", "person", "A"), 0)
        self.assertEqual(_count_where(
            self.db, "contact_preferences", "person", "B"), 1)
        self.assertEqual(_count_where(
            self.db, "proactive_share_receipts", "scope", self.scope_a), 0)
        self.assertEqual(_count_where(
            self.db, "proactive_share_receipts", "scope", self.scope_b), 1)
        self.assertEqual(_count_where(
            self.db, "unified_deliveries", "scope", self.scope_a), 0)
        self.assertEqual(_count_where(
            self.db, "unified_deliveries", "scope", self.scope_b), 1)
        self.assertEqual(_count_where(
            self.db, "companion_observations", "person", companion_hash("A")), 0)
        self.assertEqual(_count_where(
            self.db, "companion_observations", "person", companion_hash("B")), 1)

        # Global/non-personal state is retained.
        self.assertEqual(_count(self.db, "life_state"), 1)
        self.assertEqual(_count(self.db, "unrelated_keep"), 1)
        self.assertEqual(_count(self.db, "world_spoiler_preferences"), 1)

        # Replay old A source -> blocked; new A source allowed; B unaffected.
        self.assertFalse(self.state.observe(
            "A", self.scope_a, "src-a1", "我这次信任你",
            viewer="A", occurred_at=self.now - 20))
        self.assertTrue(self.state.observe(
            "A", self.scope_a, "src-new", "我这次信任你",
            viewer="A", occurred_at=self.now))
        self.assertTrue(self.state.observe(
            "B", self.scope_b, "src-b2", "我这次信任你",
            viewer="B", occurred_at=self.now))


class EraseAllTests(unittest.TestCase):
    def setUp(self):
        self.workdir = new_workdir("erase-all")
        self.db = self.workdir / "state.db"
        self.now = time.time()
        self.state, self.scope_a, self.scope_b = _populate_state(self.db, self.now)

    def tearDown(self):
        cleanup(self.workdir)

    def test_erase_all_clears_personal_tables_and_keeps_globals(self):
        result = erase_all(self.db)
        for table in ERASE_ALL_TABLES:
            self.assertEqual(_count(self.db, table), 0, table)
            self.assertGreaterEqual(result[table], 0)
        self.assertEqual(result["total"], sum(
            result[name] for name in ERASE_ALL_TABLES))
        self.assertEqual(_count(self.db, "life_state"), 1)
        self.assertEqual(_count(self.db, "unrelated_keep"), 1)
        self.assertEqual(_count(self.db, "world_spoiler_preferences"), 1)


class PartialDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.workdir = new_workdir("partial")
        self.db = self.workdir / "state.db"

    def tearDown(self):
        cleanup(self.workdir)

    def test_erase_user_skips_missing_tables_without_creating_them(self):
        now = time.time()
        ShortStateStore(self.db).save(
            "napcat:FriendMessage:10001",
            {"topic": "x", "updated_at": now, "expire_at": now + 60})
        result = erase_user(self.db, "A", "napcat:FriendMessage:10001")
        self.assertEqual(result["short_state"], 1)
        self.assertEqual(result["total"], 1)
        with closing(sqlite3.connect(str(self.db))) as con:
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("short_state", tables)
        self.assertNotIn("companion_observations", tables)
        self.assertNotIn("companion_erased_sources", tables)
        self.assertNotIn("contact_preferences", tables)

    def test_missing_database_is_not_created(self):
        missing = self.workdir / "missing.db"
        result = erase_user(missing, "A", "napcat:FriendMessage:10001")
        self.assertEqual(result["total"], 0)
        self.assertFalse(missing.exists())
        result = erase_all(missing)
        self.assertEqual(result["total"], 0)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
