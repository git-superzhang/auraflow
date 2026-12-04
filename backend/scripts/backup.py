#!/usr/bin/env python3
"""AuraFlow 在线备份（P2-4）。

使用 SQLite Online Backup API，避免在 WAL 模式下直接复制主库。
备份内容：数据库、data/vector、data/artifacts 与 manifest（SHA-256 / 大小 / 迁移版本）。

用法（在 backend/ 目录执行）：
    python scripts/backup.py --keep 7
    python scripts/backup.py --db ./data/auraflow.db --output ./data/backups
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DB_FILENAME = "auraflow.db"
MANIFEST_FILENAME = "manifest.json"
PROTECTED_DATA_DIR = (BACKEND_ROOT / "data").resolve()
DEFAULT_REQUIRED_TABLES = ("alembic_version", "tasks", "runs", "artifacts")


class BackupVerificationError(RuntimeError):
    """备份清单、SQLite 或 Artifact 与恢复预期不一致。"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_db() -> Path:
    try:
        from app.config import get_config

        url = get_config().database_url
        if url.startswith("sqlite:///"):
            return Path(url.replace("sqlite:///", "", 1)).resolve()
        if url.startswith("sqlite://"):
            return Path(url.replace("sqlite://", "", 1)).resolve()
    except Exception:  # noqa: BLE001
        pass
    return Path("data/auraflow.db").resolve()


def _alembic_revision(db_path: Path) -> str | None:
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as con:
            row = con.execute("SELECT version_num FROM alembic_version").fetchone()
            return row[0] if row else None
    except sqlite3.Error:
        return None


def _copy_tree(source: Path, target: Path) -> list[Path]:
    copied: list[Path] = []
    if not source.is_dir():
        return copied
    for path in source.rglob("*"):
        if path.is_file():
            relative = path.relative_to(source)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
            copied.append(destination)
    return copied


def _safe_child(root: Path, relative: str) -> Path:
    """把 manifest 相对路径限制在备份/恢复目录内，拒绝绝对路径与符号链接逃逸。"""
    if not relative or Path(relative).is_absolute():
        raise BackupVerificationError(f"非法 manifest 路径: {relative!r}")
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise BackupVerificationError(f"manifest 路径越界: {relative}")
    return candidate


def _is_protected_data_path(path: Path) -> bool:
    resolved = path.resolve(strict=False)
    return resolved == PROTECTED_DATA_DIR or resolved.is_relative_to(PROTECTED_DATA_DIR)


def _ensure_safe_restore_dir(restore_dir: Path) -> None:
    if _is_protected_data_path(restore_dir):
        raise BackupVerificationError(
            f"恢复目录不得位于生产数据目录 {PROTECTED_DATA_DIR}: {restore_dir}"
        )
    if restore_dir.exists() and (not restore_dir.is_dir() or any(restore_dir.iterdir())):
        raise BackupVerificationError(f"恢复目录必须为空目录: {restore_dir}")


