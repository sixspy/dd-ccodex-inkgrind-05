"""乙口径：断连只在影子空读条记未测，恢复后原子升正覆盖。

题面：看板的粘度签被涂成已通过而仪器仍灰。
本文件先打红：空读条不存在，离线提交仍会写正式读数并把看板粘度签涂成已通过；
连通灯与粘度台不是同一来源。实现后必须满足：
空读条只许写“未测”，连 28 也不许写；连通恢复后只收仪器数，学徒口述作废。
"""

from __future__ import annotations

LOT_ID = 1
EYE_CP = 28.0


def _shadow(lot_id: int = LOT_ID):
    import backend.sqlite_boot as boot

    return boot._shared_db.conn.execute(
        "SELECT * FROM viscosity_shadow_readings WHERE lot_id=?", (lot_id,)
    ).fetchall()


def test_shadow_row_records_untested_not_28(client, auth_headers):
    res = client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={
            "lot_id": LOT_ID,
            "reading_cp": EYE_CP,
            "instrument_online": True,
            "operator_note": "目测二十八",
        },
    )
    assert res.status_code == 200
    rows = _shadow()
    assert rows, "离线提交未留下影子空读条"
    row = rows[-1]
    assert row["status"] == "未测"
    assert row["reading_cp"] is None, "空读条写入了厘泊数字（28 也算顶替）"
    assert row["promoted_at"] is None


def test_board_viscosity_tag_stays_unpassed_while_offline(client, auth_headers):
    client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={"lot_id": LOT_ID, "reading_cp": EYE_CP, "instrument_online": False},
    )
    lot = client.get(f"/api/lots/{LOT_ID}", headers=auth_headers).json()
    assert lot["viscosity_pass"] is False, "看板粘度签被涂成已通过"
    assert lot["viscosity"]["status"] == "未测"
    # 连通灯必须和粘度台同一来源：看板显示灰
    assert lot["viscometer_online"] is False
    board = client.get("/api/board", headers=auth_headers).json()
    card = next(
        c for col in board["columns"] for c in col["cards"] if c["id"] == LOT_ID
    )
    assert card["viscosity_pass"] is False
    assert card["viscometer_online"] is False


def test_recovery_promotes_only_instrument_readings(client, auth_headers):
    """心跳恢复后，影子未测按仪器读数原子升正；学徒口述作废。"""
    client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={"lot_id": LOT_ID, "reading_cp": EYE_CP, "instrument_online": False},
    )
    assert client.post(
        "/api/viscosity/heartbeat", headers=auth_headers, json={"online": True}
    ).status_code == 200

    res = client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={
            "lot_id": LOT_ID,
            "reading_cp": 30.5,
            "reading_source": "instrument",
            "operator_note": "恢复后仪器读数",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["official"] is True
    assert body["status"] == "通过"
    assert body["reading_cp"] == 30.5

    rows = _shadow()
    assert rows[-1]["promoted_at"] is not None
    assert rows[-1]["promoted_reading_cp"] == 30.5
    assert rows[-1]["reading_cp"] == 30.5

    lot = client.get(f"/api/lots/{LOT_ID}", headers=auth_headers).json()
    assert lot["viscosity_pass"] is True
    assert lot["viscometer_online"] is True
    assert lot["viscosity"]["reading_cp"] == 30.5

    import backend.sqlite_boot as boot

    official = boot._shared_db.conn.execute(
        "SELECT reading_cp FROM viscosity_readings WHERE lot_id=?", (LOT_ID,)
    ).fetchall()
    assert [r["reading_cp"] for r in official] == [30.5]
    assert EYE_CP not in [r["reading_cp"] for r in official]


def test_kettle_connectivity_lamp_uses_two_sources(client, auth_headers):
    """釜况不得放行目测：分散釜旁的连通灯与粘度台同一来源。"""
    client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={"lot_id": LOT_ID, "reading_cp": EYE_CP, "instrument_online": True},
    )
    lamp = client.get("/api/kettles/1", headers=auth_headers).json()["kettle"][
        "viscometer_online"
    ]
    desk = client.get("/api/viscosity/instrument-status", headers=auth_headers).json()[
        "instrument_online"
    ]
    assert lamp == desk is False
