"""并发双请求脚本：同一缸同时送两笔目测厘泊（学徒二人）。

用法（独立进程压测）：
    python race_ig_f05_eye_duel.py --base http://127.0.0.1:13511 --token <TOKEN>

也可被 pytest 导入：fire(client, headers, lot_id=..., reading_cp=...) 同时发两笔。
"""

from __future__ import annotations

import argparse
import json
import threading
import urllib.request


def _post(url: str, token: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req) as res:
        return json.loads(res.read().decode())


def fire(
    client,
    headers: dict,
    lot_id: int,
    reading_cp: float,
    reading_source: str = "eye",
    operator_note: str = "学徒目测",
) -> list[dict]:
    """两笔请求同闸启跑，返回两边的 JSON 响应。"""
    results: list[dict | None] = [None, None]
    barrier = threading.Barrier(2)

    def send(idx: int) -> None:
        payload = {
            "lot_id": lot_id,
            "reading_cp": reading_cp,
            "instrument_online": True,
            "eye_substitute_flag": reading_source == "eye",
            "reading_source": reading_source,
            "operator_note": f"{operator_note}#{idx + 1}",
        }
        try:
            barrier.wait(timeout=10)
            res = client.post("/api/viscosity/reading", json=payload, headers=headers)
            results[idx] = res.json()
        except Exception as exc:  # pragma: no cover - 由断言兜底
            results[idx] = {"error": str(exc)}

    threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [r for r in results if r is not None]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:13511")
    parser.add_argument("--token", required=True)
    parser.add_argument("--lot-id", type=int, default=1)
    parser.add_argument("--reading-cp", type=float, default=28.0)
    args = parser.parse_args()

    url = f"{args.base}/api/viscosity/reading"
    results: list[dict | None] = [None, None]
    barrier = threading.Barrier(2)

    def send(idx: int) -> None:
        payload = {
            "lot_id": args.lot_id,
            "reading_cp": args.reading_cp,
            "instrument_online": True,
            "eye_substitute_flag": True,
            "reading_source": "eye",
            "operator_note": f"学徒目测#{idx + 1}",
        }
        barrier.wait()
        results[idx] = _post(url, args.token, payload)

    threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for idx, result in enumerate(results, start=1):
        print(f"client{idx}: {json.dumps(result, ensure_ascii=False)}")

    official = [r for r in results if r and r.get("official")]
    if official:
        raise SystemExit(f"FAIL: 并发目测值进入了正式粘度栏 ({len(official)} 笔)")
    print("OK: 并发目测只落影子空读条")


if __name__ == "__main__":
    main()
