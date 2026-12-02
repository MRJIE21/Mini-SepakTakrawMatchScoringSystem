# -*- coding: utf-8 -*-
"""阶段规则（毽球 15/11 分制适配）后端测试。

运行：python tests/stage_rules.test.py
覆盖：解析优先级、11 分边界、冻结不变性、revision 冲突、schedule_meta 保留、
      决赛角色命中、与赛事规则修改的交互。
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, team_rules_store as store          # noqa: E402
from app.domain import team_rules, validation          # noqa: E402
from app.errors import ApiError                        # noqa: E402

RULES_15 = team_rules.normalize(None)  # 默认：3局2胜，15分直接获胜
RULES_11 = team_rules.normalize({'schema_version': 1, 'max_sets': 3,
                                 'regular': {'mode': 'target', 'target_points': 11, 'win_by': 1, 'point_cap': 11},
                                 'deciding': None})
RULES_21 = team_rules.normalize({'schema_version': 1, 'max_sets': 3,
                                 'regular': {'mode': 'target', 'target_points': 21, 'win_by': 2, 'point_cap': 25},
                                 'deciding': None})


def fresh_conn():
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / 'app' / 'schema.sql').read_text(encoding='utf-8'))
    store.install(conn)
    return conn


def seed(conn):
    eid = db.insert(conn, 'events', {'name': '毽球测试赛'})
    gid = db.insert(conn, 'groups', {'event_id': eid, 'code': '甲', 'name': '甲组'})
    cid = db.insert(conn, 'categories', {'group_id': gid, 'gender': 'male', 'kind': 'team', 'name': '男子三人赛'})
    pid = db.insert(conn, 'plans', {'category_id': cid, 'status': 'locked'})
    stages = {}
    for key, kind, name in (('group', 'round_robin', '小组赛'), ('knockout', 'single_elim', '淘汰赛'),
                            ('finals', 'custom', '决赛阶段')):
        stages[key] = db.insert(conn, 'stages', {'plan_id': pid, 'seq': len(stages) + 1, 'kind': kind, 'name': name})
    # 给淘汰赛阶段写入结构元数据，验证规则保存不会覆盖它
    meta = {'version': 1, 'revision': 3, 'state': 'confirmed', 'definition': {'purpose': 'knockout', 'name': '淘汰赛'}}
    db.update(conn, 'stages', stages['knockout'], {'params_json': json.dumps({'schedule_meta': meta}, ensure_ascii=False)})

    def match(stage, seq, label, role='', winner=None, loser=None, status='ready'):
        return db.insert(conn, 'matches', {
            'category_id': cid, 'plan_id': pid, 'stage_id': stages[stage], 'seq': seq,
            'round_no': seq, 'round_label': label, 'schedule_role': role,
            'winner_rank': winner, 'loser_rank': loser, 'status': status,
            'home_source_type': 'participation', 'away_source_type': 'participation'})

    ids = {
        'group_m': match('group', 1, '小组赛第1轮'),
        'semi': match('knockout', 1, '半决赛'),
        'final': match('knockout', 2, '冠亚军赛', 'final', 1, 2),
        'bronze': match('knockout', 3, '三四名决赛', 'bronze', 3, 4),
        'finals_1': match('finals', 1, '决赛第1场'),
        'finals_2': match('finals', 2, '决赛第2场'),
    }
    return eid, cid, pid, stages, ids


def resolve(conn, mid):
    return store.match_rules(conn, db.q1(conn, 'SELECT * FROM matches WHERE id=?', (mid,)))


def save(conn, stage_id, override=None, finals=None, base=None):
    if base is None:
        base = store.stage_impact(conn, stage_id)['revision']
    with db.tx(conn):
        return store.save_stage(conn, stage_id, {'base_revision': base, 'override': override, 'finals': finals})


class StageRulesTests(unittest.TestCase):
    def setUp(self):
        self.conn = fresh_conn()
        self.eid, self.cid, self.pid, self.stages, self.ids = seed(self.conn)

    def tearDown(self):
        self.conn.close()

    # -------------------------------------------------- 解析优先级
    def test_default_inherits_event(self):
        for mid in self.ids.values():
            info = resolve(self.conn, mid)
            self.assertEqual(info['rules_scope'], 'event')
            self.assertEqual(info['rules'], RULES_15)
            self.assertEqual(info['rules_state'], 'inherited')

    def test_stage_override_applies_to_whole_stage(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        for key in ('finals_1', 'finals_2'):
            info = resolve(self.conn, self.ids[key])
            self.assertEqual(info['rules_scope'], 'stage')
            self.assertEqual(info['rules'], RULES_11)
        self.assertEqual(resolve(self.conn, self.ids['group_m'])['rules'], RULES_15)
        self.assertEqual(resolve(self.conn, self.ids['final'])['rules'], RULES_15)

    def test_finals_roles_inside_knockout(self):
        save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': ['final', 'bronze']})
        self.assertEqual(resolve(self.conn, self.ids['final'])['rules_scope'], 'stage_finals')
        self.assertEqual(resolve(self.conn, self.ids['final'])['rules'], RULES_11)
        self.assertEqual(resolve(self.conn, self.ids['bronze'])['rules'], RULES_11)
        self.assertEqual(resolve(self.conn, self.ids['semi'])['rules_scope'], 'event')
        self.assertEqual(resolve(self.conn, self.ids['semi'])['rules'], RULES_15)

    def test_semifinal_scope_by_label(self):
        save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': ['final', 'bronze', 'semifinal']})
        self.assertEqual(resolve(self.conn, self.ids['semi'])['rules_scope'], 'stage_finals')
        self.assertEqual(resolve(self.conn, self.ids['semi'])['rules'], RULES_11)

    def test_impact_and_resave_with_finals_configured(self):
        # 回归：stage_impact 在已配置决赛规则时必须能处理 sqlite3.Row 场次行
        save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': ['final', 'bronze']})
        impact = store.stage_impact(self.conn, self.stages['knockout'])
        self.assertEqual(impact['finals_match_count'], 2)
        self.assertEqual(impact['future_matches'], 3)
        _, changed = save(self.conn, self.stages['knockout'],
                          finals={'rules': RULES_11, 'scope': ['final', 'bronze', 'semifinal']})
        self.assertTrue(changed)
        impact = store.stage_impact(self.conn, self.stages['knockout'])
        self.assertEqual(impact['finals_match_count'], 3)

    def test_override_plus_finals_precedence(self):
        save(self.conn, self.stages['knockout'], override=RULES_21,
             finals={'rules': RULES_11, 'scope': ['final']})
        self.assertEqual(resolve(self.conn, self.ids['semi'])['rules_scope'], 'stage')
        self.assertEqual(resolve(self.conn, self.ids['semi'])['rules'], RULES_21)
        self.assertEqual(resolve(self.conn, self.ids['final'])['rules_scope'], 'stage_finals')
        self.assertEqual(resolve(self.conn, self.ids['final'])['rules'], RULES_11)
        self.assertEqual(resolve(self.conn, self.ids['bronze'])['rules'], RULES_21)

    def test_placement_finals_equivalents(self):
        mid = db.insert(self.conn, 'matches', {
            'category_id': self.cid, 'plan_id': self.pid, 'stage_id': self.stages['knockout'], 'seq': 9,
            'round_no': 1, 'round_label': '第1—2名', 'schedule_role': 'placement', 'winner_rank': 1, 'loser_rank': 2,
            'status': 'ready', 'home_source_type': 'participation', 'away_source_type': 'participation'})
        save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': ['final']})
        self.assertEqual(resolve(self.conn, mid)['rules_scope'], 'stage_finals')

    # -------------------------------------------------- 冻结不变性
    def test_frozen_match_keeps_rules_after_stage_change(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        with db.tx(self.conn):
            store.freeze(self.conn, db.q1(self.conn, 'SELECT * FROM matches WHERE id=?', (self.ids['finals_1'],)))
        save(self.conn, self.stages['finals'], override=RULES_21)
        frozen = resolve(self.conn, self.ids['finals_1'])
        self.assertEqual(frozen['rules_state'], 'frozen')
        self.assertEqual(frozen['rules'], RULES_11)
        self.assertEqual(resolve(self.conn, self.ids['finals_2'])['rules'], RULES_21)

    def test_started_match_frozen_under_old_rules_on_save(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        # 模拟已领取但未提交：存在 recording 设置即视为已开始
        db.insert(self.conn, 'settings', {'k': f"recording:match:{self.ids['finals_2']}",
                                          'v': json.dumps({'user_id': 1, 'token': 't', 'started': True})})
        save(self.conn, self.stages['finals'], override=RULES_21)
        frozen = resolve(self.conn, self.ids['finals_2'])
        self.assertEqual(frozen['rules_state'], 'frozen')
        self.assertEqual(frozen['rules'], RULES_11)

    def test_event_rule_change_does_not_override_stage(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        with db.tx(self.conn):
            store.save_event(self.conn, self.eid, RULES_21,
                             {'expected_revision': 1,
                              'impact_token': store.event_impact(self.conn, self.eid)['impact_token']})
        self.assertEqual(resolve(self.conn, self.ids['finals_1'])['rules'], RULES_11)
        self.assertEqual(resolve(self.conn, self.ids['group_m'])['rules'], RULES_21)

    def test_tampered_snapshot_rejected(self):
        with db.tx(self.conn):
            store.freeze(self.conn, db.q1(self.conn, 'SELECT * FROM matches WHERE id=?', (self.ids['finals_1'],)))
        db.update(self.conn, 'matches', self.ids['finals_1'], {'rules_hash': '0' * 64})
        with self.assertRaises(ApiError) as ctx:
            resolve(self.conn, self.ids['finals_1'])
        self.assertEqual(ctx.exception.code, 'invalid_saved_rules')

    # -------------------------------------------------- 保存保护
    def test_stale_revision_conflict(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        with self.assertRaises(ApiError) as ctx:
            save(self.conn, self.stages['finals'], override=RULES_21, base=1)
        self.assertEqual(ctx.exception.code, 'stale_revision')

    def test_invalid_rules_rejected(self):
        bad = {'schema_version': 1, 'max_sets': 3,
               'regular': {'mode': 'target', 'target_points': 1, 'win_by': 1, 'point_cap': 1}, 'deciding': None}
        with self.assertRaises(ApiError) as ctx:
            save(self.conn, self.stages['finals'], override=bad)
        self.assertEqual(ctx.exception.code, 'invalid_rules')

    def test_invalid_finals_scope_rejected(self):
        with self.assertRaises(ApiError):
            save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': ['quarterfinal']})
        with self.assertRaises(ApiError):
            save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': []})

    def test_noop_save_keeps_revision(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        before = store.stage_impact(self.conn, self.stages['finals'])
        _, changed = save(self.conn, self.stages['finals'], override=RULES_11)
        self.assertFalse(changed)
        self.assertEqual(store.stage_impact(self.conn, self.stages['finals'])['revision'], before['revision'])

    def test_clear_override_back_to_event(self):
        save(self.conn, self.stages['finals'], override=RULES_11)
        save(self.conn, self.stages['finals'], override=None)
        info = resolve(self.conn, self.ids['finals_1'])
        self.assertEqual(info['rules_scope'], 'event')
        self.assertEqual(info['rules'], RULES_15)

    def test_schedule_meta_preserved(self):
        save(self.conn, self.stages['knockout'], finals={'rules': RULES_11, 'scope': ['final']})
        stage = db.q1(self.conn, 'SELECT * FROM stages WHERE id=?', (self.stages['knockout'],))
        params = json.loads(stage['params_json'])
        self.assertEqual(params['schedule_meta']['revision'], 3)
        self.assertEqual(params['schedule_meta']['definition']['purpose'], 'knockout')
        self.assertIn('team_rules', params)
        # 结构编辑（save_meta）也不得覆盖阶段规则
        from app.api.schedule import save_meta
        with db.tx(self.conn):
            save_meta(self.conn, self.stages['knockout'], {**params['schedule_meta'], 'revision': 4})
        stage = db.q1(self.conn, 'SELECT * FROM stages WHERE id=?', (self.stages['knockout'],))
        params = json.loads(stage['params_json'])
        self.assertEqual(params['schedule_meta']['revision'], 4)
        self.assertEqual(params['team_rules']['finals']['rules'], RULES_11)

    def test_impact_counts(self):
        with db.tx(self.conn):
            store.freeze(self.conn, db.q1(self.conn, 'SELECT * FROM matches WHERE id=?', (self.ids['finals_1'],)))
        save(self.conn, self.stages['finals'], override=RULES_11)
        impact = store.stage_impact(self.conn, self.stages['finals'])
        self.assertEqual(impact['total_matches'], 2)
        self.assertEqual(impact['frozen_matches'], 1)
        self.assertEqual(impact['future_matches'], 1)
        self.assertEqual(impact['event_rules_summary'], team_rules.summary(RULES_15))

    # -------------------------------------------------- 11 分引擎边界
    def test_eleven_point_boundaries(self):
        rule = RULES_11['regular']
        self.assertEqual(team_rules.winner(11, 10, rule), 'home')
        self.assertEqual(team_rules.winner(10, 11, rule), 'away')
        self.assertIsNone(team_rules.winner(10, 10, rule))
        self.assertTrue(team_rules.legal_score(11, 10, rule))
        self.assertTrue(team_rules.legal_score(10, 9, rule))
        self.assertFalse(team_rules.legal_score(12, 10, rule))
        self.assertFalse(team_rules.legal_score(11, 11, rule))
        self.assertFalse(team_rules.legal_score(12, 11, rule))

    def test_package_validation_with_eleven(self):
        sets = [{'set_no': 1, 'home_points': 11, 'away_points': 9, 'winner_side': 'home'},
                {'set_no': 2, 'home_points': 11, 'away_points': 8, 'winner_side': 'home'}]
        self.assertEqual(validation.validate_team_package(sets=sets, events=[], result_status='normal',
                                                          require_events=False, rules=RULES_11), [])
        errors = validation.validate_team_package(sets=sets, events=[], result_status='normal',
                                                  require_events=False, rules=RULES_15)
        self.assertTrue(errors)  # 11:9 在 15 分制下不是合法完赛比分
        fifteen = [{'set_no': 1, 'home_points': 15, 'away_points': 9, 'winner_side': 'home'},
                   {'set_no': 2, 'home_points': 15, 'away_points': 8, 'winner_side': 'home'}]
        self.assertTrue(validation.validate_team_package(sets=fifteen, events=[], result_status='normal',
                                                         require_events=False, rules=RULES_11))

    def test_submit_hash_conflict_between_rules(self):
        info = resolve(self.conn, self.ids['finals_1'])
        save(self.conn, self.stages['finals'], override=RULES_11)
        new_info = resolve(self.conn, self.ids['finals_1'])
        with self.assertRaises(ApiError) as ctx:
            store.check_payload({'rules_hash': info['rules_hash']}, new_info)
        self.assertEqual(ctx.exception.code, 'rule_conflict')
        store.check_payload({'rules_hash': new_info['rules_hash']}, new_info)


if __name__ == '__main__':
    unittest.main(verbosity=2)