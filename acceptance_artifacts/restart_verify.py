# -*- coding: utf-8 -*-
"""服务重启后的数据与原提交包恢复验证。"""
from __future__ import annotations
import json
import re
import sqlite3
from acceptance_runner import ARTIFACTS, login, list_matches, match_payload

BASE = "http://127.0.0.1:18083"
results = json.loads((ARTIFACTS / "results.json").read_text(encoding="utf-8"))
uid = None
for request in results["requests"]:
    if request["round"] == 3 and request["path"] == "/api/scoring/submit" and request["status"] == 200 \
            and '"duplicate": false' in request["response_preview"] and '"subject_id": 5' in request["response_preview"]:
        uid = re.search(r'"uid": "([^"]+)"', request["response_preview"]).group(1)
assert uid, "未找到重启前决赛提交 UID"
admin = login(BASE, 96, "admin", "123456", "admin")
_, listing = admin.call("GET", "/api/events", expect=200, event=False)
row = next(e for e in listing["events"] if e["id"] == 13)
event = {"event_id": 13, "event_uuid": row["uuid"]}
admin.event, admin.deployment = event, listing["deployment_id"]
recorder = login(BASE, 96, "recorder1", "Acceptance-2026!", "recorder", admin.deployment, event)
matches = list_matches(admin, 1)
assert len(matches) == 6 and all(m["status"] == "finished" for m in matches)
_, placements = admin.call("GET", "/api/categories/1/placements", expect=200)
assert len(placements["placements"]) == 4 and all(p["status"] == "confirmed" for p in placements["placements"])
_, before = admin.call("GET", "/api/matches/5", expect=200)
assert before["match"]["result_version"] == 1
payload = match_payload(recorder, 5, [(11, 9), (11, 8)], uid, base_version=0)
_, replay = recorder.call("POST", "/api/scoring/submit", payload, expect=200)
assert replay["duplicate"] is True
_, after = admin.call("GET", "/api/matches/5", expect=200)
_, submissions = admin.call("GET", "/api/matches/5/submissions", expect=200)
assert after["match"]["result_version"] == 1 and len(submissions["submissions"]) == 1
path = ARTIFACTS / "runtime-data" / "events" / "event_13.db"
conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
try:
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    foreign = conn.execute("PRAGMA foreign_key_check").fetchall()
    submission_count = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
finally:
    conn.close()
assert integrity == "ok" and not foreign and submission_count == 6
out = {"event_id": 13, "restart_completed": True, "finished_matches": 6,
       "confirmed_placements": 4, "original_submission_uid": uid,
       "replay_duplicate": replay["duplicate"], "result_version_after_replay": after["match"]["result_version"],
       "final_submission_records": len(submissions["submissions"]),
       "event_submission_records": submission_count, "integrity_check": integrity,
       "foreign_key_errors": len(foreign),
       "finding": "重启后成绩、名次及原提交包均保持一致；原包重试返回 duplicate，不重复记分"}
(ARTIFACTS / "restart-recovery.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))
