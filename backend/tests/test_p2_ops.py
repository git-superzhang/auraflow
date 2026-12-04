"""P2：备份恢复演练、保留策略与运维告警回归。

所有备份/恢复路径均位于 tmp_path；禁止把恢复目标指向 backend/data。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db import repo
from app.services import monitor

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup.py"
REVISION = "p90a2b3c4d5e6"


def _load_backup_module():
    spec = importlib.util.spec_from_file_location("auraflow_backup", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


backup = _load_backup_module()


def _make_backup(tmp_path: Path, artifact_payload: bytes = b"artifact") -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "source.db"
    artifact_path = tmp_path / "data" / "artifacts" / "run-1" / "a.bin"
    artifact_path.parent.mkdir(parents=True)
    artifact_path.write_bytes(artifact_payload)

    with sqlite3.connect(db_path) as con:
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT)")
        con.execute("CREATE TABLE runs (id TEXT PRIMARY KEY)")
        con.execute(
            "CREATE TABLE artifacts ("
            "id TEXT PRIMARY KEY, storage_path TEXT, content_hash TEXT)"
        )
        con.execute("CREATE TABLE alembic_version (version_num TEXT)")
        con.execute("INSERT INTO alembic_version VALUES (?)", (REVISION,))
        con.execute("INSERT INTO tasks VALUES ('task-1', 'completed')")
        con.execute("INSERT INTO runs VALUES ('run-1')")
        con.execute(
            "INSERT INTO artifacts VALUES (?, ?, ?)",
            ("artifact-1", str(artifact_path), backup._sha256(artifact_path)),
        )
        con.commit()

    data_dir = tmp_path / "data"
    (data_dir / "vector").mkdir(parents=True)
    (data_dir / "vector" / "samples.json").write_text("[]", encoding="utf-8")
    (data_dir / "uploads").mkdir()
    (data_dir / "uploads" / "source.pdf").write_bytes(b"upload")
    (data_dir / "archives").mkdir()
    (data_dir / "archives" / "page.html").write_text("<html/>", encoding="utf-8")

    output = tmp_path / "backups"
    output.mkdir()
    return backup.create_backup(db_path, output, data_dir, keep=7)


def _manifest_entries(target: Path) -> list[dict]:
    return json.loads((target / "manifest.json").read_text(encoding="utf-8"))["files"]


def _rewrite_manifest_hash(target: Path, relative: str) -> None:
    manifest_path = target / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        if entry["path"] == relative:
            path = target / relative
            entry["size"] = path.stat().st_size
            entry["sha256"] = backup._sha256(path)
            break
    else:
        raise AssertionError(f"manifest 缺少 {relative}")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_backup_creates_consistent_copy_and_preserves_files(tmp_path: Path) -> None:
    target = _make_backup(tmp_path)

    with sqlite3.connect(target / "auraflow.db") as con:
        assert con.execute("SELECT id, status FROM tasks").fetchone() == (
            "task-1",
            "completed",
        )
    assert (target / "vector" / "samples.json").is_file()
    assert (target / "artifacts" / "run-1" / "a.bin").read_bytes() == b"artifact"
    assert (target / "uploads" / "source.pdf").read_bytes() == b"upload"
    assert (target / "archives" / "page.html").is_file()

    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["alembic_revision"] == REVISION
    paths = {item["path"] for item in manifest["files"]}
    assert {
        "auraflow.db",
        "vector/samples.json",
        "artifacts/run-1/a.bin",
        "uploads/source.pdf",
        "archives/page.html",
    } <= paths
    assert backup.verify_backup(target)["files_verified"] == len(paths)


def test_restore_to_temporary_directory_checks_db_tables_and_artifacts(
    tmp_path: Path,
) -> None:
    target = _make_backup(tmp_path)
    result = backup.restore_and_verify(target, expected_revision=REVISION)

    assert result["sqlite_integrity"] == "ok"
    assert result["alembic_revision"] == REVISION
    assert result["table_counts"]["tasks"] == 1
    assert result["task_rows"] == [{"id": "task-1", "status": "completed"}]
    assert result["artifacts_checked"] == 1
    assert result["files_verified"] == len(_manifest_entries(target))
    assert result["restore_dir_retained"] is False
    assert not Path(result["restore_dir"]).exists()
    assert result["service_startup"] == "not_executed"
    assert result["login"] == "not_executed"
    assert result["http_task_query"] == "not_executed"
    assert result["artifact_download_api"] == "not_executed"

    retained = tmp_path / "restored"
    retained_result = backup.restore_and_verify(
        target, restore_dir=retained, expected_revision=REVISION
    )
    assert retained_result["restore_dir_retained"] is True
    assert (retained / "auraflow.db").is_file()
    assert (retained / "artifacts" / "run-1" / "a.bin").is_file()


def test_real_alembic_head_backup_restores_without_migration(
    tmp_path: Path,
) -> None:
    """从空临时库升级到 head，备份后恢复；不执行降级或改写生产库。"""
    db_path = tmp_path / "migrated.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    upgraded = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
        cwd=SCRIPT.parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert upgraded.returncode == 0, upgraded.stderr

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    output = tmp_path / "backups"
    target = backup.create_backup(db_path, output, data_dir, keep=1)
    result = backup.restore_and_verify(target)

    assert result["alembic_revision"] == result["alembic_head"]
    assert result["alembic_revision"] == backup.get_alembic_head()
    assert result["sqlite_integrity"] == "ok"
    assert result["table_counts"]["tasks"] == 0


def test_restore_refuses_production_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _make_backup(tmp_path)
    protected = tmp_path / "production-data"
    protected.mkdir()
    monkeypatch.setattr(backup, "PROTECTED_DATA_DIR", protected.resolve())

    with pytest.raises(backup.BackupVerificationError, match="生产数据目录"):
        backup.restore_backup(target, protected / "restore")
    assert not (protected / "restore").exists()


def test_every_manifest_listed_file_tamper_fails(tmp_path: Path) -> None:
    target = _make_backup(tmp_path)
    entries = _manifest_entries(target)
    assert entries

    for index, entry in enumerate(entries):
        corrupted = tmp_path / f"corrupt-{index}"
        shutil.copytree(target, corrupted)
        relative = entry["path"]
        with (corrupted / relative).open("ab") as handle:
            handle.write(b"\n tampered")
        with pytest.raises(backup.BackupVerificationError, match="SHA-256|大小"):
            backup.verify_backup(corrupted)


def test_unlisted_file_is_rejected(tmp_path: Path) -> None:
    target = _make_backup(tmp_path)
    (target / "unexpected.bin").write_bytes(b"unexpected")
    with pytest.raises(backup.BackupVerificationError, match="未登记文件"):
        backup.verify_backup(target)


def test_artifact_hash_checked_against_database_even_if_manifest_rehashed(
    tmp_path: Path,
) -> None:
    target = _make_backup(tmp_path)
    artifact = target / "artifacts" / "run-1" / "a.bin"
    artifact.write_bytes(b"tampered artifact")
    _rewrite_manifest_hash(target, "artifacts/run-1/a.bin")

    with pytest.raises(backup.BackupVerificationError, match="Artifact 内容哈希不一致"):
        backup.verify_backup(target)


def test_sqlite_integrity_and_alembic_version_failures_are_explicit(
    tmp_path: Path,
) -> None:
    target = _make_backup(tmp_path / "corrupt")
    db_path = target / "auraflow.db"
    db_path.write_bytes(b"not a sqlite database")
    _rewrite_manifest_hash(target, "auraflow.db")
    with pytest.raises(backup.BackupVerificationError, match="SQLite"):
        backup.verify_backup(target)

    healthy = _make_backup(tmp_path / "healthy")
    with pytest.raises(backup.BackupVerificationError, match="Alembic 版本不一致"):
        backup.verify_backup(healthy, expected_revision="different-revision")


def test_retention_only_removes_old_backup_directories(tmp_path: Path) -> None:
    output = tmp_path / "backups"
    output.mkdir()
    names = [f"backup-2026010{i}T000000Z" for i in range(1, 6)]
    for name in names:
        (output / name).mkdir()
    (output / "manual-keep").mkdir()
    (output / "backup-notes.txt").write_text("keep", encoding="utf-8")

    removed = backup.prune_backups(output, keep=2)

    assert {path.name for path in removed} == set(names[:3])
    assert {path.name for path in output.iterdir()} == {
        names[3],
        names[4],
        "manual-keep",
        "backup-notes.txt",
    }
    with pytest.raises(ValueError, match="keep"):
        backup.prune_backups(output, keep=0)


def test_restore_cli_is_executable_and_does_not_claim_service_startup(
    tmp_path: Path,
) -> None:
    target = _make_backup(tmp_path)
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--restore-verify",
            str(target),
            "--expected-revision",
            REVISION,
        ],
        cwd=SCRIPT.parents[1],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["sqlite_integrity"] == "ok"
    assert result["artifacts_checked"] == 1
    assert result["service_startup"] == "not_executed"
    assert "服务启动、登录、HTTP 任务查询和 Artifact 下载尚未执行" in completed.stderr


def test_stale_lease_and_backup_age_threshold_alerts() -> None:
    fresh = monitor.evaluate_alerts(
        [], 1, {}, stale_leases=0, backup_age_hours=48.0, backup_max_age_hours=48.0
    )
    assert not {a.code for a in fresh} & {"stale_lease", "backup_stale"}

    alerts = monitor.evaluate_alerts(
        [], 1, {}, stale_leases=2, backup_age_hours=48.1, backup_max_age_hours=48.0
    )
    by_code = {alert.code: alert for alert in alerts}
    assert by_code["stale_lease"].level == "error"
    assert "2 个任务" in by_code["stale_lease"].message
    assert by_code["backup_stale"].level == "warning"

    missing = monitor.evaluate_alerts([], 1, {}, backup_age_hours=None)
    assert any(alert.code == "backup_missing" for alert in missing)


def test_latest_backup_age_uses_manifest_mtime(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups" / "backup-1"
    backup_dir.mkdir(parents=True)
    manifest = backup_dir / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    old_time = time.time() - 25 * 3600
    os.utime(manifest, (old_time, old_time))

    age = monitor._latest_backup_age_hours(backup_dir)
    assert age is not None and 24.9 <= age <= 25.1
    assert monitor._latest_backup_age_hours(tmp_path / "missing") is None


def test_fetch_overview_queries_real_stale_lease_and_task_id(
    temp_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = monitor.get_config()
    monkeypatch.setitem(cfg._overrides, "backup.dir", str(tmp_path / "no-backups"))

    async def seed_and_fetch():
        stale = await repo.create_task(
            idempotency_key="stale-task",
            task_type="test",
            agent_id="agent",
            input_data={},
            status="running",
        )
        active = await repo.create_task(
            idempotency_key="active-task",
            task_type="test",
            agent_id="agent",
            input_data={},
            status="running",
        )
        await repo.update_task(stale.id, lease_expires_at="2000-01-01T00:00:00Z")
        await repo.update_task(active.id, lease_expires_at="2999-01-01T00:00:00Z")
        overview = await monitor.fetch_monitor_overview([], {})
        return overview, stale.id, active.id

    overview, stale_id, active_id = asyncio.run(seed_and_fetch())
    assert {task["task_id"] for task in overview["running_tasks"]} == {
        stale_id,
        active_id,
    }
    assert len(overview["running_tasks"]) == 2
    alert_codes = {alert["code"] for alert in overview["alerts"]}
    assert "stale_lease" in alert_codes
    stale_alert = next(a for a in overview["alerts"] if a["code"] == "stale_lease")
    assert "1 个任务" in stale_alert["message"]
    assert "storage" in overview
    assert overview["storage"]["database"]["db_bytes"] > 0


def test_storage_snapshot_uses_real_disk_usage_and_file_sizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "auraflow.db"
    db_path.write_bytes(b"x" * 4096)
    wal_path = tmp_path / "auraflow.db-wal"
    wal_path.write_bytes(b"y" * 8192)

    disk, database = monitor._storage_snapshot(db_path)
    assert disk["path"] == str(tmp_path.resolve())
    assert disk["total_bytes"] > 0
    assert disk["free_bytes"] >= 0
    assert database["db_bytes"] == 4096
    assert database["wal_bytes"] == 8192

    usage_calls: list[Path] = []

    def fake_disk_usage(path):
        usage_calls.append(Path(path))
        return SimpleNamespace(total=1000, used=950, free=50)

    monkeypatch.setattr(monitor.shutil, "disk_usage", fake_disk_usage)
    disk, database = monitor._storage_snapshot(db_path)
    assert usage_calls == [tmp_path.resolve()]
    assert disk["total_bytes"] == 1000
    assert disk["free_bytes"] == 50
    assert disk["free_percent"] == 5.0
    alerts = monitor.evaluate_alerts(
        [],
        1,
        {},
        disk=disk,
        database=database,
        disk_min_free_percent=10.0,
        wal_max_bytes=4096,
        db_max_bytes=1024,
    )
    codes = {alert.code for alert in alerts}
    assert {"disk_space_low", "sqlite_wal_large", "sqlite_db_large"} <= codes


def test_vector_writeback_failure_keeps_existing_warning_event(caplog) -> None:
    """向量 JSON/索引写失败已有结构化日志；此处防止静默吞掉。"""
    from app.infra.vector_layer import VectorLayer

    layer = VectorLayer.__new__(VectorLayer)
    layer.store = SimpleNamespace(
        get_task=lambda _task: SimpleNamespace(enabled=True, tenant="test"),
        is_tombstoned=lambda _hash: False,
        get_by_hash=lambda *_args, **_kwargs: None,
    )
    layer._classify = lambda *_args: ("general_chat", "auto", False)

    async def fail_embed(_text: str):
        raise OSError("disk full")

    layer.embed_for_index = fail_embed
    caplog.set_level(logging.WARNING, logger="app.infra.vector_layer")
    monitor._reset_vector_write_failures()

    asyncio.run(
        layer.maybe_writeback(
            "state", {"confidence": 0.0}, None, "general_chat", tenant="test"
        )
    )
    assert any(
        getattr(record, "event", None) == "vector_writeback_failed"
        for record in caplog.records
    )
    assert monitor._vector_write_failure_count() == 1
    alerts = monitor.evaluate_alerts(
        [], 1, {}, vector_write_failures=monitor._vector_write_failure_count()
    )
    assert any(alert.code == "vector_writeback_failed" for alert in alerts)
    monitor._reset_vector_write_failures()
