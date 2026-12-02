# -*- coding: utf-8 -*-
"""针对验收中发现的边界做最小复现；只使用隔离实例中的 aborted probe 赛事。"""
from __future__ import annotations
import json
import sqlite3
from pathlib import Path
from acceptance_runner import (ARTIFACTS, login, uid, confirm_stage, finish_stage_confirmation,
                               auto_schedule, list_matches, claim_and_start, match_payload)

BASE = "http://127.0.0.1:18083"
PASSWORD = "Acceptance-2026!"
OUT = {}


def clients_for(event_id):
    admin = login(BASE, 90, "admin", "123456", "admin")
    _, listing = admin.call("GET", "/api/events", expect=200, event=False)
    event_row = next(e for e in listing["events"] if e["id"] == event_id)
    event = {"event_id": event_id, "event_uuid": event_row["uuid"]}
    deployment = listing["deployment_id"]
    admin.event, admin.deployment = event, deployment
    organizer = login(BASE, 90, "organizer", PASSWORD, "organizer", deployment, event)
    recorder = login(BASE, 90, "recorder1", PASSWORD, "recorder", deployment, event)
    viewer = login(BASE, 90, "viewer", PASSWORD, "viewer", deployment, event)
    display = login(BASE, 90, "display", PASSWORD, "display_operator", deployment, event)
    return admin, organizer, recorder, viewer, display


def roster_probe():
    # event 2 在首次边界探测中保留了 4 支完整队和 1 支两人队，尚未抽签。
    admin, organizer, recorder, viewer, display = clients_for(2)
    cid = 1
    _, parts = organizer.call("GET", f"/api/categories/{cid}/participations", expect=200)
    incomplete = next(p for p in parts["participations"] if p["school_name"] == "非法人数学校R1")
    _, schools = admin.call("GET", "/api/events/2/schools", expect=200)
    assert len(parts["participations"]) == 5
    _, draw_data = organizer.call("GET", f"/api/categories/{cid}/group-draw", expect=200)
    _, started = organizer.call("POST", f"/api/categories/{cid}/group-draw",
        {"method": "random", "capacities": [2, 3], "roster_hash": draw_data["roster_hash"],
         "request_uid": uid("roster-probe-draw")}, expect=200)
    draw = started["draw"]
    _, completed = organizer.call("POST", f"/api/categories/{cid}/group-draw/complete",
        {"draw_id": draw["id"], "base_rev": draw["rev"], "request_uid": uid("roster-probe-complete")}, expect=200)
    current = completed["draw"]
    _, confirmed = organizer.call("POST", f"/api/categories/{cid}/group-draw/confirm",
        {"draw_id": draw["id"], "base_rev": current["rev"], "request_uid": uid("roster-probe-confirm")}, expect=200)
    sid, rev, preview = confirm_stage(admin, organizer, cid,
        {"purpose": "group", "name": "资料边界复现小组赛", "draw_id": confirmed["draw"]["id"]})
    finish_stage_confirmation(admin, sid, rev, preview)
    _, structure = admin.call("GET", "/api/events/2/structure", expect=200)
    auto_schedule(organizer, cid, sid, structure["venues"], "2026-11-18 09:00", "2026-11-18 18:00")
    matches = list_matches(admin, cid, sid)
    target = next(m for m in matches if incomplete["id"] in
                  (m["home"]["participation_id"], m["away"]["participation_id"]))
    claim_and_start(recorder, target["id"])
    payload = match_payload(recorder, target["id"], [(15, 9), (15, 8)], uid("roster-probe-score"))
    _, result = recorder.call("POST", "/api/scoring/submit", payload, expect=200)
    _, final = admin.call("GET", f"/api/matches/{target['id']}", expect=200)
    assert final["match"]["status"] == "finished"
    OUT["incomplete_roster"] = {
        "event_id": 2, "participation_id": incomplete["id"], "team_members": 2,
        "draw_confirmed": True, "scheduled": True, "match_id": target["id"],
        "pool_id": target["pool_id"], "official_result_saved": result["duplicate"] is False,
        "status": final["match"]["status"],
        "finding": "两人队伍可从报名一路进入正式计分，未在正式记录前阻断"}
    # 其余场次刻意保留未完成，供浏览器复现“强制确认”前后端矛盾。


def custom_visibility_probe():
    # event 3 同样只有报名数据；用编排人员直接添加自定义比赛，不走管理员阶段确认。
    admin, organizer, recorder, viewer, display = clients_for(3)
    cid = 1
    _, parts = organizer.call("GET", f"/api/categories/{cid}/participations", expect=200)
    pids = [p["id"] for p in parts["participations"] if p["school_name"] != "非法人数学校R2"][:2]
    _, created = organizer.call("POST", "/api/matches",
        {"category_id": cid, "home_participation": pids[0], "away_participation": pids[1],
         "round_label": "自定义直接比赛", "request_uid": uid("custom-direct"),
         "event_identity": organizer.identity()}, expect=200)
    mid = created["match_id"]
    _, queue = recorder.call("GET", "/api/scoring/queue?offset=0&limit=100", expect=200)
    _, detail = recorder.call("GET", f"/api/scoring/match/{mid}", expect=200)
    _, viewer_list = viewer.call("GET", f"/api/matches?category_id={cid}&offset=0&limit=100", expect=200)
    _, viewer_schedule = viewer.call("GET", f"/api/categories/{cid}/schedule", expect=200)
    _, viewer_detail = viewer.call("GET", f"/api/matches/{mid}", expect=200)
    _, display_list = display.call("GET", f"/api/matches?category_id={cid}&offset=0&limit=100", expect=200)
    _, display_schedule = display.call("GET", f"/api/categories/{cid}/schedule", expect=200)
    OUT["custom_match_visibility"] = {
        "event_id": 3, "match_id": mid, "plan_status": detail["match"]["plan_status"],
        "recorder_queue_contains": any(m["id"] == mid for m in queue["matches"]),
        "recorder_can_score": detail["match"]["can_score"],
        "viewer_schedule_plan": viewer_schedule["plan"],
        "viewer_list_count": len(viewer_list["matches"]),
        "viewer_direct_detail_status": viewer_detail["match"]["status"],
        "display_schedule_plan": display_schedule["plan"],
        "display_list_contains": any(m["id"] == mid for m in display_list["matches"]),
        "finding": "同一自定义场次在记录队列、查看员赛程列表、大屏列表及直接详情之间可见性不一致"}


if __name__ == "__main__":
    roster_probe()
    custom_visibility_probe()
    path = ARTIFACTS / "targeted-probes.json"
    path.write_text(json.dumps(OUT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(OUT, ensure_ascii=False, indent=2))
