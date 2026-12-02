# -*- coding: utf-8 -*-
"""前序改判后的下游成绩作废、历史保留与幂等刷新测试。"""
from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, security, team_rules_store          # noqa: E402
from app import result_safety                          # noqa: E402
from app.api import scoring, standings                 # noqa: E402
from app.domain import advancement, team_rules         # noqa: E402


class DownstreamRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript((ROOT / "app" / "schema.sql").read_text(encoding="utf-8"))
        team_rules_store.install(self.conn)
        self.uid = security.create_user(self.conn, "tester", "secret", "admin", "测试员")
        eid = db.insert(self.conn, "events", {"name": "下游恢复测试"})
        gid = db.insert(self.conn, "groups", {"event_id": eid, "code": "A", "name": "甲组"})
        cid = db.insert(self.conn, "categories", {
            "group_id": gid, "gender": "male", "kind": "team", "name": "男子三人赛"})
        plan_id = db.insert(self.conn, "plans", {"category_id": cid, "status": "running"})
        stage_id = db.insert(self.conn, "stages", {"plan_id": plan_id, "seq": 1,
                                                   "kind": "single_elim", "name": "淘汰赛"})
        self.plan_id = plan_id
        self.category_id = cid
        self.pids = []
        for index in range(4):
            school_id = db.insert(self.conn, "schools", {"event_id": eid, "name": f"学校{index + 1}"})
            db.insert(self.conn, "school_entries", {"event_id": eid, "group_id": gid, "school_id": school_id})
            team_id = db.insert(self.conn, "teams", {"category_id": cid, "school_id": school_id,
                                                     "name": f"学校{index + 1}队"})
            self.pids.append(db.insert(self.conn, "participations", {
                "event_id": eid, "category_id": cid, "team_id": team_id, "status": "active"}))

        def match(seq, home, away, actual_home, actual_away, source_match=False):
            if source_match:
                home_type, away_type = "match_winner", "match_loser"
                home_source, away_source = home, away
                home_pid = away_pid = None
            else:
                home_type = away_type = "participation"
                home_source = away_source = None
                home_pid, away_pid = home, away
            mid = db.insert(self.conn, "matches", {
                "category_id": cid, "plan_id": plan_id, "stage_id": stage_id, "seq": seq,
                "round_label": f"场次{seq}", "status": "finished", "result_status": "normal",
                "result_version": 1, "home_source_type": home_type, "away_source_type": away_type,
                "home_source_match": home_source, "away_source_match": away_source,
                "home_participation": home_pid, "away_participation": away_pid,
                "home_actual": actual_home, "away_actual": actual_away})
            for set_no in (1, 2):
                db.insert(self.conn, "match_sets", {"match_id": mid, "set_no": set_no,
                    "home_points": 15, "away_points": 9, "winner_side": "home"})
            return mid

        p1, p2, p3, p4 = self.pids
        self.semi1 = match(1, p1, p2, p1, p2)
        self.semi2 = match(2, p3, p4, p3, p4)
        # 决赛/三四名需要分别引用胜者和负者，单独修正两侧来源。
        self.final = match(3, self.semi1, self.semi2, p1, p3, source_match=True)
        self.bronze = match(4, self.semi1, self.semi2, p2, p4, source_match=True)
        self.conn.execute("UPDATE matches SET away_source_type='match_winner' WHERE id=?", (self.final,))
        self.conn.execute("UPDATE matches SET home_source_type='match_loser' WHERE id=?", (self.bronze,))
        db.insert(self.conn, "submissions", {
            "uid": "final-old-v1", "kind": "match", "match_id": self.final,
            "base_version": 0, "payload_hash": "old-hash", "status": "confirmed", "user_id": self.uid})
        db.insert(self.conn, "score_events", {"match_id": self.final, "seq": 1, "kind": "score",
            "set_no": 1, "side": "home", "home_after": 1, "away_after": 0})
        db.insert(self.conn, "settings", {"k": f"recording:match:{self.final}",
            "v": json.dumps({"user_id": self.uid, "token": "old-claim", "started": True})})
        db.insert(self.conn, "display_live", {"match_id": self.final, "event_seq": 9,
            "home_points": 15, "away_points": 9, "home_sets": 2, "away_sets": 0})
        eleven = team_rules.normalize({"schema_version": 1, "max_sets": 3,
            "regular": {"mode": "target", "target_points": 11, "win_by": 1, "point_cap": 11},
            "deciding": None})
        db.update(self.conn, "matches", self.final, {
            "rules_snapshot_json": team_rules.canonical(eleven), "rules_revision": 2,
            "rules_hash": team_rules.fingerprint(eleven)})
        # 人工确认的冠军及其积分，必须在下游作废时退出正式口径。
        db.insert(self.conn, "placements", {
            "category_id": cid, "participation_id": p1, "rank_no": 1,
            "status": "confirmed", "source": "manual", "confirmed_by": self.uid})
        standings.recompute_category_points(self.conn, cid)

    def tearDown(self):
        self.conn.close()

    def test_finished_downstream_is_archived_and_reopened_once(self):
        # 胜方未改变时不得误作废。
        baseline = advancement.refresh_plan(self.conn, self.plan_id)
        self.assertEqual([], baseline["affected"])
        self.assertEqual(0, db.q1(self.conn, "SELECT COUNT(*) AS n FROM match_result_history")["n"])

        # 半决赛 1 改判为客队胜；此时决赛与三四名的原对阵都失效。
        for set_no in (1, 2):
            self.conn.execute("""UPDATE match_sets SET home_points=9,away_points=15,winner_side='away'
                WHERE match_id=? AND set_no=?""", (self.semi1, set_no))
        db.update(self.conn, "matches", self.semi1, {"result_version": 2})
        result = advancement.refresh_plan(
            self.conn, self.plan_id, invalidation_reason="半决赛记录表改判",
            invalidated_by=self.uid, source_match_id=self.semi1)
        self.assertEqual({self.final, self.bronze}, {row["match_id"] for row in result["affected"]})
        self.assertTrue(all(row["invalidated"] for row in result["affected"]))
        self.assertTrue(all(row["new_status"] == "ready" for row in result["affected"]))

        final = db.q1(self.conn, "SELECT * FROM matches WHERE id=?", (self.final,))
        bronze = db.q1(self.conn, "SELECT * FROM matches WHERE id=?", (self.bronze,))
        p1, p2, p3, p4 = self.pids
        self.assertEqual("ready", final["status"])
        self.assertEqual((p2, p3), (final["home_actual"], final["away_actual"]))
        self.assertEqual((p1, p4), (bronze["home_actual"], bronze["away_actual"]))
        self.assertEqual(2, final["result_version"])
        self.assertIsNone(final["result_status"])
        self.assertIn("旧结果已作废", final["note"])

        history = db.q1(self.conn, "SELECT * FROM match_result_history WHERE match_id=?", (self.final,))
        self.assertIsNotNone(history)
        self.assertEqual(1, history["result_version"])
        self.assertEqual("半决赛记录表改判", history["reason"])
        self.assertEqual(self.semi1, history["source_match_id"])
        self.assertEqual(self.uid, history["invalidated_by"])
        self.assertEqual(2, len(json.loads(history["sets_json"])))
        self.assertEqual(1, len(json.loads(history["events_json"])))
        self.assertEqual(1, len(json.loads(history["submissions_json"])))
        self.assertEqual("old-claim", json.loads(history["claim_json"])["token"])
        self.assertEqual((p1, p3), (history["home_participation"], history["away_participation"]))
        self.assertEqual(11, json.loads(history["rules_snapshot_json"])["regular"]["target_points"])

        # 人工冠军必须退出正式名次与积分，不能继续阻挡新名次。
        revalidated = scoring._revalidate_placements(self.conn, self.category_id, downstream_invalidated=True)
        self.assertEqual(1, len(revalidated["manual_review"]))
        manual = db.q1(self.conn, "SELECT * FROM placements WHERE participation_id=?", (p1,))
        self.assertEqual("pending", manual["status"])
        self.assertIsNone(manual["confirmed_by"])
        self.assertEqual(0, db.q1(self.conn, "SELECT COUNT(*) AS n FROM school_points WHERE category_id=?", (self.category_id,))["n"])

        # 当前有效过程和直播已清空；旧提交与回执仍保留供审计。
        self.assertEqual(0, db.q1(self.conn, "SELECT COUNT(*) AS n FROM match_sets WHERE match_id=?", (self.final,))["n"])
        self.assertEqual(0, db.q1(self.conn, "SELECT COUNT(*) AS n FROM score_events WHERE match_id=?", (self.final,))["n"])
        self.assertEqual(1, db.q1(self.conn, "SELECT COUNT(*) AS n FROM submissions WHERE match_id=?", (self.final,))["n"])
        self.assertIsNone(db.q1(self.conn, "SELECT v FROM settings WHERE k=?", (f"recording:match:{self.final}",)))
        self.assertIsNone(db.q1(self.conn, "SELECT match_id FROM display_live WHERE match_id=?", (self.final,)))

        # 同一状态重复刷新不会重复作废、重复历史或推进结果版本。
        again = advancement.refresh_plan(self.conn, self.plan_id)
        self.assertEqual([], again["affected"])
        self.assertEqual(1, db.q1(self.conn, "SELECT COUNT(*) AS n FROM match_result_history WHERE match_id=?", (self.final,))["n"])
        self.assertEqual(2, db.q1(self.conn, "SELECT result_version FROM matches WHERE id=?", (self.final,))[0])

    def test_receipt_tracks_current_result_cycle(self):
        for set_no in (1, 2):
            self.conn.execute("""UPDATE match_sets SET home_points=9,away_points=15,winner_side='away'
                WHERE match_id=? AND set_no=?""", (self.semi1, set_no))
        db.update(self.conn, "matches", self.semi1, {"result_version": 2})
        advancement.refresh_plan(self.conn, self.plan_id, source_match_id=self.semi1)
        old = db.q1(self.conn, "SELECT * FROM submissions WHERE uid='final-old-v1'")
        self.assertEqual("superseded", result_safety.submission_receipt(self.conn, old)["status"])
        historical = result_safety.refresh_receipt(self.conn, {
            "kind": "match", "subject_id": self.final, "applied_version": 1, "status": "confirmed"})
        self.assertEqual("superseded", historical["status"])

        # 新对阵、新版本提交仍是有效回执，旧回执不会因此恢复有效。
        p1, p2, p3, p4 = self.pids
        db.update(self.conn, "matches", self.final, {
            "status": "finished", "result_status": "normal", "result_version": 3,
            "home_actual": p2, "away_actual": p3})
        new_id = db.insert(self.conn, "submissions", {
            "uid": "final-new-v3", "kind": "match", "match_id": self.final,
            "base_version": 2, "payload_hash": "new-hash", "status": "confirmed",
            "home_participation": p2, "away_participation": p3, "user_id": self.uid})
        current = db.q1(self.conn, "SELECT * FROM submissions WHERE id=?", (new_id,))
        self.assertEqual("confirmed", result_safety.submission_receipt(self.conn, current)["status"])
        self.assertEqual("superseded", result_safety.submission_receipt(self.conn, old)["status"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
