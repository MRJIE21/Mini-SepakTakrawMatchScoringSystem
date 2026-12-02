# -*- coding: utf-8 -*-
"""BUG-03/04/05 的最小回归测试。

运行：python -B tests/minor_fixes.test.py
"""
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import access, db, list_revision, match_listing, team_rules_store  # noqa: E402
from app.api import standings  # noqa: E402
from app.api.schedule_read import plan_detail  # noqa: E402
from app.errors import ApiError  # noqa: E402


def fresh_conn():
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / 'app' / 'schema.sql').read_text(encoding='utf-8'))
    team_rules_store.install(conn)
    list_revision.install(conn)
    return conn


class RequestContext(SimpleNamespace):
    def arg(self, name, default=None):
        return getattr(self, 'args', {}).get(name, default)


class ViewerScheduleTests(unittest.TestCase):
    """列表、赛程投影和直接详情必须使用同一只读有效赛程口径。"""

    CASES = (
        ('managed_confirmed', 'draft', 'round_robin', 'confirmed', True),
        ('managed_draft', 'locked', 'round_robin', 'draft', False),
        ('legacy_locked', 'locked', 'single_elim', None, True),
        ('legacy_running', 'running', 'placement', None, True),
        ('legacy_archived', 'archived', 'gauntlet', None, True),
        ('custom_draft', 'draft', 'custom', None, True),
        ('custom_managed_draft', 'draft', 'custom', 'draft', False),
        ('legacy_draft', 'draft', 'round_robin', None, False),
        ('custom_pending', 'draft', 'custom', None, True),
        ('custom_void', 'draft', 'custom', None, True),
        ('custom_inactive', 'draft', 'custom', None, True),
        ('custom_review', 'draft', 'custom', None, True),
        ('managed_void', 'draft', 'round_robin', 'confirmed', True),
        ('managed_pending_draft', 'draft', 'round_robin', 'draft', False),
    )

    STATUS = {'custom_pending': 'pending', 'custom_void': 'void', 'managed_void': 'void',
              'managed_pending_draft': 'pending'}
    RESET = {'custom_inactive': 'inactive', 'custom_review': 'review'}

    def setUp(self):
        self.conn = fresh_conn()
        event_id = db.insert(self.conn, 'events', {'name': '只读赛程测试'})
        self.plans = {}
        self.matches = {}
        for seq, (key, plan_status, stage_kind, managed_state, _visible) in enumerate(self.CASES, 1):
            group_id = db.insert(self.conn, 'groups', {
                'event_id': event_id, 'code': f'G{seq}', 'name': f'组{seq}', 'seq': seq})
            category_id = db.insert(self.conn, 'categories', {
                'group_id': group_id, 'gender': 'male', 'kind': 'team', 'name': f'项目{seq}'})
            plan_id = db.insert(self.conn, 'plans', {'category_id': category_id, 'status': plan_status})
            params = {'schedule_meta': {'state': managed_state}} if managed_state else {}
            stage_id = db.insert(self.conn, 'stages', {
                'plan_id': plan_id, 'seq': 1, 'kind': stage_kind,
                'name': key, 'params_json': json.dumps(params)})
            match_id = db.insert(self.conn, 'matches', {
                'category_id': category_id, 'plan_id': plan_id, 'stage_id': stage_id,
                'seq': 1, 'round_no': 1, 'round_label': key,
                'status': self.STATUS.get(key, 'ready'),
                'reset_state': self.RESET.get(key, 'none'),
                'home_source_type': 'participation', 'away_source_type': 'participation'})
            self.plans[key] = plan_id
            self.matches[key] = match_id

    def tearDown(self):
        self.conn.close()

    def ctx(self, role):
        return RequestContext(conn=self.conn, user={'id': 1, 'role': role}, args={}, path='')

    def test_match_lists_for_viewer_and_display_operator(self):
        expected = {key for key, *_rest, visible in self.CASES if visible}
        for role in ('viewer', 'display_operator'):
            with self.subTest(role=role):
                result = match_listing.list_page(self.ctx(role))
                self.assertEqual({m['round_label'] for m in result['matches']}, expected)
                self.assertEqual(result['total'], len(expected))

    def test_schedule_projection_uses_the_same_stage_visibility(self):
        for role in ('viewer', 'display_operator'):
            for key, _status, _kind, _managed, visible in self.CASES:
                with self.subTest(role=role, case=key):
                    plan = db.q1(self.conn, 'SELECT * FROM plans WHERE id=?', (self.plans[key],))
                    detail = plan_detail(self.conn, plan, include_matches=False, include_pools=True)
                    result = access.filter_result(self.ctx(role), {'plan': detail})
                    if visible:
                        self.assertIsNotNone(result['plan'])
                        self.assertEqual([s['name'] for s in result['plan']['stages']], [key])
                    else:
                        self.assertIsNone(result['plan'])

    def test_direct_detail_uses_the_same_visibility(self):
        for role in ('viewer', 'display_operator'):
            for key, _status, _kind, _managed, visible in self.CASES:
                with self.subTest(role=role, case=key):
                    row = db.q1(self.conn, 'SELECT * FROM matches WHERE id=?', (self.matches[key],))
                    result = {'match': dict(row)}
                    if visible:
                        self.assertEqual(access.filter_result(self.ctx(role), result)['match']['id'], row['id'])
                    else:
                        with self.assertRaises(ApiError) as raised:
                            access.filter_result(self.ctx(role), result)
                        self.assertEqual(raised.exception.status, 403)

    def test_recorder_and_admin_filters_are_unchanged(self):
        for role in ('recorder', 'admin'):
            with self.subTest(role=role):
                self.assertEqual(match_listing.list_page(self.ctx(role))['total'], len(self.CASES))
                row = db.q1(self.conn, 'SELECT * FROM matches WHERE id=?',
                            (self.matches['managed_draft'],))
                result = access.filter_result(self.ctx(role), {'match': dict(row)})
                self.assertEqual(result['match']['id'], row['id'])


