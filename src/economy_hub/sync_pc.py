"""Silent daily one-way PC sync from Google Drive (zero console windows on Windows)."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import tempfile
from typing import Callable

from economy_hub.cloud_sync import (
    DEFAULT_REMOTE,
    decompress_db,
    rclone,
    read_latest_manifest,
    sha256_file,
)
from economy_hub.db import check_integrity, connect
from economy_hub.utils import now_utc_iso

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def sync_once(
    hub_root: Path,
    *,
    remote: str = DEFAULT_REMOTE,
    rclone_fn: Callable[..., bytes] = rclone,
) -> str:
    """Sync the latest verified DB and briefing reports to local PC.

    Never touches local cache.sqlite3 or catalog.sqlite3, and never propagates deletions.
    Returns status string: 'up_to_date', 'no_remote', or 'updated:<version>'.
    """
    data_dir = hub_root / "data"
    reports_dir = hub_root / "reports"
    data_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    manifest = read_latest_manifest(remote, rclone_fn=rclone_fn)
    if manifest is None:
        return "no_remote"

    version = manifest["version"]
    local_manifest_path = data_dir / "latest.json"
    local_db_path = data_dir / "economy.sqlite3"

    if local_manifest_path.is_file() and local_db_path.is_file():
        try:
            local_manifest = json.loads(local_manifest_path.read_text(encoding="utf-8"))
            if local_manifest.get("version") == version and sha256_file(local_db_path) == manifest["db_sha256"]:
                return "up_to_date"
        except (OSError, ValueError, KeyError):
            pass

    version_remote = f"{remote}/versions/{version}"
    files: dict[str, str] = manifest["files"]

    with tempfile.TemporaryDirectory(dir=data_dir) as tmp:
        stage = Path(tmp)
        # 1. Download and verify DB
        gz_name = "economy.sqlite3.gz"
        gz_path = stage / gz_name
        rclone_fn("copyto", f"{version_remote}/{gz_name}", str(gz_path), "--ignore-times")
        if sha256_file(gz_path) != files[gz_name]:
            raise ValueError("Downloaded economy.sqlite3.gz SHA-256 mismatch")

        db_stage = stage / "economy.sqlite3"
        decompress_db(gz_path, db_stage)
        if sha256_file(db_stage) != manifest["db_sha256"]:
            raise ValueError("Decompressed economy.sqlite3 SHA-256 mismatch")
        with closing(connect(db_stage, readonly=True)) as conn:
            check_integrity(conn)

        # 2. Download and verify summary and briefing reports
        staged_reports: list[tuple[Path, Path]] = []
        for fname, expected_sha in files.items():
            if fname == gz_name:
                continue
            tmp_file = stage / fname
            rclone_fn("copyto", f"{version_remote}/{fname}", str(tmp_file), "--ignore-times")
            if sha256_file(tmp_file) != expected_sha:
                raise ValueError(f"Downloaded {fname} SHA-256 mismatch")
            dest_dir = data_dir if fname == "summary.json" else reports_dir
            staged_reports.append((tmp_file, dest_dir / fname))

        # 3. Atomic swap on local disk
        os.replace(db_stage, local_db_path)
        for src_file, dest_file in staged_reports:
            os.replace(src_file, dest_file)

        manifest_stage = stage / "latest.json"
        manifest_stage.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(manifest_stage, local_manifest_path)

    return f"updated:{version}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Silent one-way PC sync for Economy Hub")
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--remote", default=DEFAULT_REMOTE)
    parser.add_argument("--config", type=Path, help="Path to rclone config file")
    args = parser.parse_args(argv)

    hub_root = args.root.resolve()
    config_path = args.config or (hub_root / ".private" / "economy.conf")
    if "RCLONE_CONFIG" not in os.environ and config_path.is_file():
        os.environ["RCLONE_CONFIG"] = str(config_path)

    log_path = hub_root / "data" / "sync.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = sync_once(hub_root, remote=args.remote)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"{now_utc_iso()} {result}\n")
        return 0
    except Exception as exc:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"{now_utc_iso()} FAILED {type(exc).__name__}: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
