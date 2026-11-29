"""Layanan admin untuk penghapusan permanen repositori pantau beserta audit."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.db import admin_audit_repo, connection, job_runs_repo, repos_repo

logger = logging.getLogger(__name__)


class RepoDeleteError(Exception):
    """Pengecualian bisnis saat validasi penghapusan repositori gagal."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _validate_deletable_repo(conn: Any, repo_id: int) -> dict[str, Any]:
    """Memeriksa apakah repositori ada, bertipe monitor, nonaktif, dan tidak sedang scraping."""
    repo = repos_repo.get_by_id(conn, repo_id)
    if not repo:
        raise RepoDeleteError("Repositori tidak ditemukan.", status_code=404)
    if repo["kind"] != "monitor":
        raise RepoDeleteError("Repositori latih tidak dapat dihapus lewat web.", status_code=409)
    if int(repo["active"]) != 0:
        raise RepoDeleteError("Nonaktifkan repositori terlebih dahulu sebelum menghapus permanen.", status_code=409)
    if job_runs_repo.get_active_fresh_run(conn):
        raise RepoDeleteError("Tunggu scraping selesai sebelum menghapus repositori.", status_code=409)
    return repo


def count_repo_data(repo_id: int, db_path: str | Path | None = None) -> dict[str, int]:
    """Menghitung jumlah data terkait sebuah repositori yang akan ikut terhapus."""
    with connection.transaction(db_path) as conn:
        repo = repos_repo.get_by_id(conn, repo_id)
        if not repo:
            raise RepoDeleteError("Repositori tidak ditemukan.", status_code=404)
        return repos_repo.count_repo_related_data(conn, repo_id)


def get_repo_delete_preview(repo_id: int, db_path: str | Path | None = None) -> dict[str, Any]:
    """Mengambil detail repositori dan hitungan data untuk halaman konfirmasi hapus."""
    with connection.transaction(db_path) as conn:
        repo = _validate_deletable_repo(conn, repo_id)
        counts = repos_repo.count_repo_related_data(conn, repo_id)
    return {"repo": repo, "counts": counts}


def delete_monitor_repo(
    repo_id: int,
    confirm_text: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Menghapus permanen repositori pantau nonaktif dan seluruh turunannya dalam satu transaksi."""
    with connection.transaction(db_path) as conn:
        repo = _validate_deletable_repo(conn, repo_id)
        if confirm_text.strip() != repo["full_name"]:
            raise RepoDeleteError("Konfirmasi nama repositori tidak cocok.", status_code=400)

        counts = repos_repo.count_repo_related_data(conn, repo_id)
        repos_repo.delete_repo_cascade(conn, repo_id)
        admin_audit_repo.record_audit(conn, "delete_monitor_repo", repo["full_name"], counts)
        logger.info("Admin menghapus permanen repositori %s: %s", repo["full_name"], counts)

    return {"full_name": repo["full_name"], "counts": counts}
