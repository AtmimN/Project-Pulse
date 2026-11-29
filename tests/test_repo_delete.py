"""Pengujian fitur hapus permanen repositori pantau, transaksi atomik, dan audit (M8)."""
from __future__ import annotations

import json
from pathlib import Path
import pytest
from flask.testing import FlaskClient

from app.db import (
    admin_audit_repo,
    alerts_repo,
    comments_repo,
    connection,
    daily_stats_repo,
    job_runs_repo,
    repos_repo,
    snapshots_repo,
    subscribers_repo,
)
from app.services import repo_admin_service
from app.web import create_app


def _login_admin(client: FlaskClient) -> str:
    """Helper login sesi admin dan mengembalikan token CSRF valid."""
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["csrf_token"] = "valid_csrf_m8"
    return "valid_csrf_m8"


def _seed_full_repo_data(db_path: Path, full_name: str = "org/target-repo", active: int = 0) -> int:
    """Menyisipkan satu repositori beserta data terkait di semua tabel anak."""
    with connection.transaction(db_path) as conn:
        rid = repos_repo.add_repo(conn, full_name, kind="monitor", active=active)
        comments_repo.save_comment(
            conn, rid, "issue_comment", 90001, 1, 0, ["bug"], "Need fix soon", "2026-01-10T10:00:00Z", -0.4, "negatif"
        )
        daily_stats_repo.upsert_daily_stats(conn, rid, "2026-01-10", 1, 0, 0, 1)
        snapshots_repo.save_snapshot(conn, rid, "now", 5, 20, 12.5, "2025-06-01", None, None, None)
        aid = alerts_repo.add_alert(
            conn, rid, "lonjakan_negatif", "sedang", {"pct": 0.5}, "2026-01-10", f"lonjakan:{rid}:2026-01-10"
        )
        subscribers_repo.add_or_update_subscriber(conn, 111222)
        subscribers_repo.add_to_watchlist(conn, 111222, rid)
        if aid:
            conn.execute(
                "INSERT INTO alert_deliveries (alert_id, chat_id, status) VALUES (?, ?, 'terkirim')",
                (aid, 111222),
            )
    return rid


def test_delete_route_auth_and_csrf(client: FlaskClient) -> None:
    """9. Rute hapus tanpa login dialihkan ke login; POST tanpa token CSRF ditolak."""
    res_get = client.get("/admin/repositori/1/hapus")
    assert res_get.status_code == 302
    assert "/admin/login" in res_get.headers.get("Location", "")

    _login_admin(client)
    res_post = client.post("/admin/repositori/1/hapus", data={"confirm_name": "a/b", "csrf_token": "salah"})
    assert res_post.status_code == 302  # ditolak oleh middleware CSRF