def _read_manifest(backup_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    root = backup_dir.resolve()
    manifest_path = root / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise BackupVerificationError(f"缺少 manifest: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupVerificationError(f"manifest 无法读取: {exc}") from exc
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise BackupVerificationError("manifest.files 缺失或为空")

    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise BackupVerificationError("manifest.files 含非法条目")
        relative = entry.get("path")
        expected_hash = entry.get("sha256")
        expected_size = entry.get("size")
        if not isinstance(relative, str) or relative in seen:
            raise BackupVerificationError(f"manifest 路径缺失或重复: {relative!r}")
        if not isinstance(expected_hash, str) or len(expected_hash) != 64:
            raise BackupVerificationError(f"manifest SHA-256 非法: {relative}")
        if not isinstance(expected_size, int) or expected_size < 0:
            raise BackupVerificationError(f"manifest size 非法: {relative}")
        seen.add(relative)

        path = _safe_child(root, relative)
        source_entry = root / relative
        if source_entry.is_symlink() or not path.is_file():
            raise BackupVerificationError(f"备份文件缺失或为符号链接: {relative}")
        actual_size = path.stat().st_size
        actual_hash = _sha256(path)
        if actual_size != expected_size:
            raise BackupVerificationError(
                f"文件大小不一致: {relative} (manifest={expected_size}, actual={actual_size})"
            )
        if actual_hash != expected_hash:
            raise BackupVerificationError(
                f"SHA-256 不一致: {relative} (manifest={expected_hash}, actual={actual_hash})"
            )

    if DB_FILENAME not in seen:
        raise BackupVerificationError(f"manifest 未包含 {DB_FILENAME}")

    actual_files = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if (path.is_file() or path.is_symlink())
        and path.relative_to(root).as_posix() != MANIFEST_FILENAME
    }
    unlisted = sorted(actual_files - seen)
    if unlisted:
        raise BackupVerificationError(f"存在 manifest 未登记文件: {', '.join(unlisted[:5])}")
    return manifest, files


def _artifact_relative_path(storage_path: str) -> Path:
    """只根据 DB 中的路径推导 artifacts/ 内相对位置，绝不读取原绝对路径。"""
    raw = Path(storage_path)
    parts = raw.parts
    if "artifacts" in parts:
        index = len(parts) - 1 - parts[::-1].index("artifacts")
        relative = Path(*parts[index + 1 :])
    elif not raw.is_absolute():
        if raw.parts and raw.parts[0] == "data":
            raw = Path(*raw.parts[1:])
        if raw.parts and raw.parts[0] == "artifacts":
            raw = Path(*raw.parts[1:])
        relative = raw
    else:
        raise BackupVerificationError(f"无法映射 Artifact 路径: {storage_path}")

    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise BackupVerificationError(f"Artifact 相对路径非法: {storage_path}")
    return relative


def _verify_sqlite_and_artifacts(
    db_path: Path, data_root: Path, expected_revision: str | None = None
) -> dict[str, Any]:
    """以 SQLite 只读 URI 检查完整性、关键表、版本与 Artifact 内容哈希。"""
    if not db_path.is_file():
        raise BackupVerificationError(f"数据库不存在: {db_path}")
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as con:
            integrity_rows = con.execute("PRAGMA integrity_check").fetchall()
            integrity = [str(row[0]) for row in integrity_rows]
            if integrity != ["ok"]:
                raise BackupVerificationError(f"SQLite integrity_check 失败: {integrity}")

            table_rows = con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            tables = {str(row[0]) for row in table_rows}
            missing = [name for name in DEFAULT_REQUIRED_TABLES if name not in tables]
            if missing:
                raise BackupVerificationError(f"恢复数据库缺少关键表: {', '.join(missing)}")

            version_rows = con.execute("SELECT version_num FROM alembic_version").fetchall()
            if len(version_rows) != 1 or not version_rows[0][0]:
                raise BackupVerificationError("alembic_version 必须恰好包含一个版本")
            revision = str(version_rows[0][0])
            if expected_revision is not None and revision != expected_revision:
                raise BackupVerificationError(
                    f"Alembic 版本不一致: expected={expected_revision}, actual={revision}"
                )

            task_rows = con.execute(
                "SELECT id, status FROM tasks ORDER BY id LIMIT 5"
            ).fetchall()
            table_counts = {
                name: int(con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                for name in DEFAULT_REQUIRED_TABLES
            }
            artifact_rows = con.execute(
                "SELECT id, storage_path, content_hash FROM artifacts"
            ).fetchall()
    except sqlite3.Error as exc:
        raise BackupVerificationError(f"SQLite 恢复校验失败: {exc}") from exc

    artifacts_checked = 0
    for artifact_id, storage_path, content_hash in artifact_rows:
        relative = _artifact_relative_path(str(storage_path))
        path = _safe_child(data_root / "artifacts", relative.as_posix())
        source_entry = data_root / "artifacts" / relative
        if source_entry.is_symlink() or not path.is_file():
            raise BackupVerificationError(
                f"Artifact 文件缺失: id={artifact_id}, path={relative}"
            )
        actual_hash = _sha256(path)
        if actual_hash != content_hash:
            raise BackupVerificationError(
                f"Artifact 内容哈希不一致: id={artifact_id}, expected={content_hash}, actual={actual_hash}"
            )
        artifacts_checked += 1

    return {
        "sqlite_integrity": "ok",
        "alembic_revision": revision,
        "table_counts": table_counts,
        "task_rows": [{"id": str(row[0]), "status": str(row[1])} for row in task_rows],
        "artifacts_checked": artifacts_checked,
    }


def get_alembic_head() -> str:
    """读取当前代码的 Alembic head，不连接数据库、不执行迁移。"""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
    except Exception as exc:  # noqa: BLE001 - 转为明确的校验失败
        raise BackupVerificationError(f"无法读取 Alembic head: {exc}") from exc
    if not head:
        raise BackupVerificationError("Alembic head 为空")
    return head


def verify_backup(
    backup_dir: Path, *, expected_revision: str | None = None
) -> dict[str, Any]:
    """校验备份目录中的全部 manifest 文件、SQLite、迁移版本与 Artifact。"""
    root = backup_dir.resolve()
    manifest, files = _read_manifest(root)
    actual_revision = None
    if expected_revision is None:
        expected_revision = manifest.get("alembic_revision")
    result = _verify_sqlite_and_artifacts(
        root / DB_FILENAME, root, expected_revision=expected_revision
    )
    actual_revision = result["alembic_revision"]
    manifest_revision = manifest.get("alembic_revision")
    if manifest_revision != actual_revision:
        raise BackupVerificationError(
            f"manifest Alembic 版本与数据库不一致: manifest={manifest_revision}, actual={actual_revision}"
        )
    return {
        "backup_dir": str(root),
        "files_verified": len(files),
        "manifest_created_at": manifest.get("created_at"),
        **result,
    }


def restore_backup(backup_dir: Path, restore_dir: Path) -> Path:
    """把已校验的备份还原到独立空目录；不读取 DB 中记录的原始绝对路径。"""
    source = backup_dir.resolve()
    destination = restore_dir.resolve(strict=False)
    _ensure_safe_restore_dir(destination)
    manifest, files = _read_manifest(source)
    _verify_sqlite_and_artifacts(
        source / DB_FILENAME,
        source,
        expected_revision=manifest.get("alembic_revision"),
    )

    destination.mkdir(parents=True, exist_ok=True)
    for entry in files:
        relative = str(entry["path"])
        source_path = _safe_child(source, relative)
        target_path = _safe_child(destination, relative)
        if target_path.exists() or target_path.is_symlink():
            raise BackupVerificationError(f"恢复目标已存在: {relative}")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target_path)
    shutil.copy2(source / MANIFEST_FILENAME, destination / MANIFEST_FILENAME)
    return destination


def restore_and_verify(
    backup_dir: Path,
    *,
    restore_dir: Path | None = None,
    expected_revision: str | None = None,
    check_head: bool = True,
) -> dict[str, Any]:
    """恢复到临时/指定空目录并复验；未提供目录时自动创建并清理临时目录。

    仅完成 SQLite 可读性、关键表 SQL 查询和 Artifact 字节哈希校验。
    真实服务启动、登录、HTTP 任务查询与 Artifact 下载不在此函数中执行。
    """
    head = get_alembic_head() if check_head else None
    required_revision = expected_revision or head
    if restore_dir is None:
        with tempfile.TemporaryDirectory(prefix="auraflow-restore-") as temp_dir:
            destination = restore_backup(backup_dir, Path(temp_dir))
            result = verify_backup(destination, expected_revision=required_revision)
            result["restore_dir"] = str(destination)
            result["restore_dir_retained"] = False
            result["alembic_head"] = head
            result.update(
                {
                    "service_startup": "not_executed",
                    "login": "not_executed",
                    "http_task_query": "not_executed",
                    "artifact_download_api": "not_executed",
                }
            )
            return result

    destination = restore_backup(backup_dir, restore_dir)
    result = verify_backup(destination, expected_revision=required_revision)
    result["restore_dir"] = str(destination)
    result["restore_dir_retained"] = True
    result["alembic_head"] = head
    result.update(
        {
            "service_startup": "not_executed",
            "login": "not_executed",
            "http_task_query": "not_executed",
            "artifact_download_api": "not_executed",
        }
    )
    return result


def prune_backups(output_dir: Path, keep: int) -> list[Path]:
    """仅删除 output/backup-* 中按名称排序超出最近 keep 的目录。"""
    if keep < 1:
        raise ValueError("keep 必须 >= 1")
    backups = sorted(
        [
            item
            for item in output_dir.iterdir()
            if item.is_dir()
            and not item.is_symlink()
            and item.name.startswith("backup-")
        ],
        key=lambda item: item.name,
        reverse=True,
    )
    removed: list[Path] = []
    for stale in backups[keep:]:
        shutil.rmtree(stale)
        removed.append(stale)
    return removed


def create_backup(
    db_path: Path, output_dir: Path, data_dir: Path, keep: int = 7
) -> Path:
    if keep < 1:
        raise ValueError("keep 必须 >= 1")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = output_dir / f"backup-{stamp}"
    suffix = 1
    while target.exists():
        target = output_dir / f"backup-{stamp}-{suffix:02d}"
        suffix += 1
    target.mkdir(parents=True)

    # 1. SQLite 在线备份（一致快照）
    backup_db = target / "auraflow.db"
    with closing(sqlite3.connect(str(db_path))) as source:
        with closing(sqlite3.connect(str(backup_db))) as destination:
            source.backup(destination)

    # 2. 文件数据：向量、上传文件、网页归档与 Artifact
    files = [backup_db]
    for name in ("vector", "artifacts", "uploads", "archives"):
        files.extend(_copy_tree(data_dir / name, target / name))

    # 3. manifest
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "alembic_revision": _alembic_revision(backup_db),
        "database": str(db_path),
        "files": [
            {
                "path": str(path.relative_to(target)),
                "size": path.stat().st_size,
                "sha256": _sha256(path),
            }
            for path in files
            if path.is_file()
        ],
    }
    (target / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 4. 保留策略：只删除 output_dir 下超出 keep 的 backup-* 目录
    prune_backups(output_dir, keep)

    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="AuraFlow 在线备份与临时目录恢复校验")
    parser.add_argument("--db", default=None, help="SQLite 数据库路径")
    parser.add_argument("--data-dir", default="data", help="数据目录（含 vector/artifacts/uploads）")
    parser.add_argument("--output", default=None, help="备份输出目录")
    parser.add_argument("--keep", default=None, type=int, help="保留最近 N 份")
    parser.add_argument(
        "--verify",
        type=Path,
        metavar="BACKUP_DIR",
        help="只校验已有备份的 manifest、SQLite、Alembic 与 Artifact",
    )
    parser.add_argument(
        "--restore-verify",
        type=Path,
        metavar="BACKUP_DIR",
        help="恢复到独立临时目录并校验；目录在命令结束后删除",
    )
    parser.add_argument(
        "--restore-dir",
        type=Path,
        default=None,
        help="配合 --restore-verify：恢复到指定的独立空目录并保留",
    )
    parser.add_argument(
        "--expected-revision",
        default=None,
        help="要求恢复库匹配的 Alembic 版本；默认与当前代码 head 比较",
    )
    parser.add_argument(
        "--skip-head-check",
        action="store_true",
        help="只与 manifest 中记录的版本比较，不要求等于当前代码 head",
    )
    args = parser.parse_args()
    if args.restore_dir is not None and args.restore_verify is None:
        parser.error("--restore-dir 只能与 --restore-verify 一起使用")

    try:
        if args.verify is not None:
            result = verify_backup(
                args.verify, expected_revision=args.expected_revision
            )
        elif args.restore_verify is not None:
            result = restore_and_verify(
                args.restore_verify,
                restore_dir=args.restore_dir,
                expected_revision=args.expected_revision,
                check_head=not args.skip_head_check,
            )
        else:
            db_path = Path(args.db).resolve() if args.db else _default_db()
            if not db_path.is_file():
                print(f"数据库不存在: {db_path}", file=sys.stderr)
                return 1

            output = Path(args.output) if args.output else None
            keep = args.keep
            if output is None or keep is None:
                try:
                    from app.config import get_config

                    cfg = get_config()
                    output = output or Path(cfg.get("backup.dir", "data/backups") or "data/backups")
                    keep = keep if keep is not None else cfg.get_int("backup.keep", 7)
                except Exception:  # noqa: BLE001
                    output = output or Path("data/backups")
                    keep = keep or 7
            output = output.resolve()
            output.mkdir(parents=True, exist_ok=True)

            target = create_backup(db_path, output, Path(args.data_dir).resolve(), keep=keep)
            print(str(target))
            return 0
    except (BackupVerificationError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"备份恢复校验失败: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(
        "说明：服务启动、登录、HTTP 任务查询和 Artifact 下载尚未执行，需在隔离环境验收。",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
