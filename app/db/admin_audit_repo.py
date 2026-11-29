"""Repositori akses tabel admin_audit untuk mencatat tindakan sensitif admin."""
from __future__ import annotations

import json
import sqlite3
from typing import Any


def record_audit(
    conn: sqlite3.Connection,
    action: str,
    target: str,
    detail: dict[str, Any] | None = None,
) -> int:
    """Mencatat satu tindakan audit admin ke tabel admin_audit."""
    detail_str = json.dumps(detail or {}, ensure_ascii=False)
    sql = "INSERT INTO admin_audit (action, target, detail) VALUES (?, ?, ?)"
    cursor = conn.execute(sql, (action, target, detail_str))
    return int(cursor.lastrowid)


def list_recent_audits(
    conn: sqlite3.Connection,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Mengambil catatan audit admin terbaru."""
    sql = "SELECT id, action, target, detail, created_at FROM admin_audit ORDER BY id DESC LIMIT ?"
    rows = conn.execute(sql, (limit,)).fetchall()
    result: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        raw = item.get("detail")
        if isinstance(raw, str):
            try:
                item["detail"] = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                item["detail"] = {}
        result.append(item)
    return result
