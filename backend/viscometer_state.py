"""粘度计连通心跳：全站唯一来源。

看板粘度签、分散釜旁连通灯、调度队列与粘度台都必须读这一份状态，
不得由客户端在读数请求里自报 ``instrument_online``。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.sqlite_boot import fetch_one

OFFLINE = 0
ONLINE = 1


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def state_from_conn(conn: sqlite3.Connection) -> dict[str, Any]:
    row = fetch_one(conn, "SELECT * FROM viscometer_state WHERE id=1")
    if not row:
        return {
            "online": False,
            "heartbeat_at": None,
            "updated_by": None,
            "updated_at": None,
        }
    return {
        "online": bool(row["online"]),
        "heartbeat_at": row["heartbeat_at"],
        "updated_by": row["updated_by"],
        "updated_at": row["updated_at"],
    }


def instrument_online(conn: sqlite3.Connection) -> bool:
    return bool(state_from_conn(conn)["online"])


def set_state(
    conn: sqlite3.Connection,
    online: bool,
    actor: str | None = None,
    heartbeat_at: str | None = None,
) -> dict[str, Any]:
    """写心跳；调用方须把它与正式读数放进同一事务。"""
    now = _now()
    conn.execute(
        """
        INSERT INTO viscometer_state(id,online,heartbeat_at,updated_by,updated_at)
        VALUES(1,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            online=excluded.online,
            heartbeat_at=excluded.heartbeat_at,
            updated_by=excluded.updated_by,
            updated_at=excluded.updated_at
        """,
        (1 if online else 0, heartbeat_at or now, actor, now),
    )
    return state_from_conn(conn)