def test_delete_confirm_wrong_and_success(tmp_path: Path) -> None:
    """1. Konfirmasi salah -> 400 data utuh; konfirmasi benar -> semua data & baris repos terhapus."""
    db_file = tmp_path / "m8_del1.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": db_file, "WTF_CSRF_ENABLED": False})
    client = app.test_client()
    csrf = _login_admin(client)

    rid = _seed_full_repo_data(db_file, "org/target-repo", active=0)

    # Konfirmasi salah -> 400
    res_bad = client.post(
        f"/admin/repositori/{rid}/hapus",
        data={"confirm_name": "org/salah", "csrf_token": csrf},
    )
    assert res_bad.status_code == 400
    with connection.transaction(db_file) as conn:
        assert repos_repo.get_by_id(conn, rid) is not None
        assert comments_repo.count_comments(conn, rid) == 1

    # Konfirmasi benar -> redirect sukses & semua tabel bersih
    res_ok = client.post(
        f"/admin/repositori/{rid}/hapus",
        data={"confirm_name": "org/target-repo", "csrf_token": csrf},
        follow_redirects=True,
    )
    assert res_ok.status_code == 200
    html = res_ok.get_data(as_text=True)
    assert "dihapus beserta 1 komentar dan 1 hari ringkasan" in html

    with connection.transaction(db_file) as conn:
        assert repos_repo.get_by_id(conn, rid) is None
        assert comments_repo.count_comments(conn, rid) == 0
        assert conn.execute("SELECT COUNT(*) FROM daily_stats WHERE repo_id = ?", (rid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM repo_snapshots WHERE repo_id = ?", (rid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM alerts WHERE repo_id = ?", (rid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM watchlist WHERE repo_id = ?", (rid,)).fetchone()[0] == 0

    # 8. /api/health?repo= untuk repositori terhapus -> 404 repositori_tidak_ditemukan
    res_health = client.get("/api/health?repo=org/target-repo")
    assert res_health.status_code == 404
    assert res_health.get_json()["error"] == "repositori_tidak_ditemukan"


def test_delete_active_training_missing_and_running_job(tmp_path: Path) -> None:
    """2 & 3. Repositori aktif -> 409; latih -> 409; tidak ada -> 404; job berjalan segar -> 409."""
    db_file = tmp_path / "m8_del2.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": db_file})
    client = app.test_client()
    csrf = _login_admin(client)

    with connection.transaction(db_file) as conn:
        rid_active = repos_repo.add_repo(conn, "org/active", kind="monitor", active=1)
        rid_train = repos_repo.add_repo(conn, "org/train", kind="training", active=0)
        rid_inact = repos_repo.add_repo(conn, "org/inact", kind="monitor", active=0)

    # Aktif -> 409
    assert client.post(f"/admin/repositori/{rid_active}/hapus", data={"confirm_name": "org/active", "csrf_token": csrf}).status_code == 409
    # Latih -> 409
    assert client.post(f"/admin/repositori/{rid_train}/hapus", data={"confirm_name": "org/train", "csrf_token": csrf}).status_code == 409
    # Tidak ada -> 404
    assert client.post("/admin/repositori/9999/hapus", data={"confirm_name": "org/none", "csrf_token": csrf}).status_code == 404

    # Job berjalan segar -> 409 "Tunggu scraping selesai"
    with connection.transaction(db_file) as conn:
        job_runs_repo.start_job(conn, "scrape", "manual")
    res_job = client.post(f"/admin/repositori/{rid_inact}/hapus", data={"confirm_name": "org/inact", "csrf_token": csrf})
    assert res_job.status_code == 409
    assert "Tunggu scraping selesai" in res_job.get_data(as_text=True)


def test_delete_atomic_transaction_rollback(tmp_path: Path, monkeypatch) -> None:
    """4. Transaksi atomik: bila record_audit gagal setelah delete, seluruh penghapusan di-rollback."""
    db_file = tmp_path / "m8_atomic.db"
    connection.init_db(db_file)
    rid = _seed_full_repo_data(db_file, "org/atomic-repo", active=0)

    def _boom(*args, **kwargs):
        raise RuntimeError("Kegagalan audit yang disuntikkan")

    monkeypatch.setattr(admin_audit_repo, "record_audit", _boom)

    with pytest.raises(RuntimeError):
        repo_admin_service.delete_monitor_repo(rid, "org/atomic-repo", db_path=db_file)

    with connection.transaction(db_file) as conn:
        assert repos_repo.get_by_id(conn, rid) is not None
        assert comments_repo.count_comments(conn, rid) == 1
        assert conn.execute("SELECT COUNT(*) FROM watchlist WHERE repo_id = ?", (rid,)).fetchone()[0] == 1


def test_delete_preserves_other_repos_and_writes_audit(tmp_path: Path) -> None:
    """5 & 6. Watchlist repo lain utuh; catatan admin_audit tertulis dan tampil maksimal 20 terbaru."""
    db_file = tmp_path / "m8_audit.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": db_file})
    client = app.test_client()
    csrf = _login_admin(client)

    rid_del = _seed_full_repo_data(db_file, "org/del-repo", active=0)
    with connection.transaction(db_file) as conn:
        rid_keep = repos_repo.add_repo(conn, "org/keep-repo", kind="monitor", active=1)
        subscribers_repo.add_to_watchlist(conn, 111222, rid_keep)
        for i in range(22):
            admin_audit_repo.record_audit(conn, "dummy_action", f"org/dummy-{i}", {})

    client.post(f"/admin/repositori/{rid_del}/hapus", data={"confirm_name": "org/del-repo", "csrf_token": csrf})

    with connection.transaction(db_file) as conn:
        assert [r["id"] for r in subscribers_repo.get_watchlist(conn, 111222)] == [rid_keep]
        audits = admin_audit_repo.list_recent_audits(conn, limit=20)
        assert len(audits) == 20
        assert audits[0]["action"] == "delete_monitor_repo"
        assert audits[0]["target"] == "org/del-repo"

    res_list = client.get("/admin/repositori")
    assert res_list.status_code == 200
    assert "Catatan Audit Admin" in res_list.get_data(as_text=True)
    assert "org/del-repo" in res_list.get_data(as_text=True)


def test_deleted_initial_repos_do_not_reappear_on_restart(tmp_path: Path) -> None:
    """7. Setelah semua repositori dihapus dan aplikasi dimulai ulang, repositori awal tidak muncul lagi."""
    db_file = tmp_path / "m8_seed.db"
    seed_json = tmp_path / "monitor_repos.json"
    seed_json.write_text(json.dumps({"repos": [{"full_name": "org/initial-1"}]}), encoding="utf-8")

    connection.init_db(db_file)
    with connection.transaction(db_file) as conn:
        loaded = repos_repo.ensure_monitor_repos_loaded(conn, json_path=seed_json)
        assert len(loaded) == 1
        rid = loaded[0]["id"]
        repos_repo.set_active(conn, rid, 0)

    repo_admin_service.delete_monitor_repo(rid, "org/initial-1", db_path=db_file)

    # Simulasi restart aplikasi & pemanggilan ulang pemuatan awal
    create_app({"TESTING": True, "DATABASE_PATH": db_file})
    with connection.transaction(db_file) as conn:
        reloaded = repos_repo.ensure_monitor_repos_loaded(conn, json_path=seed_json)
        assert reloaded == []
        assert repos_repo.list_repos(conn, kind="monitor") == []