class AutoPlacementTests(unittest.TestCase):
    def setUp(self):
        self.conn = fresh_conn()
        self.uid = db.insert(self.conn, 'users', {
            'username': 'organizer', 'password_hash': 'x', 'salt': 'x', 'role': 'organizer'})
        event_id = db.insert(self.conn, 'events', {'name': '自动名次测试'})
        group_id = db.insert(self.conn, 'groups', {'event_id': event_id, 'code': 'A', 'name': '甲组'})
        self.category_id = db.insert(self.conn, 'categories', {
            'group_id': group_id, 'gender': 'male', 'kind': 'team', 'name': '男子三人赛'})
        db.insert(self.conn, 'plans', {'category_id': self.category_id, 'status': 'locked'})
        self.parts = []
        for name in ('一中', '二中'):
            school_id = db.insert(self.conn, 'schools', {'event_id': event_id, 'name': name})
            team_id = db.insert(self.conn, 'teams', {
                'category_id': self.category_id, 'school_id': school_id, 'name': f'{name}队'})
            self.parts.append(db.insert(self.conn, 'participations', {
                'event_id': event_id, 'category_id': self.category_id,
                'team_id': team_id, 'status': 'active'}))
        self.ctx = RequestContext(
            conn=self.conn, params={'category_id': str(self.category_id)}, body={},
            user={'id': self.uid, 'role': 'organizer'})

    def tearDown(self):
        self.conn.close()

    def derived(self, ranks=None):
        ranks = ranks or (1, 2)
        return [
            {'participation_id': self.parts[0], 'rank_no': ranks[0], 'source': 'auto', 'note': '决赛'},
            {'participation_id': self.parts[1], 'rank_no': ranks[1], 'source': 'standings', 'note': '小组名次确认'},
        ]

    def placement_snapshot(self):
        rows = db.q(self.conn, '''SELECT participation_id,rank_no,status,source,note,version,
                                      confirmed_by,confirmed_at
                                   FROM placements WHERE category_id=? ORDER BY participation_id''',
                    (self.category_id,))
        return [dict(r) for r in rows]

    def test_identical_confirmed_results_are_a_true_noop(self):
        with mock.patch.object(standings, 'derive_placements', return_value=(self.derived(), [])), \
                mock.patch.object(standings, 'recompute_category_points',
                                  wraps=standings.recompute_category_points) as recompute, \
                mock.patch.object(standings.security, 'audit',
                                  wraps=standings.security.audit) as audit:
            first = standings.auto_placements(self.ctx)
            self.assertEqual(first['saved'], 2)
            self.assertEqual(recompute.call_count, 1)
            self.assertEqual(audit.call_count, 1)

            before_placements = self.placement_snapshot()
            before_points = [dict(r) for r in db.q(
                self.conn, 'SELECT * FROM school_points WHERE category_id=? ORDER BY id', (self.category_id,))]
            before_audits = db.q1(self.conn, 'SELECT COUNT(*) AS n FROM audit_logs')['n']
            recompute.reset_mock()
            audit.reset_mock()

            second = standings.auto_placements(self.ctx)
            self.assertEqual(second['saved'], 0)
            self.assertEqual(second['conflicts'], [])
            recompute.assert_not_called()
            audit.assert_not_called()
            self.assertEqual(self.placement_snapshot(), before_placements)
            self.assertEqual([dict(r) for r in db.q(
                self.conn, 'SELECT * FROM school_points WHERE category_id=? ORDER BY id', (self.category_id,))],
                before_points)
            self.assertEqual(db.q1(self.conn, 'SELECT COUNT(*) AS n FROM audit_logs')['n'], before_audits)

    def test_actual_changes_still_update_recompute_and_audit(self):
        with mock.patch.object(standings, 'derive_placements', return_value=(self.derived(), [])):
            standings.auto_placements(self.ctx)
        before = {r['participation_id']: r['version'] for r in self.placement_snapshot()}
        with mock.patch.object(standings, 'derive_placements', return_value=(self.derived((2, 1)), [])), \
                mock.patch.object(standings, 'recompute_category_points',
                                  wraps=standings.recompute_category_points) as recompute, \
                mock.patch.object(standings.security, 'audit',
                                  wraps=standings.security.audit) as audit:
            result = standings.auto_placements(self.ctx)
        self.assertEqual(result['saved'], 2)
        self.assertEqual(recompute.call_count, 1)
        self.assertEqual(audit.call_count, 1)
        after = {r['participation_id']: r for r in self.placement_snapshot()}
        self.assertEqual(after[self.parts[0]]['rank_no'], 2)
        self.assertEqual(after[self.parts[1]]['rank_no'], 1)
        for pid in self.parts:
            self.assertEqual(after[pid]['version'], before[pid] + 1)

    def test_identical_pending_results_are_also_a_true_noop(self):
        self.ctx.body = {'confirm': False}
        with mock.patch.object(standings, 'derive_placements', return_value=(self.derived(), [])), \
                mock.patch.object(standings, 'recompute_category_points',
                                  wraps=standings.recompute_category_points) as recompute, \
                mock.patch.object(standings.security, 'audit',
                                  wraps=standings.security.audit) as audit:
            first = standings.auto_placements(self.ctx)
            self.assertEqual(first['saved'], 2)
            self.assertTrue(all(r['status'] == 'pending' for r in self.placement_snapshot()))
            before = self.placement_snapshot()
            before_audits = db.q1(self.conn, 'SELECT COUNT(*) AS n FROM audit_logs')['n']
            recompute.reset_mock()
            audit.reset_mock()
            second = standings.auto_placements(self.ctx)
            self.assertEqual(second['saved'], 0)
            recompute.assert_not_called()
            audit.assert_not_called()
            self.assertEqual(self.placement_snapshot(), before)
            self.assertEqual(db.q1(self.conn, 'SELECT COUNT(*) AS n FROM audit_logs')['n'], before_audits)

    def test_downstream_invalidated_manual_rank_can_be_rederived(self):
        db.insert(self.conn, 'placements', {
            'category_id': self.category_id, 'participation_id': self.parts[0],
            'rank_no': 1, 'status': 'pending', 'source': 'manual',
            'note': '前序改判导致相关场次旧结果作废，人工名次需重新核对', 'version': 2})
        derived = [{'participation_id': self.parts[1], 'rank_no': 1,
                    'source': 'auto', 'note': '新决赛'}]
        with mock.patch.object(standings, 'derive_placements', return_value=(derived, [])):
            result = standings.auto_placements(self.ctx)
        self.assertEqual(result['saved'], 1)
        self.assertEqual(result['conflicts'], [])
        regenerated = db.q1(self.conn, 'SELECT * FROM placements WHERE participation_id=?',
                            (self.parts[1],))
        self.assertEqual((regenerated['rank_no'], regenerated['source'], regenerated['status']),
                         (1, 'auto', 'confirmed'))

    def test_ordinary_pending_manual_rank_is_not_overwritten(self):
        db.insert(self.conn, 'placements', {
            'category_id': self.category_id, 'participation_id': self.parts[0],
            'rank_no': 1, 'status': 'pending', 'source': 'manual', 'note': '人工待核对'})
        derived = [{'participation_id': self.parts[1], 'rank_no': 1,
                    'source': 'auto', 'note': '决赛'}]
        with mock.patch.object(standings, 'derive_placements', return_value=(derived, [])):
            result = standings.auto_placements(self.ctx)
        self.assertEqual(result['saved'], 0)
        self.assertEqual(result['conflicts'][0]['held_by'], self.parts[0])
        manual = db.q1(self.conn, 'SELECT * FROM placements WHERE participation_id=?', (self.parts[0],))
        self.assertEqual((manual['source'], manual['status'], manual['version'], manual['note']),
                         ('manual', 'pending', 1, '人工待核对'))
        self.assertIsNone(db.q1(self.conn, 'SELECT * FROM placements WHERE participation_id=?',
                                (self.parts[1],)))

    def test_manual_rank_conflict_is_preserved(self):
        db.insert(self.conn, 'placements', {
            'category_id': self.category_id, 'participation_id': self.parts[0],
            'rank_no': 1, 'status': 'confirmed', 'source': 'manual', 'note': '现场确认'})
        derived = [{'participation_id': self.parts[1], 'rank_no': 1,
                    'source': 'auto', 'note': '决赛'}]
        with mock.patch.object(standings, 'derive_placements', return_value=(derived, [])):
            result = standings.auto_placements(self.ctx)
        self.assertEqual(result['saved'], 0)
        self.assertEqual(result['conflicts'][0]['held_by'], self.parts[0])
        manual = db.q1(self.conn, 'SELECT * FROM placements WHERE participation_id=?', (self.parts[0],))
        self.assertEqual((manual['rank_no'], manual['source'], manual['version']), (1, 'manual', 1))
        self.assertIsNone(db.q1(self.conn, 'SELECT * FROM placements WHERE participation_id=?',
                                (self.parts[1],)))


class ResultsSourceTests(unittest.TestCase):
    def test_incomplete_matches_have_one_error_and_no_force_path(self):
        source = (ROOT / 'web' / 'js' / 'views' / 'results.js').read_text(encoding='utf-8')
        self.assertIn("e.code === 'matches_incomplete'", source)
        self.assertIn('请先完成全部场次后再确认名次', source)
        self.assertNotIn('askForceConfirm', source)
        self.assertNotIn('强制确认', source)
        self.assertNotRegex(source, r'\bforce\s*:')
        self.assertNotIn('doConfirm({})', source)
        self.assertNotIn('...extra', source)


if __name__ == '__main__':
    unittest.main(verbosity=2)
