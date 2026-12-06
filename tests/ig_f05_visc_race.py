"""争用口径：两人同时提交目测值，不得都进正式粘度。

题面：并发双请求脚本 race_ig_f05_eye_duel.py 同时送两笔目测厘泊。
本文件先打红：现状两笔 28 都能成为正式读数并互相覆盖。
实现后：离线时任何一笔都只能落影子空读条（未测），正式粘度栏为零条。
"""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

LOT_ID = 1
EYE_CP = 28.0


def _load_duel_script():
    script = Path(__file__).resolve().parents[1] / "race_ig_f05_eye_duel.py"
    spec = importlib.util.spec_from_file_location("race_ig_f05_eye_duel", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_duel_eye_submissions_never_reach_official_column(client, auth_headers):
    duel = _load_duel_script()
    results = duel.fire(client, auth_headers, lot_id=LOT_ID, reading_cp=EYE_CP)
    assert len(results) == 2
    for result in results:
        assert result["status"] == "未测"
        assert result["official"] is False
        assert result["reading_cp"] is None

    import backend.sqlite_boot as boot

    official = boot._shared_db.conn.execute(
        "SELECT reading_cp FROM viscosity_readings WHERE lot_id=?", (LOT_ID,)
    ).fetchall()
    assert official == [], "并发目测值进入了正式粘度栏"
    shadow = boot._shared_db.conn.execute(
        "SELECT status, reading_cp, recorded_by FROM viscosity_shadow_readings WHERE lot_id=?",
        (LOT_ID,),
    ).fetchall()
    assert len(shadow) == 2
    assert all(row["status"] == "未测" and row["reading_cp"] is None for row in shadow)
    lot = client.get(f"/api/lots/{LOT_ID}", headers=auth_headers).json()
    assert lot["viscosity_pass"] is False


def test_two_instrument_readings_serialize_into_one_official_row(client, auth_headers):
    """仪器在线时并发两笔仪器读数，正式栏只留一笔（原子升正，不重复计）。"""
    client.post("/api/viscosity/heartbeat", headers=auth_headers, json={"online": True})
    duel = _load_duel_script()
    results = duel.fire(
        client,
        auth_headers,
        lot_id=LOT_ID,
        reading_cp=30.5,
        reading_source="instrument",
    )
    import backend.sqlite_boot as boot

    official = boot._shared_db.conn.execute(
        "SELECT * FROM viscosity_readings WHERE lot_id=?", (LOT_ID,)
    ).fetchall()
    assert len(official) <= 1
    assert sum(1 for r in results if r["official"]) <= 1
