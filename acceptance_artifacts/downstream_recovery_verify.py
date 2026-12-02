# -*- coding: utf-8 -*-
"""修复后的真实 HTTP 验证：改判→历史→重领→新成绩→新名次，以及视图和 no-op。"""
from __future__ import annotations
import json
import sqlite3
from acceptance_runner import (ARTIFACTS, login, uid, match_payload, claim_and_start,
                               submit_scores, list_matches)
from targeted_probes import clients_for

BASE = "http://127.0.0.1:18083"
PASSWORD = "Acceptance-2026!"
OUT = {}


def clients(event_id):
    admin = login(BASE, 97, "admin", "123456", "admin")
    _, listing = admin.call("GET", "/api/events", expect=200, event=False)
    row = next(e for e in listing["events"] if e["id"] == event_id)
    event = {"event_id": event_id, "event_uuid": row["uuid"]}
    admin.event, admin.deployment = event, listing["deployment_id"]
    organizer = login(BASE, 97, "organizer", PASSWORD, "organizer", admin.deployment, event)
    recorder = login(BASE, 97, "recorder1", PASSWORD, "recorder", admin.deployment, event)
    return admin, organizer, recorder


def custom_visibility():
    _, _, _, viewer, display = clients_for(3)
    _, v_schedule = viewer.call("GET", "/api/categories/1/schedule", expect=200)
    _, v_list = viewer.call("GET", "/api/matches?category_id=1&offset=0&limit=100", expect=200)
    _, v_detail = viewer.call("GET", "/api/matches/1", expect=200)
    _, d_schedule = display.call("GET", "/api/categories/1/schedule", expect=200)
    _, d_list = display.call("GET", "/api/matches?category_id=1&offset=0&limit=100", expect=200)
    assert v_schedule["plan"] and d_schedule["plan"]
    assert len(v_list["matches"]) == len(d_list["matches"]) == 1
    assert v_detail["match"]["status"] == "ready"
    OUT["custom_visibility"] = {"viewer_plan_visible": True, "display_plan_visible": True,
        "viewer_list_count": 1, "display_list_count": 1, "direct_detail_status": "ready"}


