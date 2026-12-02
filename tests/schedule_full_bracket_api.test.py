# -*- coding: utf-8 -*-
"""接口层：淘汰赛 pairing / classification 与名次范围校验（内存库，不走 HTTP）。

运行：python tests/schedule_full_bracket_api.test.py
覆盖：交叉 + 决出 1—8 名落库字段与 12 场来源类型、缺省参数仍为 1—4 名 8 场、
      名次赛忽略 pairing、full 与小组数不符返回 400、非法参数返回 400、
      跨阶段名次重叠按 definition 的真实范围判断（旧阶段回退 1—4）。
"""
import json
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db                       # noqa: E402
from app.api import schedule             # noqa: E402
from app.errors import ApiError          # noqa: E402

SCHEMA = (ROOT / 'app' / 'schema.sql').read_text(encoding='utf-8')


def fresh_conn(pool_count=4, pool_size=3):
    """一个已确认小组赛阶段 + 若干小组（每组 3 支参赛队），供淘汰赛取前两名。"""
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    eid = db.insert(conn, 'events', {'name': '接口层测试赛'})
    gid = db.insert(conn, 'groups', {'event_id': eid, 'code': '甲', 'name': '甲组'})
    cid = db.insert(conn, 'categories', {'group_id': gid, 'gender': 'male', 'kind': 'team',
                                         'name': '男子三人赛'})
    plan_id = db.insert(conn, 'plans', {'category_id': cid, 'status': 'draft'})
    stage_id = db.insert(conn, 'stages', {'plan_id': plan_id, 'seq': 1, 'kind': 'round_robin',
                                          'name': '小组赛', 'params_json': '{}'})
    pools = []
    for index in range(pool_count):
        pool_id = db.insert(conn, 'pools', {'stage_id': stage_id, 'name': f'{chr(65 + index)}组',
                                            'seq': index + 1, 'kind': 'group'})
        for member in range(pool_size):
            school = db.insert(conn, 'schools', {'event_id': eid,
                                                 'name': f'{chr(65 + index)}队{member + 1}'})
            team = db.insert(conn, 'teams', {'category_id': cid, 'school_id': school,
                                             'name': f'{chr(65 + index)}队{member + 1}'})
            part = db.insert(conn, 'participations', {'category_id': cid, 'team_id': team,
                                                      'status': 'active'})
            db.insert(conn, 'pool_members', {'pool_id': pool_id, 'participation_id': part,
                                             'seed_no': member + 1})
        pools.append(pool_id)
    return conn, cid, plan_id, pools


def add_legacy_knockout(conn, plan_id, name='旧淘汰赛'):
    """改造前落库的淘汰赛阶段：definition 里没有 rank_from / rank_to。"""
    stage_id = db.insert(conn, 'stages', {'plan_id': plan_id, 'seq': 9, 'kind': 'single_elim', 'name': name})
    db.update(conn, 'stages', stage_id, {'params_json': json.dumps({
        'schedule_meta': {'version': 1, 'revision': 1, 'state': 'confirmed',
                          'definition': {'purpose': 'knockout', 'name': name,
                                         'entries': [], 'pool_ids': []}}}, ensure_ascii=False)})


def knockout(pools, **extra):
    return {'purpose': 'knockout', 'name': '淘汰赛', 'pool_ids': pools} | extra


def placement(pools, rank_from, rank_to):
    return {'purpose': 'placement', 'name': '名次赛', 'pool_ids': pools, 'source_rank': 1,
            'rank_from': rank_from, 'rank_to': rank_to}


