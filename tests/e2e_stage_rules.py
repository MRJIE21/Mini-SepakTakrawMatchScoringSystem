# -*- coding: utf-8 -*-
"""端到端验证：阶段规则 HTTP 全流程（需先启动隔离实例）。

启动：STSS_DATA_DIR=<scratch> STSS_PORT=8011 STSS_HOST=127.0.0.1 python run.py
运行：python tests/e2e_stage_rules.py [--base http://127.0.0.1:8011]
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.security import ADMIN_INITIAL_PASSWORD  # noqa: E402

BASE = 'http://127.0.0.1:8011'
TOKEN = None
EVENT = None
DEPLOYMENT = None
CHECKS = 0


def call(method, path, body=None, expect=None, event=True):
    global CHECKS
    headers = {'Content-Type': 'application/json', 'X-Client-Protocol': '2'}
    if TOKEN:
        headers['Authorization'] = f'Bearer {TOKEN}'
    if event and EVENT:
        headers['X-Event-ID'] = str(EVENT['event_id'])
        headers['X-Event-UUID'] = EVENT['event_uuid']
        if DEPLOYMENT:
            headers['X-Deployment-ID'] = DEPLOYMENT
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode('utf-8'))
            status = resp.status
    except urllib.error.HTTPError as exc:
        result = json.loads(exc.read().decode('utf-8') or '{}')
        status = exc.code
    if expect is not None and status != expect:
        raise AssertionError(f'{method} {path} 期望 {expect}，实际 {status}: {result}')
    CHECKS += 1
    return status, result


def identity():
    return {'event_id': EVENT['event_id'], 'event_uuid': EVENT['event_uuid'], 'deployment_id': DEPLOYMENT}


def uid(prefix):
    return f'{prefix}-{uuid.uuid4().hex[:16]}'


def rules(points, win_by=1, cap=None):
    return {'schema_version': 1, 'max_sets': 3,
            'regular': {'mode': 'target', 'target_points': points, 'win_by': win_by,
                        'point_cap': cap if cap is not None else points},
            'deciding': None}


def build_events(scores):
    events, seq = [], 0
    for set_no, (hp, ap) in enumerate(scores, 1):
        h = a = 0
        while h < hp or a < ap:
            side = 'away' if (a < ap and (a < h or h >= hp)) else 'home'
            if side == 'home':
                h += 1
            else:
                a += 1
            seq += 1
            events.append({'seq': seq, 'kind': 'score', 'set_no': set_no, 'side': side,
                           'home_after': h, 'away_after': a})
        assert (h, a) == (hp, ap)
    return events


def main():
    global TOKEN, EVENT, DEPLOYMENT, BASE
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default=BASE)
    args = parser.parse_args()
    BASE = args.base.rstrip('/')

    # 1. 登录与赛事创建
    _, login = call('POST', '/api/login', {'username': 'admin', 'password': ADMIN_INITIAL_PASSWORD},
                    expect=200, event=False)
    TOKEN = login['token']
    _, listing = call('GET', '/api/events', event=False)
    DEPLOYMENT = listing.get('deployment_id')
    assert DEPLOYMENT, '缺少 deployment_id'
    _, created = call('POST', '/api/events', {'name': f'毽球适配验证赛-{uuid.uuid4().hex[:6]}'}, expect=200, event=False)
    EVENT = created
    call('POST', f"/api/events/{EVENT['event_id']}/bootstrap", {}, expect=200)
    _, structure = call('GET', f"/api/events/{EVENT['event_id']}/structure")
    cat = next(c for g in structure['groups'] for c in g['categories']
               if c['kind'] == 'team' and c['gender'] == 'male' and g['code'] == '甲')
    cid = cat['id']

    # 2. 报名两所学校
    pids = []
    for school in ('验证大学一队', '验证大学二队'):
        _, enrolled = call('POST', f'/api/categories/{cid}/enrollments',
                           {'school': {'name': school},
                            'members': [{'name': f'{school}队员{i}', 'gender': 'male'} for i in range(1, 4)],
                            'request_uid': uid('enroll')}, expect=200)
        pids.append(enrolled['participation_id'])

    # 3. 手工建立“决赛阶段”比赛（自定义阶段）
    _, match = call('POST', '/api/matches',
                    {'category_id': cid, 'home_participation': pids[0], 'away_participation': pids[1],
                     'round_label': '决赛阶段第1场', 'request_uid': uid('match'),
                     'event_identity': identity()}, expect=200)
    mid, sid = match['match_id'], match['stage_id']
    _, info = call('GET', f'/api/matches/{mid}')
    m = info['match']
    assert m['status'] == 'ready', m['status']
    assert m['rules']['regular']['target_points'] == 15 and m['rules_scope'] == 'event'
    assert m['rules_state'] == 'inherited'

    # 4. 阶段规则读取与保存（11 分）
    _, before = call('GET', f'/api/schedule-stages/{sid}/team-rules')
    assert before['revision'] == 1 and before['override'] is None and before['future_matches'] == 1
    _, list_before = call('GET', f'/api/matches?category_id={cid}&with_sets=1')
    _, saved = call('PUT', f'/api/schedule-stages/{sid}/team-rules',
                    {'base_revision': 1, 'override': rules(11), 'finals': None,
                     'request_uid': uid('stage-rules'), 'event_identity': identity()}, expect=200)
    assert saved['override']['regular']['target_points'] == 11
    assert '11分' in saved['override_summary']
    _, info = call('GET', f'/api/matches/{mid}')
    m = info['match']
    assert m['rules']['regular']['target_points'] == 11 and m['rules_scope'] == 'stage', m['rules']
    _, list_after = call('GET', f'/api/matches?category_id={cid}&with_sets=1')
    assert list_after['list_revision'] != list_before['list_revision'], '阶段规则保存应提升列表版本'
    assert list_after['matches'][0]['rules_scope'] == 'stage'

    # 5. 领取冻结后修改阶段规则，不影响已领取场次
    _, claimed = call('POST', f'/api/recording/match/{mid}/claim', {}, expect=200)
    assert claimed['rules_state'] == 'frozen' and claimed['rules']['regular']['target_points'] == 11
    call('PUT', f'/api/schedule-stages/{sid}/team-rules',
         {'base_revision': 2, 'override': rules(21, win_by=2, cap=25), 'finals': None,
          'request_uid': uid('stage-rules'), 'event_identity': identity()}, expect=200)
    _, info = call('GET', f'/api/matches/{mid}')
    m = info['match']
    assert m['rules_state'] == 'frozen' and m['rules']['regular']['target_points'] == 11

    # 6. revision 冲突保护
    status, conflict = call('PUT', f'/api/schedule-stages/{sid}/team-rules',
                            {'base_revision': 1, 'override': rules(15), 'finals': None,
                             'request_uid': uid('stage-rules'), 'event_identity': identity()})
    assert status == 409 and conflict.get('code') == 'stale_revision', conflict

    # 7. 按 11 分制提交完整成绩包（11:9、11:8）
    scores = [(11, 9), (11, 8)]
    payload = {'submission_uid': uid('submit'), 'match_id': mid, 'base_version': m['result_version'],
               'plan_version': m['plan_version'], 'home_participation': pids[0], 'away_participation': pids[1],
               'result_status': 'normal', 'rules_hash': m['rules_hash'], 'device': 'e2e',
               'event_identity': identity(),
               'sets': [{'set_no': i, 'home_points': hp, 'away_points': ap, 'winner_side': 'home'}
                        for i, (hp, ap) in enumerate(scores, 1)],
               'events': build_events(scores)}
    _, submitted = call('POST', '/api/scoring/submit', payload, expect=200)
    assert submitted['duplicate'] is False
    _, info = call('GET', f'/api/matches/{mid}')
    m = info['match']
    assert m['status'] == 'finished' and m['winner_side'] == 'home'
    assert [(s['home_points'], s['away_points']) for s in m['sets']] == scores
    assert m['rules']['regular']['target_points'] == 11

    # 8. 用 15 分比分提交 11 分制场次必须被拒绝（另建一场）
    _, match2 = call('POST', '/api/matches',
                     {'category_id': cid, 'home_participation': pids[0], 'away_participation': pids[1],
                      'round_label': '决赛阶段第2场', 'request_uid': uid('match'),
                      'event_identity': identity()}, expect=200)
    mid2 = match2['match_id']
    _, info2 = call('GET', f'/api/matches/{mid2}')
    m2 = info2['match']
    assert m2['rules']['regular']['target_points'] == 21  # 继承当前阶段规则
    call('POST', f'/api/recording/match/{mid2}/claim', {}, expect=200)
    bad_scores = [(15, 9), (15, 8)]
    bad_payload = {'submission_uid': uid('submit'), 'match_id': mid2, 'base_version': 0,
                   'plan_version': m2['plan_version'], 'home_participation': pids[0],
                   'away_participation': pids[1], 'result_status': 'normal',
                   'rules_hash': m2['rules_hash'], 'device': 'e2e', 'event_identity': identity(),
                   'sets': [{'set_no': i, 'home_points': hp, 'away_points': ap, 'winner_side': 'home'}
                            for i, (hp, ap) in enumerate(bad_scores, 1)],
                   'events': build_events(bad_scores)}
    status, rejected = call('POST', '/api/scoring/submit', bad_payload)
    assert status == 422 and rejected.get('code') == 'invalid_package', rejected

    # 9. 赛程读取携带阶段规则配置；影响面统计正确
    _, schedule = call('GET', f'/api/categories/{cid}/schedule')
    stage = next(s for s in schedule['plan']['stages'] if s['id'] == sid)
    assert stage['params']['team_rules']['override']['regular']['target_points'] == 21
    _, impact = call('GET', f'/api/schedule-stages/{sid}/team-rules')
    assert impact['frozen_matches'] == 2 and impact['future_matches'] == 0, impact

    print(f'E2E 通过：{CHECKS} 次请求校验全部符合预期（赛事 {EVENT["event_id"]}，场次 {mid}/{mid2}）')


if __name__ == '__main__':
    main()