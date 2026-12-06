"""粘度台读数：正式粘度只认仪器事务，断连只落影子空读条。

口径（甲 + 乙）：
- 仪器连通心跳是全站唯一来源（``viscometer_state``），客户端自报的
  ``instrument_online`` 一律不采信。
- 正式读数与心跳状态在同一数据库事务里判定：断连时正式粘度读数不增。
- 断连时只在 ``viscosity_shadow_readings`` 记一条“未测”，不写任何厘泊数字。
- 恢复后只收仪器读数，原子升正覆盖影子空读条；学徒口述作废。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import viscometer_state
from backend.auth_session import require_user
from backend.sqlite_boot import Database, fetch_all, fetch_one, get_database

router = APIRouter(prefix="/api/viscosity", tags=["viscosity"])

# 共享 sqlite 连接 + 并发双请求：正式读数判定与写入必须串行。
_READING_LOCK = threading.RLock()

BAND_LOW = 18.0
BAND_HIGH = 42.0


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def _serialized_txn(db: Database) -> Iterator[None]:
    """把「心跳判定 + 正式粘度写入」收进一个线程内串行的事务。

    读判定与写正式读数共用同一条 sqlite 连接，并发双请求下必须加锁，
    否则两笔目测会在判定与落库之间互相穿插。
    """
    with _READING_LOCK:
        own_txn = not db.conn.in_transaction
        if own_txn:
            db.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except Exception:
            if own_txn:
                db.conn.rollback()
            raise
        else:
            if own_txn:
                db.conn.commit()


def official_viscosity(conn, lot_id: int) -> dict[str, Any] | None:
    """正式粘度读数：只有与在线心跳同事务写入的那一笔。"""
    if not viscometer_state.instrument_online(conn):
        return None
    row = fetch_one(
        conn, "SELECT * FROM viscosity_readings WHERE lot_id=? ORDER BY id DESC LIMIT 1",
        (lot_id,),
    )
    return row


class ViscosityBody(BaseModel):
    lot_id: int
    # 目测数字可以随请求送來，但服务端只在仪器事务里采信它。
    reading_cp: float | None = Field(default=None, gt=0)
    # 旧字段保留，仅为兼容；服务端不再据此判定连通。
    instrument_online: bool = False
    eye_substitute_flag: bool = False
    reading_source: str = "eye"  # 只有 "instrument" 且心跳在线才可能升正
    operator_note: str = ""


def _status(reading_cp: float | None, official: bool) -> str:
    if not official or reading_cp is None:
        return "未测"
    return "通过" if BAND_LOW <= reading_cp <= BAND_HIGH else "未通过"


def _record_shadow(
    db: Database, lot_id: int, user: str, note: str, online: bool
) -> dict[str, Any]:
    # 不碰 db.conn.commit()：本轮请求的事务边界由 add_reading 控制。
    now = _now()
    cur = db.conn.execute(
        """
        INSERT INTO viscosity_shadow_readings(
            lot_id,status,reading_cp,instrument_online,recorded_by,operator_note,recorded_at
        ) VALUES(?,?,?,?,?,?,?)
        """,
        (lot_id, "未测", None, 1 if online else 0, user, note, now),
    )
    return {
        "official": False,
        "status": "未测",
        "reading_cp": None,
        "viscosity_pass": False,
        "shadow_id": cur.lastrowid,
        "instrument_online": online,
    }


def _promote_latest_shadow(
    db: Database, lot_id: int, reading_cp: float, by: str
) -> None:
    row = fetch_one(
        db.conn,
        """
        SELECT id FROM viscosity_shadow_readings
        WHERE lot_id=? AND promoted_at IS NULL
        ORDER BY id DESC LIMIT 1
        """,
        (lot_id,),
    )
    if not row:
        return
    now = _now()
    db.conn.execute(
        """
        UPDATE viscosity_shadow_readings
        SET status='已升正', reading_cp=?, promoted_at=?, promoted_reading_cp=?, promoted_by=?
        WHERE id=?
        """,
        (reading_cp, now, reading_cp, by, row["id"]),
    )


@router.post("/reading")
def add_reading(
    body: ViscosityBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (body.lot_id,))
    if not lot:
        raise HTTPException(status_code=404, detail="批次不存在")

    with _serialized_txn(db):
        online = viscometer_state.instrument_online(db.conn)
        trusted = (
            online
            and body.reading_source == "instrument"
            and not body.eye_substitute_flag
            and body.reading_cp is not None
        )
        if not trusted:
            # 空读条只记“未测”，绝不写 28 之类的目测数字。
            # 同一事务内不触碰 viscosity_readings / ink_lots.viscosity_pass。
            result = _record_shadow(
                db,
                body.lot_id,
                user["username"],
                body.operator_note or "粘度计未通，目测不采信",
                online,
            )
            return result

        assert body.reading_cp is not None
        now = _now()
        existing = fetch_one(
            db.conn, "SELECT * FROM viscosity_readings WHERE lot_id=?", (body.lot_id,)
        )
        if existing is None:
            db.conn.execute(
                """
                INSERT INTO viscosity_readings(
                    lot_id,reading_cp,instrument_online,eye_substitute_flag,operator_note,taken_at
                ) VALUES(?,?,?,?,?,?)
                """,
                (body.lot_id, body.reading_cp, 1, 0, body.operator_note, now),
            )
            band_ok = BAND_LOW <= body.reading_cp <= BAND_HIGH
            db.conn.execute(
                "UPDATE ink_lots SET viscosity_pass=?, updated_at=? WHERE id=?",
                (1 if band_ok else 0, now, body.lot_id),
            )
            _promote_latest_shadow(db, body.lot_id, body.reading_cp, user["username"])
            reading_cp = body.reading_cp
            official = True
            stored_pass = band_ok
        else:
            # 已有正式读数：并发第二笔不重复计，按已有那笔回报。
            reading_cp = existing["reading_cp"]
            official = False
            stored_pass = True

    return {
        "official": official,
        "status": _status(reading_cp, stored_pass),
        "reading_cp": reading_cp,
        "viscosity_pass": _status(reading_cp, stored_pass) == "通过",
        "instrument_online": True,
        "history": fetch_all(
            db.conn,
            "SELECT * FROM viscosity_readings WHERE lot_id=? ORDER BY id DESC LIMIT 5",
            (body.lot_id,),
        ),
    }


@router.get("/lot/{lot_id}")
def lot_viscosity(
    lot_id: int,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    return {
        "instrument_online": viscometer_state.instrument_online(db.conn),
        "readings": fetch_all(
            db.conn,
            "SELECT * FROM viscosity_readings WHERE lot_id=? ORDER BY id",
            (lot_id,),
        ),
        "shadow": fetch_all(
            db.conn,
            "SELECT * FROM viscosity_shadow_readings WHERE lot_id=? ORDER BY id",
            (lot_id,),
        ),
    }


class InstrumentBody(BaseModel):
    online: bool


@router.post("/heartbeat")
def heartbeat(
    body: InstrumentBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """仪器连通心跳：看板粘度签、分散釜连通灯、调度队列都读这一份。"""
    state = viscometer_state.set_state(db.conn, body.online, user["username"])
    db.conn.commit()
    return {"instrument_online": state["online"], "eye_allowed": state["online"]}


@router.get("/instrument-status")
def instrument_status(
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    state = viscometer_state.state_from_conn(db.conn)
    return {
        "instrument_online": state["online"],
        "eye_allowed": state["online"],
        "heartbeat_at": state["heartbeat_at"],
        "updated_by": state["updated_by"],
    }


# 兼容旧客户端：POST 也写同一份心跳来源。
@router.post("/instrument-status")
def instrument_status_set(
    body: InstrumentBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    return heartbeat(body, user, db)