class FullBracketApiTests(unittest.TestCase):
    def test_full_cross_definition_and_sources(self):
        conn, cid, _, pools = fresh_conn()
        definition, graph = schedule._definition(
            conn, cid, knockout(pools, pairing='cross', classification='full'))
        self.assertEqual(12, len(graph['matches']))
        self.assertEqual('cross', definition['pairing'])
        self.assertEqual('full', definition['classification'])
        self.assertEqual((1, 8), (definition['rank_from'], definition['rank_to']))
        first = [match for match in graph['matches'] if match['round_no'] == 1]
        self.assertEqual(4, len(first))
        for match in first:
            self.assertEqual('pool_rank', match['home']['type'])
            self.assertEqual('pool_rank', match['away']['type'])
        later = [match for match in graph['matches'] if match['round_no'] != 1]
        self.assertEqual(8, len(later))
        self.assertEqual({'match_winner', 'match_loser'},
                         {node['type'] for match in later for node in (match['home'], match['away'])})
        self.assertEqual(['第5—6名', '第7—8名'],
                         [match['round_label'] for match in graph['matches']
                          if match['role'] == 'placement'])

    def test_default_knockout_stays_top4(self):
        conn, cid, _, pools = fresh_conn()
        definition, graph = schedule._definition(conn, cid, knockout(pools))
        self.assertEqual(8, len(graph['matches']))
        self.assertEqual('same_rank', definition['pairing'])
        self.assertEqual('top4', definition['classification'])
        self.assertEqual((1, 4), (definition['rank_from'], definition['rank_to']))
        self.assertNotIn('第5—6名', {match['round_label'] for match in graph['matches']})

    def test_cross_top4_is_eight_matches(self):
        conn, cid, _, pools = fresh_conn()
        definition, graph = schedule._definition(conn, cid, knockout(pools, pairing='cross'))
        self.assertEqual(8, len(graph['matches']))
        self.assertEqual((1, 4), (definition['rank_from'], definition['rank_to']))
        first = [match for match in graph['matches'] if match['round_no'] == 1]
        self.assertEqual([(pools[0], 1, pools[1], 2), (pools[1], 1, pools[0], 2),
                          (pools[2], 1, pools[3], 2), (pools[3], 1, pools[2], 2)],
                         [(match['home']['pool_id'], match['home']['rank'],
                           match['away']['pool_id'], match['away']['rank']) for match in first])

    def test_placement_ignores_pairing_and_keeps_rank_range(self):
        conn, cid, _, pools = fresh_conn()
        definition, graph = schedule._definition(
            conn, cid, placement(pools[:2], 1, 2) | {'pairing': 'cross'})
        self.assertEqual('placement', definition['purpose'])
        self.assertNotIn('pairing', definition)
        self.assertNotIn('classification', definition)
        self.assertEqual((1, 2), (definition['rank_from'], definition['rank_to']))
        self.assertEqual(1, len(graph['matches']))

    def test_full_with_three_pools_rejected(self):
        conn, cid, _, pools = fresh_conn(pool_count=3)
        with self.assertRaises(ApiError) as caught:
            schedule._definition(conn, cid, knockout(pools, classification='full'))
        self.assertEqual(400, caught.exception.status)
        self.assertEqual('决出 1—8 名需要 4 个小组、每组 2 支晋级队', caught.exception.message)

    def test_invalid_pairing_rejected(self):
        conn, cid, _, pools = fresh_conn()
        with self.assertRaises(ApiError) as caught:
            schedule._definition(conn, cid, knockout(pools, pairing='seeded'))
        self.assertEqual(400, caught.exception.status)
        self.assertEqual('首轮配对方式须为同名次相邻或交叉', caught.exception.message)

    def test_invalid_classification_rejected(self):
        conn, cid, _, pools = fresh_conn()
        with self.assertRaises(ApiError) as caught:
            schedule._definition(conn, cid, knockout(pools, classification='top8'))
        self.assertEqual(400, caught.exception.status)
        self.assertEqual('淘汰赛名次范围须为1—4名或1—8名', caught.exception.message)

    def test_legacy_knockout_still_reserves_one_to_four(self):
        conn, cid, plan_id, pools = fresh_conn()
        add_legacy_knockout(conn, plan_id)
        with self.assertRaises(ApiError) as caught:
            schedule._definition(conn, cid, placement(pools[:2], 3, 4))
        self.assertEqual('rank_overlap', caught.exception.code)
        _, graph = schedule._definition(conn, cid, placement(pools[:2], 7, 8))
        self.assertEqual(1, len(graph['matches']))

    def test_stored_rank_range_is_read_from_definition(self):
        """重叠校验读落库的 rank_from / rank_to，而不是仍写死 1—4。"""
        conn, cid, plan_id, pools = fresh_conn()
        definition, _ = schedule._definition(conn, cid, knockout(pools, classification='full'))
        stage_id = db.insert(conn, 'stages', {'plan_id': plan_id, 'seq': 9,
                                              'kind': 'single_elim', 'name': '淘汰赛'})
        db.update(conn, 'stages', stage_id, {'params_json': json.dumps({
            'schedule_meta': {'version': 1, 'revision': 1, 'state': 'confirmed',
                              'definition': definition}}, ensure_ascii=False)})
        with self.assertRaises(ApiError) as caught:
            schedule._definition(conn, cid, placement(pools[:2], 7, 8))
        self.assertEqual('rank_overlap', caught.exception.code)


if __name__ == '__main__':
    unittest.main(verbosity=2)
