# -*- coding: utf-8 -*-
"""三人赛团体总分倍率（可配置）后端测试。

运行：python tests/team_multiplier.test.py
覆盖：积分参数、旧库迁移、重算持久化、倍率保存保护、并列确认清除、个人赛不受影响。
"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db                                   # noqa: E402
from app.api import standings                        # noqa: E402
from app.api.common import team_points_multiplier    # noqa: E402
from app.domain import points                        # noqa: E402
from app.errors import ApiError                      # noqa: E402

SCHEMA = (ROOT / 'app' / 'schema.sql').read_text(encoding='utf-8')


def fresh_conn(with_column=True):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    text = SCHEMA if with_column else SCHEMA.replace('  team_points_multiplier INTEGER NOT NULL DEFAULT 2,\n', '')
    conn.executescript(text)
    return conn


def seed(conn):
    eid = db.insert(conn, 'events', {'name': '倍率测试赛'})
    gid = db.insert(conn, 'groups', {'event_id': eid, 'code': '甲', 'name': '甲组'})
    team_cat = db.insert(conn, 'categories', {'group_id': gid, 'gender': 'male', 'kind': 'team', 'name': '男子三人赛'})
    ind_cat = db.insert(conn, 'categories', {'group_id': gid, 'gender': 'male', 'kind': 'individual', 'name': '男子个人赛'})
    schools, parts = [], {}
    for name in ('一中', '二中'):
        sid = db.insert(conn, 'schools', {'event_id': eid, 'name': name})
        db.insert(conn, 'school_entries', {'event_id': eid, 'group_id': gid, 'school_id': sid})
        schools.append(sid)
    for index, (sid, name) in enumerate(zip(schools, ('一中', '二中'))):
        tid = db.insert(conn, 'teams', {'category_id': team_cat, 'school_id': sid, 'name': f'{name}队'})
        parts[f'team{index}'] = db.insert(conn, 'participations',
                                          {'event_id': eid, 'category_id': team_cat, 'team_id': tid, 'status': 'active'})
    aid = db.insert(conn, 'athletes', {'group_id': gid, 'school_id': schools[0], 'name': '队员甲', 'gender': 'male'})
    parts['ind'] = db.insert(conn, 'participations',
                             {'event_id': eid, 'category_id': ind_cat, 'athlete_id': aid, 'status': 'active'})
    db.insert(conn, 'placements', {'category_id': team_cat, 'participation_id': parts['team0'],
                                   'rank_no': 1, 'status': 'confirmed', 'source': 'manual'})
    db.insert(conn, 'placements', {'category_id': team_cat, 'participation_id': parts['team1'],
                                   'rank_no': 2, 'status': 'confirmed', 'source': 'manual'})
    db.insert(conn, 'placements', {'category_id': ind_cat, 'participation_id': parts['ind'],
                                   'rank_no': 1, 'status': 'confirmed', 'source': 'individual'})
    return eid, gid, team_cat, ind_cat, schools, parts


class MultiplierTests(unittest.TestCase):
    def setUp(self):
        self.conn = fresh_conn()
        self.eid, self.gid, self.team_cat, self.ind_cat, self.schools, self.parts = seed(self.conn)

    def tearDown(self):
        self.conn.close()

    def save(self, value, expected=None):
        if expected is None:
            expected = team_points_multiplier(self.conn, self.eid)
        with db.tx(self.conn):
            return standings.save_event_multiplier(self.conn, self.eid,
                                                   {'multiplier': value, 'expected_multiplier': expected})

    # -------------------------------------------------- 纯函数
    def test_placement_points_parameter(self):
        self.assertEqual(points.placement_points(1, 'team'), (9, 2, 18))
        self.assertEqual(points.placement_points(1, 'team', team_multiplier=3), (9, 3, 27))
        self.assertEqual(points.placement_points(2, 'team', team_multiplier=1), (7, 1, 7))
        self.assertEqual(points.placement_points(1, 'individual', team_multiplier=5), (9, 1, 9))
        self.assertEqual(points.placement_points(9, 'team', team_multiplier=3), (0, 3, 0))
        self.assertEqual(points.placement_points(None, 'team', team_multiplier=3), (0, 3, 0))

    # -------------------------------------------------- 迁移
    def test_migration_adds_column_with_default(self):
        conn = fresh_conn(with_column=False)
        try:
            eid = db.insert(conn, 'events', {'name': '旧库'})
            db._migrate(conn)
            self.assertEqual(team_points_multiplier(conn, eid), 2)
        finally:
            conn.close()

    # -------------------------------------------------- 重算与持久化
    def test_recompute_uses_event_multiplier(self):
        db.update(self.conn, 'events', self.eid, {'team_points_multiplier': 3})
        standings.recompute_category_points(self.conn, self.team_cat)
        rows = db.q(self.conn, 'SELECT * FROM school_points WHERE category_id=? ORDER BY rank_no', (self.team_cat,))
        self.assertEqual([(r['base_points'], r['multiplier'], r['points']) for r in rows],
                         [(9, 3, 27), (7, 3, 21)])
        standings.recompute_category_points(self.conn, self.ind_cat)
        ind = db.q1(self.conn, 'SELECT * FROM school_points WHERE category_id=?', (self.ind_cat,))
        self.assertEqual((ind['multiplier'], ind['points']), (1, 9))

    def test_save_recomputes_and_clears_tiebreaks(self):
        standings.recompute_category_points(self.conn, self.team_cat)
        db.insert(self.conn, 'school_tiebreaks', {'group_id': self.gid, 'school_id': self.schools[0], 'manual_order': 1})
        db.insert(self.conn, 'school_tiebreaks', {'group_id': self.gid, 'school_id': self.schools[1], 'manual_order': 2})
        result = self.save(3)
        self.assertTrue(result['changed'])
        self.assertEqual(result['before'], 2)
        self.assertEqual(result['recomputed_categories'], 1)
        self.assertEqual(result['recomputed_rows'], 2)
        self.assertEqual(result['cleared_tiebreaks'], 2)
        self.assertEqual(team_points_multiplier(self.conn, self.eid), 3)
        rows = db.q(self.conn, 'SELECT points FROM school_points WHERE category_id=? ORDER BY rank_no', (self.team_cat,))
        self.assertEqual([r['points'] for r in rows], [27, 21])
        self.assertEqual(db.q(self.conn, 'SELECT * FROM school_tiebreaks WHERE group_id=?', (self.gid,)), [])
        totals = standings.group_school_totals(self.conn, self.gid)
        self.assertEqual(sorted(r['total'] for r in totals['rows']), [21, 27])

    def test_totals_follow_multiplier_change(self):
        standings.recompute_category_points(self.conn, self.team_cat)
        standings.recompute_category_points(self.conn, self.ind_cat)
        before = {r['school_id']: r['total'] for r in standings.group_school_totals(self.conn, self.gid)['rows']}
        self.assertEqual(before[self.schools[0]], 18 + 9)  # 三人赛第一 9×2 + 个人赛第一 9
        self.assertEqual(before[self.schools[1]], 14)
        self.save(1)
        after = {r['school_id']: r['total'] for r in standings.group_school_totals(self.conn, self.gid)['rows']}
        self.assertEqual(after[self.schools[0]], 9 + 9)
        self.assertEqual(after[self.schools[1]], 7)

    # -------------------------------------------------- 保存保护
    def test_noop_save(self):
        result = self.save(2)
        self.assertFalse(result['changed'])
        self.assertEqual(result['recomputed_rows'], 0)

    def test_invalid_values_rejected(self):
        for bad in (0, 11, -1, 2.5, '2', None):
            with self.assertRaises(ApiError) as ctx:
                self.save(bad)
            self.assertEqual(ctx.exception.code, 'invalid_multiplier')

    def test_expected_conflict(self):
        self.save(3)
        with self.assertRaises(ApiError) as ctx:
            self.save(5, expected=2)
        self.assertEqual(ctx.exception.code, 'multiplier_conflict')
        self.assertEqual(ctx.exception.detail['multiplier'], 3)
        self.assertEqual(team_points_multiplier(self.conn, self.eid), 3)

    def test_invalid_saved_value_detected(self):
        db.update(self.conn, 'events', self.eid, {'team_points_multiplier': 99})
        with self.assertRaises(ApiError) as ctx:
            team_points_multiplier(self.conn, self.eid)
        self.assertEqual(ctx.exception.code, 'invalid_multiplier')


if __name__ == '__main__':
    unittest.main(verbosity=2)