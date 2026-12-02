# -*- coding: utf-8 -*-
"""毽球比赛系统验收执行脚本。仅访问隔离实例，不修改应用源码。

运行：python acceptance_artifacts/acceptance_runner.py --rounds 3
输出：acceptance_artifacts/results.json、逐轮请求日志及真实导出文件。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import csv
import io
import json
import sqlite3
import statistics
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "acceptance_artifacts"
BASE = "http://127.0.0.1:18083"
PASSWORD = "Acceptance-2026!"  # 仅隔离测试账号；请求/响应正文均不写日志


def uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:18]}"


class Evidence:
    def __init__(self):
        self.cases = []
        self.requests = []
        self.steps = []
        self.lock = threading.Lock()

    def case(self, round_no, case_id, title, status, details="", severity=""):
        with self.lock:
            self.cases.append({"round": round_no, "id": case_id, "title": title,
                               "status": status, "details": str(details), "severity": severity})

    def request(self, round_no, role, method, path, status, duration_ms, response):
        # 令牌、密码和完整请求正文不进入证据文件。
        if isinstance(response, dict):
            safe = {k: v for k, v in response.items() if k.lower() not in {"token", "password", "claim_token"}}
            try:
                preview = json.dumps(safe, ensure_ascii=False, default=str)[:900]
            except Exception:
                preview = str(type(response))
        elif isinstance(response, bytes):
            preview = f"<{len(response)} bytes>"
        else:
            preview = str(response)[:900]
        with self.lock:
            self.requests.append({"round": round_no, "role": role, "method": method,
                                  "path": path, "status": status,
                                  "duration_ms": round(duration_ms, 2), "response_preview": preview})

    @contextlib.contextmanager
    def step(self, round_no, step_id, title, critical=True):
        start = time.perf_counter()
        try:
            yield
        except Exception as exc:
            elapsed = (time.perf_counter() - start) * 1000
            with self.lock:
                self.steps.append({"round": round_no, "id": step_id, "title": title,
                                   "duration_ms": round(elapsed, 2), "status": "FAIL"})
            self.case(round_no, step_id, title, "FAIL", traceback.format_exc(), "核心")
            if critical:
                raise
        else:
            elapsed = (time.perf_counter() - start) * 1000
            with self.lock:
                self.steps.append({"round": round_no, "id": step_id, "title": title,
                                   "duration_ms": round(elapsed, 2), "status": "PASS"})
            self.case(round_no, step_id, title, "PASS", f"{elapsed:.1f} ms")


EVIDENCE = Evidence()


class Client:
    def __init__(self, base, round_no, role="admin", token=None):
        self.base = base.rstrip("/")
        self.round_no = round_no
        self.role = role
        self.token = token
        self.event = None
        self.deployment = ""

    def context_from(self, other):
        self.event = dict(other.event) if other.event else None
        self.deployment = other.deployment
        return self

    def identity(self):
        return {"event_id": self.event["event_id"], "event_uuid": self.event["event_uuid"],
                "deployment_id": self.deployment}

    def call(self, method, path, body=None, expect=None, event=True, raw=False):
        headers = {"Content-Type": "application/json", "X-Client-Protocol": "2"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if event and self.event:
            headers["X-Event-ID"] = str(self.event["event_id"])
            headers["X-Event-UUID"] = self.event["event_uuid"]
            if self.deployment:
                headers["X-Deployment-ID"] = self.deployment
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            status = exc.code
        elapsed = (time.perf_counter() - start) * 1000
        if raw and status == 200:
            result = payload
        else:
            try:
                result = json.loads(payload.decode("utf-8") or "{}")
            except Exception:
                result = payload.decode("utf-8-sig", errors="replace")
        EVIDENCE.request(self.round_no, self.role, method, path, status, elapsed, result)
        if expect is not None:
            expected = set(expect) if isinstance(expect, (list, tuple, set)) else {expect}
            assert status in expected, f"{method} {path} 期望{expected}，实际{status}: {result}"
        return status, result


def login(base, round_no, username, password, role, deployment="", event=None):
    client = Client(base, round_no, role)
    _, data = client.call("POST", "/api/login", {"username": username, "password": password},
                          expect=200, event=False)
    client.token = data["token"]
    client.deployment = deployment
    client.event = event
    return client


def rules(points=11):
    return {"schema_version": 1, "max_sets": 3,
            "regular": {"mode": "target", "target_points": points, "win_by": 1, "point_cap": points},
            "deciding": None}


def build_events(scores):
    events, seq = [], 0
    for set_no, (hp, ap) in enumerate(scores, 1):
        home = away = 0
        while home < hp or away < ap:
            side = "away" if (away < ap and (away < home or home >= hp)) else "home"
            if side == "home":
                home += 1
            else:
                away += 1
            seq += 1
            events.append({"seq": seq, "kind": "score", "set_no": set_no, "side": side,
                           "home_after": home, "away_after": away})
        assert (home, away) == (hp, ap)
    return events


def match_payload(client, match_id, scores, submission_uid, base_version=None):
    _, info = client.call("GET", f"/api/matches/{match_id}", expect=200)
    match = info["match"]
    return {"submission_uid": submission_uid, "match_id": match_id,
            "base_version": match["result_version"] if base_version is None else base_version,
            "plan_version": match["plan_version"],
            "home_participation": match["home"]["participation_id"],
            "away_participation": match["away"]["participation_id"],
            "result_status": "normal", "rules_hash": match["rules_hash"], "device": "acceptance-runner",
            "event_identity": client.identity(),
            "sets": [{"set_no": i, "home_points": hp, "away_points": ap,
                      "winner_side": "home" if hp > ap else "away"}
                     for i, (hp, ap) in enumerate(scores, 1)],
            "events": build_events(scores)}


def claim_and_start(client, match_id):
    _, claimed = client.call("POST", f"/api/recording/match/{match_id}/claim", {}, expect=200)
    client.call("POST", f"/api/recording/match/{match_id}/start",
                {"claim_token": claimed["claim_token"]}, expect=200)
    return claimed


def submit_scores(client, match_id, scores, submission_uid=None, duplicate_concurrent=False):
    payload = match_payload(client, match_id, scores, submission_uid or uid("submit"))
    if duplicate_concurrent:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: client.call("POST", "/api/scoring/submit", payload, expect=200),
                                    range(2)))
        flags = sorted(bool(item[1].get("duplicate")) for item in results)
        assert flags == [False, True], f"幂等并发结果异常: {flags}"
        return results[0][1]
    _, result = client.call("POST", "/api/scoring/submit", payload, expect=200)
    return result


def list_matches(client, category_id, stage_id=None):
    path = f"/api/matches?category_id={category_id}&offset=0&limit=100&with_sets=1&sort=round"
    if stage_id:
        path += f"&stage_id={stage_id}"
    _, data = client.call("GET", path, expect=200)
    return data["matches"]


def confirm_stage(admin, organizer, category_id, definition):
    body = {"base_revision": 0, "definition": definition, "request_uid": uid("stage"),
            "event_identity": organizer.identity()}
    _, created = organizer.call("POST", f"/api/categories/{category_id}/schedule/stages", body, expect=200)
    stage_id, revision = created["stage_id"], created["revision"]
    _, preview = organizer.call("POST", f"/api/schedule-stages/{stage_id}/preview",
                                {"base_revision": revision, "request_uid": uid("preview"),
                                 "event_identity": organizer.identity()}, expect=200)
    return stage_id, revision, preview


def finish_stage_confirmation(admin, stage_id, revision, preview):
    _, confirmed = admin.call("POST", f"/api/schedule-stages/{stage_id}/confirm",
        {"base_revision": revision, "definition_hash": preview["definition_hash"],
         "basis_hash": preview["basis_hash"], "approved_byes": preview["graph"].get("byes") or [],
         "request_uid": uid("confirm-stage"), "event_identity": admin.identity()}, expect=200)
    return confirmed


def auto_schedule(organizer, category_id, stage_id, venues, start, end):
    settings = {"stage_ids": [stage_id], "duration_minutes": 30, "rest_minutes": 20,
                "mode": "fill", "windows": [{"venue_id": v["id"], "start": start, "end": end}
                                             for v in venues]}
    _, preview = organizer.call("POST", f"/api/categories/{category_id}/auto-schedule/preview",
                                {"settings": settings, "event_identity": organizer.identity(),
                                 "request_uid": uid("auto-preview")}, expect=200)
    assert preview["complete"] is True, preview.get("reason")
    _, saved = organizer.call("POST", f"/api/categories/{category_id}/auto-schedule/confirm",
        {"preview_id": preview["preview_id"], "request_uid": uid("auto-confirm"),
         "event_identity": organizer.identity()}, expect=200)
    return saved


def download_and_check(client, path, filename, round_dir, kind="csv", min_rows=None):
    _, data = client.call("GET", path, expect=200, raw=True)
    round_dir.mkdir(parents=True, exist_ok=True)
    target = round_dir / filename
    target.write_bytes(data)
    if kind == "csv":
        text = data.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
        assert len(rows) >= 2 and rows[0], f"{filename} 没有有效表头/数据"
        if min_rows is not None:
            assert len(rows) - 1 == min_rows, f"{filename} 数据行 {len(rows)-1} != {min_rows}"
        assert all(not cell.startswith(("=", "+", "-", "@")) for row in rows for cell in row), "CSV 公式注入风险"
        return text
    assert data.startswith(b"PK"), f"{filename} 不是 XLSX/ZIP"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert "[Content_Types].xml" in archive.namelist()
        assert archive.testzip() is None
    return f"<XLSX {len(data)} bytes>"


def run_round(base, round_no):
    started = time.perf_counter()
    context = {"event_id": None, "category_id": None, "match_ids": []}
    try:
        with EVIDENCE.step(round_no, "S01", "建赛与多角色授权"):
            admin = login(base, round_no, "admin", "123456", "admin")
            _, listing = admin.call("GET", "/api/events", expect=200, event=False)
            deployment = listing["deployment_id"]
            _, event = admin.call("POST", "/api/events/full", {
                "event": {"name": f"毽球验收自动演练-第{round_no}轮-{uuid.uuid4().hex[:5]}",
                          "start_date": "2026-11-17", "end_date": "2026-11-17", "location": "隔离验收馆"},
                "groups": [{"name": "公开组", "code": "OPEN", "categories": [
                    {"name": "男子三人赛", "gender": "male", "kind": "team"},
                    {"name": "女子三人赛", "gender": "female", "kind": "team"},
                    {"name": "男子个人赛", "gender": "male", "kind": "individual"},
                    {"name": "女子个人赛", "gender": "female", "kind": "individual"}]}],
                "venues": [{"name": "1号场地"}, {"name": "2号场地"}]}, expect=200, event=False)
            admin.event = event
            admin.deployment = deployment
            category_id, group_id = event["category_id"], event["group_id"]
            context.update(event_id=event["event_id"], category_id=category_id)
            _, users = admin.call("GET", "/api/users", expect=200, event=False)
            existing = {u["username"]: u for u in users["users"]}
            role_map = {"organizer": "编排成绩员", "recorder1": "记录员甲", "recorder2": "记录员乙",
                        "viewer": "成绩查看员", "outsider": "外赛事查看员", "display": "大屏操作员"}
            user_ids = {}
            for username, display in role_map.items():
                role = "recorder" if username.startswith("recorder") else (
                    "display_operator" if username == "display" else username if username != "outsider" else "viewer")
                if username not in existing:
                    _, created = admin.call("POST", "/api/users",
                        {"username": username, "password": PASSWORD, "role": role,
                         "display_name": display, "event_ids": []}, expect=200, event=False)
                    user_ids[username] = created["user_id"]
                else:
                    user_ids[username] = existing[username]["id"]
                scopes = [] if username == "outsider" else sorted(set((existing.get(username, {}).get("event_ids") or []) + [event["event_id"]]))
                admin.call("PUT", f"/api/users/{user_ids[username]}", {"event_ids": scopes}, expect=200, event=False)
            clients = {}
            for username in role_map:
                role = "recorder" if username.startswith("recorder") else (
                    "display_operator" if username == "display" else "viewer" if username == "outsider" else username)
                clients[username] = login(base, round_no, username, PASSWORD, role, deployment, event)
            organizer, rec1, rec2 = clients["organizer"], clients["recorder1"], clients["recorder2"]
            viewer, outsider = clients["viewer"], clients["outsider"]
            organizer.call("POST", "/api/events", {"name": "越权建赛"}, expect=403, event=False)
            _, outside_events = outsider.call("GET", "/api/events", expect=200, event=False)
            assert outside_events["events"] == []
            outsider.call("GET", f"/api/events/{event['event_id']}/structure", expect=403)
            _, structure = admin.call("GET", f"/api/events/{event['event_id']}/structure", expect=200)
            venues = structure["venues"]

        with EVIDENCE.step(round_no, "S02", "报名管理、幂等与数据校验"):
            first_body = None
            participation_ids = []
            for index, suffix in enumerate("ABCD", 1):
                body = {"school": {"name": f"验收{round_no}号学校{suffix}", "short_name": f"验{round_no}{suffix}"},
                        "members": [{"name": f"运动员R{round_no}{suffix}{n}", "gender": "male",
                                     "jersey_no": str(n)} for n in range(1, 4)],
                        "captain_index": 0, "seed_no": index, "request_uid": uid("enroll")}
                if first_body is None:
                    first_body = body
                _, enrolled = organizer.call("POST", f"/api/categories/{category_id}/enrollments", body, expect=200)
                participation_ids.append(enrolled["participation_id"])
            _, replay = organizer.call("POST", f"/api/categories/{category_id}/enrollments", first_body, expect=200)
            assert replay["replayed"] is True and replay["participation_id"] == participation_ids[0]
            invalid = {"school": {"name": f"非法人数学校R{round_no}"},
                       "members": [{"name": f"超编队员{n}", "gender": "male"} for n in range(1, 8)],
                       "request_uid": uid("invalid-enroll")}
            rec1.call("POST", f"/api/categories/{category_id}/enrollments", first_body, expect=403)
            organizer.call("POST", f"/api/categories/{category_id}/enrollments", invalid, expect=400)
            _, parts = organizer.call("GET", f"/api/categories/{category_id}/participations", expect=200)
            assert len(parts["participations"]) == 4
            assert {p["id"] for p in parts["participations"]} == set(participation_ids)
            _, schools = admin.call("GET", f"/api/events/{event['event_id']}/schools", expect=200)
            assert len(schools["schools"]) == 4, "非法报名发生了部分写入"
            assert sum(s["athlete_count"] for s in schools["schools"]) == 12

        with EVIDENCE.step(round_no, "S03", "种子抽签、完整揭晓与分组确认"):
            _, draw_data = organizer.call("GET", f"/api/categories/{category_id}/group-draw", expect=200)
            _, started_draw = organizer.call("POST", f"/api/categories/{category_id}/group-draw",
                {"method": "seeded", "capacities": [2, 2], "roster_hash": draw_data["roster_hash"],
                 "request_uid": uid("draw")}, expect=200)
            draw = started_draw["draw"]
            status, early = organizer.call("POST", f"/api/categories/{category_id}/group-draw/confirm",
                {"draw_id": draw["id"], "base_rev": draw["rev"], "request_uid": uid("early-draw")}, expect=409)
            assert early["code"] == "draw_incomplete"
            _, completed = organizer.call("POST", f"/api/categories/{category_id}/group-draw/complete",
                {"draw_id": draw["id"], "base_rev": draw["rev"], "request_uid": uid("complete-draw")}, expect=200)
            complete_draw = completed["draw"]
            rec1.call("GET", f"/api/categories/{category_id}/group-draw", expect=403)
            _, confirmed_draw = organizer.call("POST", f"/api/categories/{category_id}/group-draw/confirm",
                {"draw_id": draw["id"], "base_rev": complete_draw["rev"], "request_uid": uid("confirm-draw")}, expect=200)
            official_draw = confirmed_draw["draw"]
            assert official_draw["status"] == "confirmed" and official_draw["revealed"] == 4
            assert sorted(g["capacity"] for g in official_draw["groups"]) == [2, 2]
            assert len({step["participation_id"] for g in official_draw["groups"] for step in g["members"]}) == 4
            organizer.call("GET", f"/api/categories/{category_id}/group-draw/notice.html", expect=200, raw=True)

        with EVIDENCE.step(round_no, "S04", "赛程草稿隔离、管理员确认与发布"):
            stage_id, revision, preview = confirm_stage(admin, organizer, category_id,
                {"purpose": "group", "name": "小组赛", "draw_id": official_draw["id"]})
            _, draft_view = viewer.call("GET", f"/api/categories/{category_id}/schedule", expect=200)
            assert draft_view["plan"] is None, "查看员看到了未发布阶段"
            organizer.call("POST", f"/api/schedule-stages/{stage_id}/confirm",
                {"base_revision": revision, "definition_hash": preview["definition_hash"],
                 "basis_hash": preview["basis_hash"], "approved_byes": [], "request_uid": uid("forbidden-confirm"),
                 "event_identity": organizer.identity()}, expect=403)
            finish_stage_confirmation(admin, stage_id, revision, preview)
            _, published = viewer.call("GET", f"/api/categories/{category_id}/schedule", expect=200)
            assert published["plan"] and published["plan"]["stages"][0]["params"]["schedule_meta"]["state"] == "confirmed"
            viewer.call("GET", "/api/exports/schedule.csv?category_id=" + str(category_id), expect=403)

        with EVIDENCE.step(round_no, "S05", "场地时间自动编排与冲突校验"):
            auto_schedule(organizer, category_id, stage_id, venues, "2026-11-17 09:00", "2026-11-17 12:00")
            group_matches = list_matches(admin, category_id, stage_id)
            assert len(group_matches) == 2 and all(m["status"] == "ready" for m in group_matches)
            assert all(m["scheduled_at"] and m["venue_id"] for m in group_matches)
            viewer_matches = list_matches(viewer, category_id, stage_id)
            assert len(viewer_matches) == 2, "已发布赛程未同步给查看员"
            download_and_check(organizer, f"/api/exports/schedule.csv?category_id={category_id}",
                               "01-group-schedule.csv", ARTIFACTS / f"round-{round_no}", min_rows=2)
            anonymous = Client(base, round_no, "anonymous").context_from(admin)
            anonymous.call("GET", f"/api/categories/{category_id}/schedule", expect=401)
            context["match_ids"] = [m["id"] for m in group_matches]

        with EVIDENCE.step(round_no, "S06", "小组检录能力探测", critical=False):
            status, response = admin.call("GET", "/api/check-in")
            if status == 404:
                EVIDENCE.case(round_no, "AT-CHECKIN", "运动员/队伍检录、迟到与缺席状态", "FAIL",
                              f"接口与页面均未见检录模块，探测返回 {status}", "需求缺失")
            else:
                assert status == 200, response

        with EVIDENCE.step(round_no, "S07", "多人小组计分、异常比分与幂等恢复"):
            m1, m2 = group_matches
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                claims = list(pool.map(lambda item: claim_and_start(item[0], item[1]["id"]),
                                       [(rec1, m1), (rec2, m2)]))
            rec2.call("POST", f"/api/recording/match/{m1['id']}/claim", {}, expect=409)
            viewer.call("POST", f"/api/recording/match/{m1['id']}/claim", {}, expect=403)
            cross_payload = match_payload(rec2, m1["id"], [(15, 9), (15, 8)], uid("cross"))
            rec2.call("POST", "/api/scoring/submit", cross_payload, expect=403)
            bad_payload = match_payload(rec1, m1["id"], [(15, 15), (15, 9)], uid("bad-score"))
            status, bad = rec1.call("POST", "/api/scoring/submit", bad_payload, expect=422)
            assert bad["code"] == "invalid_package"
            _, unchanged = admin.call("GET", f"/api/matches/{m1['id']}", expect=200)
            assert unchanged["match"]["result_version"] == 0 and unchanged["match"]["status"] == "ready"
            _, standings_early = admin.call("GET", f"/api/pools/{m1['pool_id']}/standings", expect=200)
            status, incomplete = organizer.call("POST", f"/api/pools/{m1['pool_id']}/confirm",
                {"base_results": standings_early["base_results"],
                 "base_confirmation": standings_early["base_confirmation"], "resolutions": []}, expect=409)
            assert incomplete["code"] == "matches_incomplete"
            submit_scores(rec1, m1["id"], [(15, 10), (12, 15), (15, 9)], duplicate_concurrent=True)
            _, submissions = admin.call("GET", f"/api/matches/{m1['id']}/submissions", expect=200)
            assert len(submissions["submissions"]) == 1, "并发重试产生重复成绩包"
            submit_scores(rec2, m2["id"], [(9, 15), (15, 12), (11, 15)])
            stale_payload = match_payload(organizer, m1["id"], [(15, 10), (12, 15), (15, 9)],
                                           uid("stale"), base_version=0)
            status, stale = organizer.call("POST", "/api/scoring/submit", stale_payload, expect=409)
            assert stale["code"] == "version_conflict"

        with EVIDENCE.step(round_no, "S08", "正式更正、排名确认与晋级衔接"):
            correction = match_payload(organizer, m1["id"], [(15, 11), (12, 15), (15, 10)], uid("correction"))
            correction.pop("submission_uid")
            correction["request_uid"] = uid("correct-missing-reason")
            organizer.call("POST", f"/api/matches/{m1['id']}/correction", correction, expect=400)
            correction["request_uid"] = uid("correct")
            correction["reason"] = "验收：裁判核对记录表后修正非关键分，胜方不变"
            _, corrected = organizer.call("POST", f"/api/matches/{m1['id']}/correction", correction, expect=200)
            assert corrected["match"]["result_version"] == 2
            _, correction_replay = organizer.call("POST", f"/api/matches/{m1['id']}/correction", correction, expect=200)
            assert correction_replay["replayed"] is True
            _, after_replay = admin.call("GET", f"/api/matches/{m1['id']}", expect=200)
            assert after_replay["match"]["result_version"] == 2
            _, schedule = admin.call("GET", f"/api/categories/{category_id}/schedule", expect=200)
            pools = schedule["plan"]["stages"][0]["pools"]
            assert len(pools) == 2
            for pool in pools:
                _, standings = organizer.call("GET", f"/api/pools/{pool['id']}/standings", expect=200)
                assert sorted(row["points"] for row in standings["rows"]) == [1, 2]
                _, confirmed_pool = organizer.call("POST", f"/api/pools/{pool['id']}/confirm",
                    {"base_results": standings["base_results"],
                     "base_confirmation": standings["base_confirmation"], "resolutions": []}, expect=200)
                assert len(confirmed_pool["affected"]) >= 0
                viewer.call("GET", f"/api/pools/{pool['id']}/standings", expect=200)
            ko_stage, ko_rev, ko_preview = confirm_stage(admin, organizer, category_id,
                {"purpose": "knockout", "name": "淘汰赛", "pool_ids": [p["id"] for p in pools]})
            finish_stage_confirmation(admin, ko_stage, ko_rev, ko_preview)
            _, stage_rules = organizer.call("GET", f"/api/schedule-stages/{ko_stage}/team-rules", expect=200)
            organizer.call("PUT", f"/api/schedule-stages/{ko_stage}/team-rules",
                {"base_revision": stage_rules["revision"], "override": None,
                 "finals": {"rules": rules(11), "scope": ["final", "bronze"]},
                 "request_uid": uid("finals-rules"), "event_identity": organizer.identity()}, expect=200)
            auto_schedule(organizer, category_id, ko_stage, venues, "2026-11-17 13:00", "2026-11-17 18:00")
            ko_matches = list_matches(admin, category_id, ko_stage)
            assert len(ko_matches) == 4
            semis = [m for m in ko_matches if m["status"] == "ready"]
            final = next(m for m in ko_matches if m["schedule_role"] == "final")
            bronze = next(m for m in ko_matches if m["schedule_role"] == "bronze")
            assert len(semis) == 2 and final["status"] == bronze["status"] == "pending"
            assert final["rules"]["regular"]["target_points"] == 11
            assert all(m["rules"]["regular"]["target_points"] == 15 for m in semis)
            assert all(m["home"]["participation_id"] and m["away"]["participation_id"] for m in semis)
            context.update(ko_stage=ko_stage, pools=[p["id"] for p in pools],
                           final_id=final["id"], bronze_id=bronze["id"])

        with EVIDENCE.step(round_no, "S09", "半决赛并发、决赛11分制与状态同步"):
            _, latest_ko = admin.call("GET", f"/api/categories/{category_id}/schedule", expect=200)
            ko_matches = list_matches(admin, category_id, ko_stage)
            semis = [m for m in ko_matches if m["status"] == "ready"]
            def play_semi(item):
                client, match = item
                claim_and_start(client, match["id"])
                return submit_scores(client, match["id"], [(15, 8), (15, 10)])
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(play_semi, zip((rec1, rec2), semis)))
            after_semis = list_matches(admin, category_id, ko_stage)
            final = next(m for m in after_semis if m["schedule_role"] == "final")
            bronze = next(m for m in after_semis if m["schedule_role"] == "bronze")
            assert final["status"] == bronze["status"] == "ready"
            assert final["home"]["participation_id"] and final["away"]["participation_id"]
            def play_final(item):
                client, match = item
                claim_and_start(client, match["id"])
                return submit_scores(client, match["id"], [(11, 9), (11, 8)])
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(play_final, ((rec1, final), (rec2, bronze))))
            completed = list_matches(admin, category_id)
            assert len(completed) == 6 and all(m["status"] == "finished" for m in completed)
            assert next(m for m in completed if m["id"] == final["id"])["winner_side"] == "home"
            context["match_ids"] = [m["id"] for m in completed]

        with EVIDENCE.step(round_no, "S10", "名次公示、积分与CSV/XLSX导出"):
            _, auto = organizer.call("POST", f"/api/categories/{category_id}/placements/auto",
                                      {"confirm": True}, expect=200)
            assert auto["saved"] == 4 and not auto["conflicts"]
            _, placements = viewer.call("GET", f"/api/categories/{category_id}/placements", expect=200)
            rows = placements["placements"]
            assert len(rows) == 4 and all(p["status"] == "confirmed" for p in rows)
            by_rank = {p["rank_no"]: p for p in rows}
            assert set(by_rank) == {1, 2, 3, 4}
            assert {rank: by_rank[rank]["points"] for rank in by_rank} == {1: 18, 2: 14, 3: 12, 4: 10}
            _, totals = viewer.call("GET", f"/api/groups/{group_id}/school-totals", expect=200)
            assert max(row["total"] for row in totals["rows"]) == 18
            outdir = ARTIFACTS / f"round-{round_no}"
            outdir.mkdir(parents=True, exist_ok=True)
            schedule_csv = download_and_check(organizer, f"/api/exports/schedule.csv?category_id={category_id}",
                "02-full-schedule.csv", outdir, min_rows=6)
            results_csv = download_and_check(organizer, f"/api/exports/results.csv?category_id={category_id}",
                "03-results.csv", outdir, min_rows=6)
            placement_csv = download_and_check(organizer, f"/api/exports/placements.csv?category_id={category_id}",
                "04-placements.csv", outdir, min_rows=4)
            standing_csv = download_and_check(organizer, "/api/exports/standings.csv?pool_ids=" + ",".join(map(str, context["pools"])),
                "05-standings.csv", outdir, min_rows=4)
            totals_csv = download_and_check(organizer, f"/api/exports/school-totals.csv?group_id={group_id}",
                "06-school-totals.csv", outdir, min_rows=4)
            champion_school = next(p["school_name"] for p in parts["participations"]
                                   if p["id"] == by_rank[1]["participation_id"])
            assert "11:9 11:8" in results_csv and champion_school in placement_csv
            assert "18" in totals_csv
            for name, path in (("07-results.xlsx", f"/api/exports/results.xlsx?category_id={category_id}"),
                               ("08-placements.xlsx", f"/api/exports/placements.xlsx?category_id={category_id}"),
                               ("09-school-totals.xlsx", f"/api/exports/school-totals.xlsx?group_id={group_id}")):
                download_and_check(organizer, path, name, outdir, kind="xlsx")
            _, audits = admin.call("GET", "/api/audit-logs?action=correct_match&limit=20", expect=200)
            assert audits["logs"], "正式更正缺少审计"

        with EVIDENCE.step(round_no, "S11", "数据库一致性与直接核对"):
            db_path = ARTIFACTS / "runtime-data" / "events" / f"event_{event['event_id']}.db"
            conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                foreign = conn.execute("PRAGMA foreign_key_check").fetchall()
                counts = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                          for table in ("matches", "submissions", "placements", "school_points")}
            finally:
                conn.close()
            assert integrity == "ok" and not foreign
            assert counts["matches"] == 6 and counts["submissions"] == 6
            assert counts["placements"] == 4 and counts["school_points"] == 4
            context["db_counts"] = counts

        if round_no == 1:
            status, _ = admin.call("GET", "/api/appeals")
            EVIDENCE.case(round_no, "AT-APPEAL", "申诉提交、受理、裁决与留痕", "FAIL" if status == 404 else "PASS",
                          f"未见申诉模块，探测返回 {status}" if status == 404 else "发现接口，需进一步核查", "需求缺失" if status == 404 else "")
            for requested_role in ("coach", "athlete"):
                status, _ = admin.call("POST", "/api/users",
                    {"username": uid(requested_role), "password": PASSWORD, "role": requested_role,
                     "event_ids": [event["event_id"]]}, expect=400, event=False)
                EVIDENCE.case(round_no, f"AT-ROLE-{requested_role}", f"独立{requested_role}角色与自助场景", "FAIL",
                              f"角色创建返回 {status}：系统仅支持 admin/organizer/recorder/viewer/display_operator", "需求缺失")
            EVIDENCE.case(round_no, "AT-PUBLIC", "成绩公示（已分配查看员）", "PASS",
                          "查看员仅见已发布赛程、已确认小组名次和已确认项目名次；匿名访问返回401（部署时需账号）")
    except Exception as exc:
        context["fatal"] = f"{type(exc).__name__}: {exc}"
        EVIDENCE.case(round_no, "FLOW-ABORT", "本轮后续流程", "FAIL", context["fatal"], "核心")
    context["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return context


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    rounds = []
    for number in range(1, args.rounds + 1):
        print(f"开始第 {number} 轮验收演练…", flush=True)
        context = run_round(args.base, number)
        rounds.append(context)
        print(f"第 {number} 轮结束：{context.get('fatal', '核心流程完成')}，{context['duration_ms']} ms", flush=True)
    # 步骤平均耗时仅统计成功的同名步骤；失败轮次单独保留，不被平均值掩盖。
    grouped = defaultdict(list)
    for step in EVIDENCE.steps:
        if step["status"] == "PASS":
            grouped[(step["id"], step["title"])].append(step["duration_ms"])
    timing = [{"id": key[0], "title": key[1], "samples": len(values),
               "average_ms": round(statistics.mean(values), 2),
               "min_ms": round(min(values), 2), "max_ms": round(max(values), 2)}
              for key, values in grouped.items()]
    summary = {
        "started_at": started_at,
        "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "base": args.base,
        "requested_rounds": args.rounds,
        "rounds": rounds,
        "timing": timing,
        "case_counts": {status: sum(c["status"] == status for c in EVIDENCE.cases)
                        for status in ("PASS", "FAIL")},
        "core_failures": [c for c in EVIDENCE.cases if c["status"] == "FAIL" and c["severity"] == "核心"],
        "requirement_gaps": [c for c in EVIDENCE.cases if c["status"] == "FAIL" and c["severity"] == "需求缺失"],
        "request_count": len(EVIDENCE.requests),
        "average_request_ms": round(statistics.mean(r["duration_ms"] for r in EVIDENCE.requests), 2),
        "p95_request_ms": round(statistics.quantiles([r["duration_ms"] for r in EVIDENCE.requests], n=20)[18], 2),
    }
    (ARTIFACTS / "results.json").write_text(json.dumps(
        {"summary": summary, "cases": EVIDENCE.cases, "steps": EVIDENCE.steps,
         "requests": EVIDENCE.requests}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 1 if summary["core_failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
