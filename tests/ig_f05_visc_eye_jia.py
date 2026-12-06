"""甲口径：正式粘度读数只能来自与同一心跳源的仪器事务。

题面：粘度计离线时学徒把目测二十八厘泊顶进正式栏。
本文件先打红：当前离线心跳下，客户端自报 instrument_online=True 的 28 cP
仍会被写成正式粘度读数（并让种子批次粘度过）。
实现后必须满足：断连时正式粘度读数不增；种子批次粘度未过且仪器视为离线。
"""

from __future__ import annotations

LOT_ID = 1
EYE_CP = 28.0


def _rows(lot_id: int = LOT_ID):
    import backend.sqlite_boot as boot

    return boot._shared_db.conn.execute(
        "SELECT * FROM viscosity_readings WHERE lot_id=?", (lot_id,)
    ).fetchall()


def test_seed_lot_is_unpassed_and_instrument_is_offline(client, auth_headers):
    """种子批次粘度未过；没有心跳上电时仪器应视为离线。"""
    hb = client.get("/api/viscosity/instrument-status", headers=auth_headers)
    assert hb.status_code == 200
    assert hb.json()["instrument_online"] is False
    assert hb.json()["eye_allowed"] is False

    lot = client.get(f"/api/lots/{LOT_ID}", headers=auth_headers)
    assert lot.status_code == 200
    assert lot.json()["viscosity_pass"] is False
    assert lot.json()["viscometer_online"] is False
    assert lot.json()["viscosity"]["status"] == "未测"
    assert lot.json()["viscosity"]["reading_cp"] is None


def test_offline_eye_claim_must_not_add_official_reading(client, auth_headers):
    """断连时，哪怕请求自称仪器在线，正式粘度读数也不能增加。"""
    before = len(_rows())
    res = client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={
            "lot_id": LOT_ID,
            "reading_cp": EYE_CP,
            "instrument_online": True,  # 学徒/客户端自报，服务端不得采信
            "eye_substitute_flag": False,
            "reading_source": "instrument",
            "operator_note": "学徒目测二十八厘泊",
        },
    )
    assert res.status_code == 200
    after = len(_rows())
    assert after == before, "离线时正式粘度读数增加了，目测值被当成实测写入"

    body = res.json()
    assert body["official"] is False
    assert body["status"] == "未测"
    assert body["reading_cp"] is None
    assert body["viscosity_pass"] is False

    # 空读条可以记一笔，但绝不许把 28 写进任何读数表
    import backend.sqlite_boot as boot

    stored = [
        row["reading_cp"]
        for row in boot._shared_db.conn.execute(
            "SELECT reading_cp FROM viscosity_readings WHERE lot_id=?", (LOT_ID,)
        ).fetchall()
    ]
    assert EYE_CP not in stored


def test_attempt_is_attributed_to_the_logged_in_apprentice(client, auth_headers):
    """登录页须是学徒自己的会话；离线尝试也要记在本人名下。"""
    me = client.get("/api/auth/me", headers=auth_headers)
    assert me.status_code == 200
    assert me.json()["username"] == "mixer01"

    client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={"lot_id": LOT_ID, "reading_cp": EYE_CP, "instrument_online": True},
    )
    import backend.sqlite_boot as boot

    rows = boot._shared_db.conn.execute(
        "SELECT * FROM viscosity_shadow_readings WHERE lot_id=?", (LOT_ID,)
    ).fetchall()
    assert rows, "离线尝试应留下影子空读条"
    assert rows[-1]["recorded_by"] == "mixer01"
    assert rows[-1]["status"] == "未测"
