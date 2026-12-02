# -*- coding: utf-8 -*-
"""端到端验证：团体总分倍率 HTTP 全流程（需先启动隔离实例）。

启动：STSS_DATA_DIR=<scratch> STSS_PORT=8013 STSS_HOST=127.0.0.1 python run.py
运行：python tests/e2e_multiplier.py [--base http://127.0.0.1:8013]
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

BASE = 'http://127.0.0.1:8013'
TOKEN = None
EVENT = None
DEPLOYMENT = None
CHECKS = 0


def call(method, path, body=None, expect=None, event=True, raw=False):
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
            payload = resp.read().decode('utf-8')
            status = resp.status
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode('utf-8') or '{}'
        status = exc.code
    if expect is not None and status != expect:
        raise AssertionError(f'{method} {path} 期望 {expect}，实际 {status}: {payload[:400]}')
    CHECKS += 1
    return status, (payload if raw else json.loads(payload))


def uid(prefix):
    return f'{prefix}-{uuid.uuid4().hex[:16]}'


def totals_by_school():
    _, data = call('GET', f"/api/groups/1/school-totals")
    return {r['school_id']: r['total'] for r in data['rows']}, data


def main():
    global TOKEN, EVENT, DEPLOYMENT, BASE
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default=BASE)
    args = parser.parse_args()
    BASE = args.base.rstrip('/')

    _, login = call('POST', '/api/login', {'username': 'admin', 'password': ADMIN_INITIAL_PASSWORD},
                    expect=200, event=False)
    TOKEN = login['token']
    _, listing = call('GET', '/api/events', event=False)
    DEPLOYMENT = listing.get('deployment_id')
    _, created = call('POST', '/api/events', {'name': f'倍率验证赛-{uuid.uuid4().hex[:6]}'}, expect=200, event=False)
    EVENT = created
    call('POST', f"/api/events/{EVENT['event_id']}/bootstrap", {}, expect=200)

    # 报名两所学校并手工确认三人赛名次（第1、2名）
    pids, school_ids = [], []
    for school in ('验证一中', '验证二中'):
        _, enrolled = call('POST', '/api/categories/1/enrollments',
                           {'school': {'name': school},
                            'members': [{'name': f'{school}队员{i}', 'gender': 'male'} for i in range(1, 4)],
                            'request_uid': uid('enroll')}, expect=200)
        pids.append(enrolled['participation_id'])
    _, parts = call('GET', '/api/categories/1/participations')
    school_of = {p['id']: p.get('school_id') for p in parts['participations']}
    for rank, pid in enumerate(pids, 1):
        call('POST', '/api/categories/1/placements',
             {'participation_id': pid, 'rank_no': rank, 'confirm': True}, expect=200)

    # 默认倍率 2：9×2=18、7×2=14
    totals, _ = totals_by_school()
    assert totals[school_of[pids[0]]] == 18 and totals[school_of[pids[1]]] == 14, totals
    _, placements = call('GET', '/api/categories/1/placements')
    assert all(p['multiplier'] == 2 for p in placements['placements'] if p['rank_no'])

    # 修改倍率为 3：立即重算 27、21
    _, saved = call('PUT', f"/api/events/{EVENT['event_id']}/team-points-multiplier",
                    {'multiplier': 3, 'expected_multiplier': 2}, expect=200)
    assert saved['changed'] is True and saved['recomputed_rows'] == 2, saved
    totals, _ = totals_by_school()
    assert totals[school_of[pids[0]]] == 27 and totals[school_of[pids[1]]] == 21, totals
    _, placements = call('GET', '/api/categories/1/placements')
    pts = {p['rank_no']: (p['multiplier'], p['points']) for p in placements['placements'] if p['rank_no']}
    assert pts == {1: (3, 27), 2: (3, 21)}, pts

    # 冲突与非法值保护
    status, conflict = call('PUT', f"/api/events/{EVENT['event_id']}/team-points-multiplier",
                            {'multiplier': 5, 'expected_multiplier': 2})
    assert status == 409 and conflict.get('code') == 'multiplier_conflict', conflict
    status, bad = call('PUT', f"/api/events/{EVENT['event_id']}/team-points-multiplier",
                       {'multiplier': 0, 'expected_multiplier': 3})
    assert status == 400 and bad.get('code') == 'invalid_multiplier', bad

    # 设置锁定后禁止修改
    _, structure = call('GET', f"/api/events/{EVENT['event_id']}/structure")
    call('PUT', f"/api/events/{EVENT['event_id']}/settings-lock",
         {'locked': True, 'base_version': structure['settings_lock']['version']}, expect=200)
    status, locked = call('PUT', f"/api/events/{EVENT['event_id']}/team-points-multiplier",
                          {'multiplier': 1, 'expected_multiplier': 3})
    assert status == 409 and locked.get('code') == 'event_settings_locked', locked
    _, structure = call('GET', f"/api/events/{EVENT['event_id']}/structure")
    call('PUT', f"/api/events/{EVENT['event_id']}/settings-lock",
         {'locked': False, 'base_version': structure['settings_lock']['version']}, expect=200)

    # 倍率 1：与个人赛同分
    call('PUT', f"/api/events/{EVENT['event_id']}/team-points-multiplier",
         {'multiplier': 1, 'expected_multiplier': 3}, expect=200)
    totals, _ = totals_by_school()
    assert totals[school_of[pids[0]]] == 9 and totals[school_of[pids[1]]] == 7, totals

    # 打印文案随倍率变化
    _, notice = call('GET', '/api/exports/school-notice.html?group_id=1', raw=True)
    assert '三人赛按1 倍计入' in notice, notice[-400:]
    _, cat_notice = call('GET', '/api/exports/category-notice.html?category_id=1', raw=True)
    assert '集体项目积分按1 倍计入' in cat_notice, cat_notice[-400:]

    # 结构接口携带倍率，供设置页读取
    _, structure = call('GET', f"/api/events/{EVENT['event_id']}/structure")
    assert structure['event']['team_points_multiplier'] == 1

    print(f'E2E 通过：{CHECKS} 次请求校验全部符合预期（赛事 {EVENT["event_id"]}）')


if __name__ == '__main__':
    main()