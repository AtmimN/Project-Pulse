"""Pengujian beranda baru dan fitur prefill /chat?q= (M8)."""
from __future__ import annotations

import html as html_lib
from pathlib import Path
from flask.testing import FlaskClient

from app.db import connection, job_runs_repo, repos_repo
from app.scraper import github_client, repo_metrics
from app.services import chat_service, health_service
from app.web import create_app


def test_home_excludes_forbidden_texts_and_reuses_shared_styles(client: FlaskClient) -> None:
    """1 & 7. Beranda bebas teks terlarang dan mewarisi navigasi, font, serta warna aksi bersama."""
    res = client.get("/")
    assert res.status_code == 200
    body = res.get_data(as_text=True)

    for forbidden in ("Milestone", "Target:", "SQLite WAL", "Incremental Scraper", "Model A"):
        assert forbidden not in body

    assert "Cek kesehatan proyek perangkat lunak, dari rencana sampai suasana tim" in body
    assert 'class="navbar"' in body
    assert "css/style.css" in body

    # Pemeriksaan template index.html tidak menimpa navigasi atau warna aksi tersendiri
    tpl = Path("app/web/templates/index.html").read_text(encoding="utf-8")
    assert ".navbar" not in tpl
    assert "--primary-color" not in tpl


def test_home_empty_db_and_health_failure_graceful(tmp_path: Path, monkeypatch) -> None:
    """2. Beranda tampil aman dengan papan kosong saat DB kosong maupun saat health_service gagal."""
    db_file = tmp_path / "m8_home_empty.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": db_file})
    client = app.test_client()

    res_empty = client.get("/")
    assert res_empty.status_code == 200
    assert "Belum ada repositori yang dipantau. Admin dapat menambahkannya di halaman Admin." in res_empty.get_data(as_text=True)
    assert "Belum pernah diperbarui" in res_empty.get_data(as_text=True)

    def _fail_health(*args, **kwargs):
        raise RuntimeError("Simulasi kegagalan layanan kesehatan")

    monkeypatch.setattr(health_service, "list_summaries", _fail_health)
    res_err = client.get("/")
    assert res_err.status_code == 200
    assert "Belum ada repositori yang dipantau." in res_err.get_data(as_text=True)
    assert "Mulai dari mana?" in res_err.get_data(as_text=True)


def test_home_board_max_six_rows_and_status_labels(tmp_path: Path) -> None:
    """3. Papan menampilkan lampu + label teks + alasan, maks 6 baris, dan 'Lihat semua kondisi' jika > 6."""
    db_file = tmp_path / "m8_home_board.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": db_file})
    client = app.test_client()

    with connection.transaction(db_file) as conn:
        for i in range(1, 8):
            repos_repo.add_repo(conn, f"org/repo-{i}", kind="monitor", active=1)
        jid = job_runs_repo.start_job(conn, "scrape_cycle", "manual", started_at="2026-11-26T00:00:00+00:00")
        job_runs_repo.finish_job(conn, jid, "berhasil", finished_at="2026-11-26T00:05:00+00:00")

    res = client.get("/")
    assert res.status_code == 200
    body = res.get_data(as_text=True)

    assert "org/repo-1" in body
    assert "org/repo-6" in body
    assert "org/repo-7" not in body
    assert "Lihat semua kondisi" in body
    assert "Data belum cukup" in body
    assert "Belum pernah diperbarui" not in body


def test_home_does_not_call_github_or_git(tmp_path: Path, monkeypatch) -> None:
    """4. Beranda tidak pernah memanggil GitHub API maupun subprocess git."""
    db_file = tmp_path / "m8_home_offline.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": db_file})
    client = app.test_client()

    with connection.transaction(db_file) as conn:
        repos_repo.add_repo(conn, "org/offline-repo", kind="monitor", active=1)

    def _forbid(*args, **kwargs):
        raise AssertionError("Beranda dilarang memanggil GitHub atau git!")

    monkeypatch.setattr(github_client.GitHubClient, "get_repo", _forbid)
    monkeypatch.setattr(repo_metrics.GitRunner, "run", _forbid)

    res = client.get("/")
    assert res.status_code == 200


def test_chat_prefill_query_truncation_xss_and_no_autosend(client: FlaskClient) -> None:
    """5. GET /chat?q=... mengisi kolom input, potong 500 char, escape <script>, tidak auto-submit."""
    # Panjang > 500 karakter dipotong
    long_q = "a" * 600
    res_long = client.get(f"/chat?q={long_q}")
    assert res_long.status_code == 200
    body_long = res_long.get_data(as_text=True)
    assert f'value="{"a" * 500}"' in body_long
    assert "a" * 501 not in body_long

    # XSS <script> di-escape pada nilai input dan tidak dijalankan
    res_xss = client.get("/chat?q=<script>alert(1)</script>")
    assert res_xss.status_code == 200
    body_xss = res_xss.get_data(as_text=True)
    assert "<script>alert(1)</script>" not in body_xss
    assert html_lib.escape("<script>alert(1)</script>") in body_xss

    # Tidak menggunakan innerHTML dan tidak mengirim otomatis (conversation_logs tetap kosong)
    assert "innerHTML" not in body_xss
    res_plain = client.get("/chat?q=Halo")
    assert res_plain.status_code == 200
    with connection.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM conversation_logs WHERE message = 'Halo'").fetchone()[0] == 0


def test_home_example_questions_match_non_fallback_intents() -> None:
    """6. Tiga pertanyaan contoh di beranda harus menghasilkan intent selain Fallback pada PM-Bot."""
    examples = [
        "Apa bedanya Agile dan Waterfall?",
        "Apa saja fase proyek?",
        "Apa itu risk register?",
    ]
    for q in examples:
        res = chat_service.process_chat(q, session_id="test_m8_examples")
        assert res["intent"] != "Fallback", f"Pertanyaan '{q}' jatuh ke Fallback!"
