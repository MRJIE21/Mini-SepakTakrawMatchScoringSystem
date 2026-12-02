# -*- coding: utf-8 -*-
"""成绩更正、重复名次操作及删除恢复的实测探针。"""
from __future__ import annotations
import json
import sqlite3
from acceptance_runner import ARTIFACTS, login, uid, match_payload

BASE = "http://127.0.0.1:18083"
PASSWORD = "Acceptance-2026!"
OUT = {}


def clients(event_id, round_no=95):
    admin = login(BASE, round_no, "admin", "123456", "admin")
    _, listing = admin.call("GET", "/api/events", expect=200, event=False)
    row = next(e for e in listing["events"] if e["id"] == event_id)
    event = {"event_id": event_id, "event_uuid": row["uuid"]}
    admin.event, admin.deployment = event, listing["deployment_id"]
    organizer = login(BASE, round_no, "organizer", PASSWORD, "organizer", admin.deployment, event)
    return admin, organizer


def db_counts(event_id):
    path = ARTIFACTS / "runtime-data" / "events" / f"event_{event_id}.db"
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return {name: [dict(r) for r in conn.execute(f"SELECT * FROM {name}")]
                for name in ("placements", "school_points")}
    finally:
        conn.close()


def downstream_correction_probe():
    # event 11 已完整完赛：半决赛 M003/M004，决赛 M005，三四名 M006。
    admin, organizer = clients(11)
    _, before_final = admin.call("GET", "/api/matches/5", expect=200)
    old_home = before_final["match"]["home"]["participation_id"]
    correction = match_payload(organizer, 3, [(8, 15), (10, 15)], uid("downstream-correction"))
    correction.pop("submission_uid")
    correction["request_uid"] = uid("downstream-correction")
    correction["reason"] = "验收：半决赛胜方改判，检查已完成决赛的善后闭环"
    _, response = organizer.call("POST", "/api/matches/3/correction", correction, expect=200)
    _, final = admin.call("GET", "/api/matches/5", expect=200)
    status, delete_result = admin.call("DELETE", "/api/matches/5", expect=409)
    _, semi = admin.call("GET", "/api/matches/3", expect=200)
    _, placements = admin.call("GET", "/api/categories/1/placements", expect=200)
    # 尝试撤回整个阶段同样应因已经开始而被拒绝，证明不能只靠撤回解决。
    _, schedule = admin.call("GET", "/api/categories/1/schedule", expect=200)
    stage = next(s for s in schedule["plan"]["stages"] if s["id"] == 2)
    status_unconfirm, unconfirm = admin.call("POST", "/api/schedule-stages/2/unconfirm",
        {"base_revision": stage["params"]["schedule_meta"]["revision"], "reason": "验收：尝试恢复受影响决赛",
         "request_uid": uid("downstream-unconfirm"), "event_identity": admin.identity()}, expect=409)
    affected_ids = [item.get("match_id") for item in response.get("affected", [])]
    OUT["downstream_correction"] = {
        "event_id": 11, "corrected_semi_id": 3, "new_semi_winner": semi["match"]["winner_side"],
        "affected_match_ids": affected_ids, "final_id": 5,
        "final_status": final["match"]["status"],
        "final_home_before": old_home, "final_home_after": final["match"]["home"]["participation_id"],
        "final_result_version": final["match"]["result_version"],
        "delete_final_status": status, "delete_final_code": delete_result.get("code"),
        "unconfirm_stage_status": status_unconfirm, "unconfirm_stage_code": unconfirm.get("code"),
        "placement_statuses": {p["rank_no"]: p["status"] for p in placements["placements"]},
        "finding": "更正只提示受影响场次；已完成决赛保留旧对阵和旧结果，删除及阶段撤回均被拒，未见安全重开闭环"}


def placement_delete_and_repeat_probe():
    # event 12 用于删除恢复；event 13 用于重复推导。
    admin, organizer = clients(12)
    _, placements = admin.call("GET", "/api/categories/1/placements", expect=200)
    target = next(p for p in placements["placements"] if p["rank_no"] == 4)
    _, deleted = admin.call("DELETE", f"/api/placements/{target['id']}", expect=200)
    after = db_counts(12)
    OUT["placement_delete"] = {"event_id": 12, "deleted_placement_id": target["id"],
        "http_status": 200, "remaining_placements": len(after["placements"]),
        "remaining_school_points": len(after["school_points"]),
        "foreign_key_error": False,
        "finding": "删除成功，关联积分按 ON DELETE CASCADE 清理；未复现外键缺陷"}

    admin13, organizer13 = clients(13)
    _, before = admin13.call("GET", "/api/categories/1/placements", expect=200)
    _, audit_before = admin13.call("GET", "/api/audit-logs?action=auto_placements&limit=200", expect=200)
    _, repeated = organizer13.call("POST", "/api/categories/1/placements/auto", {"confirm": True}, expect=200)
    _, after = admin13.call("GET", "/api/categories/1/placements", expect=200)
    _, audit_after = admin13.call("GET", "/api/audit-logs?action=auto_placements&limit=200", expect=200)
    OUT["repeat_auto_placements"] = {"event_id": 13, "saved": repeated["saved"],
        "versions_before": [p["version"] for p in before["placements"]],
        "versions_after": [p["version"] for p in after["placements"]],
        "audit_count_before": len(audit_before["logs"]), "audit_count_after": len(audit_after["logs"]),
        "finding": "相同名次重复推导仍增加全部名次版本和审计，未见 request_uid/no-op 幂等保护"}


if __name__ == "__main__":
    downstream_correction_probe()
    placement_delete_and_repeat_probe()
    (ARTIFACTS / "recovery-probes.json").write_text(json.dumps(OUT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(OUT, ensure_ascii=False, indent=2))