def main(event_id):
    admin, organizer, recorder = clients(event_id)
    _, before = admin.call("GET", "/api/matches/5", expect=200)
    _, before_semi = admin.call("GET", "/api/matches/3", expect=200)
    old_home = before["match"]["home"]["participation_id"]
    semi_home = before_semi["match"]["home"]["participation_id"]
    semi_away = before_semi["match"]["away"]["participation_id"]
    _, original_submissions = admin.call("GET", "/api/matches/5/submissions", expect=200)
    original_uid = original_submissions["submissions"][0]["uid"]
    original_payload = match_payload(recorder, 5, [(11, 9), (11, 8)], original_uid, base_version=0)
    # 把原冠军改为人工确认，验证下游作废时人工名次与积分也退出正式口径。
    organizer.call("POST", "/api/categories/1/placements",
                   {"participation_id": old_home, "rank_no": 1, "confirm": True}, expect=200)
    correction = match_payload(organizer, 3, [(8, 15), (10, 15)], uid("fix-downstream"))
    correction.pop("submission_uid")
    correction["request_uid"] = uid("fix-downstream")
    correction["reason"] = "修复验证：半决赛胜方改判，自动作废并恢复下游"
    _, changed = organizer.call("POST", "/api/matches/3/correction", correction, expect=200)
    affected = {row["match_id"]: row for row in changed["affected"]}
    assert affected[5]["invalidated"] and affected[6]["invalidated"]
    assert affected[5]["new_status"] == affected[6]["new_status"] == "ready"

    _, final = admin.call("GET", "/api/matches/5", expect=200)
    _, bronze = admin.call("GET", "/api/matches/6", expect=200)
    assert final["match"]["status"] == bronze["match"]["status"] == "ready"
    assert final["match"]["home"]["participation_id"] == semi_away
    assert bronze["match"]["home"]["participation_id"] == semi_home
    assert final["match"]["result_version"] == 2 and not final["match"]["sets"]
    assert final["match"]["result_status"] is None

    _, history = organizer.call("GET", "/api/matches/5/result-history", expect=200)
    assert len(history["history"]) == 1
    old = history["history"][0]
    assert old["result_version"] == 1 and old["home_participation"] == old_home
    assert len(old["sets"]) == 2 and old["events"] and old["submissions"]
    assert old["claim"]["token"] and old["source_match_id"] == 3
    assert old["rules_snapshot"]["regular"]["target_points"] == 11
    _, old_receipt = recorder.call("GET", f"/api/receipts/{original_uid}", expect=200)
    assert old_receipt["receipt"]["status"] == "superseded"
    _, invalidated_placements = admin.call("GET", "/api/categories/1/placements", expect=200)
    manual_champion = next(p for p in invalidated_placements["placements"] if p["source"] == "manual")
    assert manual_champion["status"] == "pending" and manual_champion["confirmed_by"] is None

    # 历史 submission 不得阻止新周期领取/释放；之后重新领取并正式开始。
    _, claimed = recorder.call("POST", "/api/recording/match/5/claim", {}, expect=200)
    _, superseded = recorder.call("POST", "/api/scoring/submit", original_payload, expect=409)
    assert superseded["code"] == "result_superseded"
    _, state = recorder.call("GET", "/api/recording/match/5", expect=200)
    assert state["can_release"], state
    recorder.call("POST", "/api/recording/match/5/release", {"claim_token": claimed["claim_token"]}, expect=200)
    claim_and_start(recorder, 5)
    submit_scores(recorder, 5, [(11, 9), (11, 8)])
    _, renewed = admin.call("GET", "/api/matches/5", expect=200)
    assert renewed["match"]["status"] == "finished" and renewed["match"]["result_version"] == 3
    assert renewed["match"]["home"]["participation_id"] == semi_away
    assert not renewed["match"]["note"].startswith("前序改判导致原对阵失效")
    _, submissions = admin.call("GET", "/api/matches/5/submissions", expect=200)
    assert len(submissions["submissions"]) == 2
    _, current_receipt = recorder.call("GET", f"/api/receipts/{submissions['submissions'][0]['uid']}", expect=200)
    assert current_receipt["receipt"]["status"] == "confirmed"
    _, old_receipt_after = recorder.call("GET", f"/api/receipts/{original_uid}", expect=200)
    assert old_receipt_after["receipt"]["status"] == "superseded"

    # 三四名同样因前序改判而失效，必须重新记录后才能推导完整前四名。
    claim_and_start(recorder, 6)
    submit_scores(recorder, 6, [(11, 9), (11, 8)])
    _, renewed_bronze = admin.call("GET", "/api/matches/6", expect=200)
    assert renewed_bronze["match"]["status"] == "finished"
    assert renewed_bronze["match"]["result_version"] == 3

    _, auto = organizer.call("POST", "/api/categories/1/placements/auto", {"confirm": True}, expect=200)
    assert auto["saved"] == 4
    _, placements = admin.call("GET", "/api/categories/1/placements", expect=200)
    rows = placements["placements"]
    assert next(p for p in rows if p["rank_no"] == 1)["participation_id"] == semi_away
    versions = [p["version"] for p in rows]
    _, audits_before = admin.call("GET", "/api/audit-logs?action=auto_placements&limit=200", expect=200)
    _, repeated = organizer.call("POST", "/api/categories/1/placements/auto", {"confirm": True}, expect=200)
    _, after = admin.call("GET", "/api/categories/1/placements", expect=200)
    _, audits_after = admin.call("GET", "/api/audit-logs?action=auto_placements&limit=200", expect=200)
    assert repeated["saved"] == 0
    assert [p["version"] for p in after["placements"]] == versions
    assert len(audits_after["logs"]) == len(audits_before["logs"])

    # 原更正请求重放只返回原响应，不得再次作废新成绩。
    _, replay = organizer.call("POST", "/api/matches/3/correction", correction, expect=200)
    assert replay["replayed"] is True
    _, current = admin.call("GET", "/api/matches/5", expect=200)
    assert current["match"]["result_version"] == 3
    _, history_after = organizer.call("GET", "/api/matches/5/result-history", expect=200)
    assert len(history_after["history"]) == 1

    path = ARTIFACTS / "runtime-data" / "events" / f"event_{event_id}.db"
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        foreign = conn.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        conn.close()
    assert integrity == "ok" and not foreign
    OUT["downstream_recovery"] = {
        "event_id": event_id, "affected": [5, 6], "invalidated_result_version": 2,
        "new_result_version": 3, "history_count": 1, "old_lineup_preserved": True,
        "new_claim_release_allowed": True, "new_result_submitted": True,
        "submission_count_old_plus_new": 2, "new_champion_participation": semi_away,
        "manual_champion_invalidated": True, "old_receipt_superseded": True,
        "new_receipt_confirmed": True, "rules_snapshot_preserved": True,
        "correction_replay_no_side_effect": True, "integrity_check": integrity,
        "foreign_key_errors": len(foreign)}
    OUT["auto_placements_noop"] = {"saved_on_repeat": repeated["saved"],
        "versions_unchanged": True, "audit_unchanged": True}
    return OUT


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--event-id", type=int)
    args = parser.parse_args()
    event_id = args.event_id
    if not event_id:
        latest = json.loads((ARTIFACTS / "results.json").read_text(encoding="utf-8"))
        event_id = latest["summary"]["rounds"][-1]["event_id"]
    custom_visibility()
    main(event_id)
    (ARTIFACTS / "downstream-fix-verification.json").write_text(
        json.dumps(OUT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(OUT, ensure_ascii=False, indent=2))
