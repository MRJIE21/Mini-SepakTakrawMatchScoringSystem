# -*- coding: utf-8 -*-
"""淘汰赛全名次（1—8 名）签表编译测试。

运行：python tests/schedule_full_bracket.test.py
覆盖：交叉首轮 + 胜者组争 1—4 + 负者组争 5—8（12 场）、同名次相邻下的 12 场、
      默认 top4 与今天的输出逐字段相同、非法 classification / pairing、
      full 与参赛规模不符时报错、2 个小组不产生 5—8 名决赛。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.domain.schedule_stages import compile_stage, group_entries   # noqa: E402


def pools(count):
    """A/B/C/D… 小组，每组两名晋级队；小组 id 从 1 开始。"""
    return [{'id': index + 1, 'name': chr(65 + index),
             'members': [index * 2 + 1, index * 2 + 2]} for index in range(count)]


def build(pool_count=4, pairing='same_rank', classification=None, name='淘汰赛'):
    entries, slots, required = group_entries(pools(pool_count), [1, 2], pairing=pairing)
    definition = {'purpose': 'knockout', 'name': name, 'entries': entries,
                  'bracket_slots': slots, 'required_pairs': required, 'pairing': pairing}
    if classification is not None:
        definition['classification'] = classification
    return compile_stage(definition)


def describe(node, pool_names):
    """把来源节点压成可读文本：A1 / n1胜 / n1负，便于与附录 A 对照。"""
    if node['type'] == 'pool_rank':
        return f"{pool_names[node['pool_id'] - 1]}{node['rank']}"
    suffix = '胜' if node['type'] == 'match_winner' else '负'
    return f"{node['key']}{suffix}"


def rounds(graph):
    """按轮次分组，返回 [(round_no, [(label, role, home, away, winner, loser), ...]), ...]。"""
    names = 'ABCDEFGH'
    grouped = {}
    for match in graph['matches']:
        grouped.setdefault(match['round_no'], []).append(
            (match['round_label'], match['role'],
             describe(match['home'], names), describe(match['away'], names),
             match['winner_rank'], match['loser_rank']))
    return [(round_no, grouped[round_no]) for round_no in sorted(grouped)]


class FullBracketTests(unittest.TestCase):
    def test_cross_full_has_twelve_matches_in_three_rounds(self):
        graph = build(classification='full', pairing='cross')
        self.assertEqual(12, len(graph['matches']))
        self.assertEqual([4, 4, 4], [len(rows) for _, rows in rounds(graph)])
        self.assertEqual((1, 8), (graph['rank_from'], graph['rank_to']))
        self.assertEqual([], graph['byes'])
        self.assertEqual([], graph['awards'])

    def test_cross_full_matches_appendix_a(self):
        graph = build(classification='full', pairing='cross')
        self.assertEqual([
            (1, [('淘汰赛第1轮', 'round', 'A1', 'B2', None, None),
                 ('淘汰赛第1轮', 'round', 'B1', 'A2', None, None),
                 ('淘汰赛第1轮', 'round', 'C1', 'D2', None, None),
                 ('淘汰赛第1轮', 'round', 'D1', 'C2', None, None)]),
            (2, [('半决赛', 'round', 'n1胜', 'n2胜', None, None),
                 ('半决赛', 'round', 'n3胜', 'n4胜', None, None),
                 ('第5—8名首轮', 'round', 'n1负', 'n2负', None, None),
                 ('第5—8名首轮', 'round', 'n3负', 'n4负', None, None)]),
            (3, [('冠亚军赛', 'final', 'n5胜', 'n6胜', 1, 2),
                 ('三四名决赛', 'bronze', 'n5负', 'n6负', 3, 4),
                 ('第5—6名', 'placement', 'n9胜', 'n10胜', 5, 6),
                 ('第7—8名', 'placement', 'n9负', 'n10负', 7, 8)]),
        ], rounds(graph))

    def test_cross_first_round_entries_are_pool_rank(self):
        graph = build(classification='full', pairing='cross')
        first = [match for match in graph['matches'] if match['round_no'] == 1]
        self.assertEqual(4, len(first))
        for match in first:
            self.assertEqual('pool_rank', match['home']['type'])
            self.assertEqual('pool_rank', match['away']['type'])
        others = [match for match in graph['matches'] if match['round_no'] != 1]
        self.assertEqual({'match_winner', 'match_loser'},
                         {node['type'] for match in others for node in (match['home'], match['away'])})

    def test_cross_full_assigns_each_rank_once(self):
        graph = build(classification='full', pairing='cross')
        ranks = [rank for match in graph['matches']
                 for rank in (match['winner_rank'], match['loser_rank']) if rank is not None]
        self.assertEqual(list(range(1, 9)), sorted(ranks))
        placement = {match['round_label']: (match['winner_rank'], match['loser_rank'])
                     for match in graph['matches'] if match['role'] == 'placement'}
        self.assertEqual({'第5—6名': (5, 6), '第7—8名': (7, 8)}, placement)

    def test_match_keys_are_sequential_and_references_resolve(self):
        graph = build(classification='full', pairing='cross')
        self.assertEqual([f'n{index}' for index in range(1, 13)],
                         [match['key'] for match in graph['matches']])
        keys = {match['key'] for match in graph['matches']}
        for match in graph['matches']:
            for node in (match['home'], match['away']):
                if node['type'] in ('match_winner', 'match_loser'):
                    self.assertIn(node['key'], keys)

    def test_cross_keeps_entries_order(self):
        same = group_entries(pools(4), [1, 2])
        cross = group_entries(pools(4), [1, 2], pairing='cross')
        self.assertEqual(same[0], cross[0])
        self.assertEqual([0, 5, 1, 4, 2, 7, 3, 6], cross[1])
        self.assertEqual([[0, 5], [1, 4], [2, 7], [3, 6]], cross[2])

    def test_same_rank_full_also_reaches_eight_ranks(self):
        graph = build(classification='full', pairing='same_rank')
        self.assertEqual(12, len(graph['matches']))
        self.assertEqual((1, 8), (graph['rank_from'], graph['rank_to']))
        self.assertEqual([('淘汰赛第1轮', 'round', 'A1', 'B1', None, None),
                          ('淘汰赛第1轮', 'round', 'C1', 'D1', None, None),
                          ('淘汰赛第1轮', 'round', 'A2', 'B2', None, None),
                          ('淘汰赛第1轮', 'round', 'C2', 'D2', None, None)],
                         rounds(graph)[0][1])

    def test_default_top4_is_unchanged(self):
        graph = build()
        self.assertEqual((1, 4), (graph['rank_from'], graph['rank_to']))
        self.assertEqual([
            (1, [('淘汰赛第1轮', 'round', 'A1', 'B1', None, None),
                 ('淘汰赛第1轮', 'round', 'C1', 'D1', None, None),
                 ('淘汰赛第1轮', 'round', 'A2', 'B2', None, None),
                 ('淘汰赛第1轮', 'round', 'C2', 'D2', None, None)]),
            (2, [('半决赛', 'round', 'n1胜', 'n2胜', None, None),
                 ('半决赛', 'round', 'n3胜', 'n4胜', None, None)]),
            (3, [('冠亚军赛', 'final', 'n5胜', 'n6胜', 1, 2),
                 ('三四名决赛', 'bronze', 'n5负', 'n6负', 3, 4)]),
        ], rounds(graph))
        self.assertEqual([], graph['byes'])
        self.assertEqual([], graph['awards'])

    def test_cross_top4_stays_at_four_ranks(self):
        graph = build(pairing='cross')
        self.assertEqual(8, len(graph['matches']))
        self.assertEqual((1, 4), (graph['rank_from'], graph['rank_to']))
        self.assertEqual([('淘汰赛第1轮', 'round', 'A1', 'B2', None, None),
                          ('淘汰赛第1轮', 'round', 'B1', 'A2', None, None),
                          ('淘汰赛第1轮', 'round', 'C1', 'D2', None, None),
                          ('淘汰赛第1轮', 'round', 'D1', 'C2', None, None)],
                         rounds(graph)[0][1])
        self.assertNotIn('第5—6名', {match['round_label'] for match in graph['matches']})

    def test_two_groups_never_reach_five_to_eight(self):
        graph = build(pool_count=2)
        self.assertEqual(4, len(graph['matches']))
        self.assertEqual((1, 4), (graph['rank_from'], graph['rank_to']))
        labels = {match['round_label'] for match in graph['matches']}
        self.assertEqual({'半决赛', '冠亚军赛', '三四名决赛'}, labels)

    def test_full_with_six_teams_rejected(self):
        with self.assertRaises(ValueError) as caught:
            build(pool_count=3, classification='full')
        self.assertEqual('决出 1—8 名需要 4 个小组、每组 2 支晋级队', str(caught.exception))

    def test_full_with_two_groups_rejected(self):
        with self.assertRaises(ValueError) as caught:
            build(pool_count=2, classification='full')
        self.assertEqual('决出 1—8 名需要 4 个小组、每组 2 支晋级队', str(caught.exception))

    def test_invalid_classification_rejected(self):
        with self.assertRaises(ValueError) as caught:
            build(classification='top8')
        self.assertEqual('淘汰赛名次范围须为1—4名或1—8名', str(caught.exception))

    def test_invalid_pairing_rejected(self):
        with self.assertRaises(ValueError) as caught:
            group_entries(pools(4), [1, 2], pairing='seeded')
        self.assertEqual('首轮配对方式须为同名次相邻或交叉', str(caught.exception))


if __name__ == '__main__':
    unittest.main(verbosity=2)
