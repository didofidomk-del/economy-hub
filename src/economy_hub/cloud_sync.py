"""Atomic Google Drive restore & publish workflow for Economy Hub (no pending lock)."""
from __future__ import annotations

import argparse
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Callable, Iterable
import uuid

from economy_hub.briefing import generate_briefing_files
from economy_hub.db import check_integrity, connect
from economy_hub.pipeline import default_sources, run_pipeline
from economy_hub.utils import now_utc, redact, run_hidden, today_kst

DEFAULT_REMOTE = "economy:hub"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def rclone(*args: str, timeout: int = 180, secrets: Iterable[str] = ()) -> bytes:
    proc = run_hidden(["rclone", *args], timeout=timeout)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = redact(err[-1] if err else f"exit code {proc.returncode}", secrets)
        raise RuntimeError(f"rclone {args[0]} failed: {detail}")
    return proc.stdout


def compress_db(db_path: Path, gz_path: Path) -> None:
    with db_path.open("rb") as src, gzip.open(gz_path, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst, length=1 << 16)


def decompress_db(gz_path: Path, db_path: Path) -> None:
    with gzip.open(gz_path, "rb") as src, db_path.open("wb") as dst:
        shutil.copyfileobj(src, dst, length=1 << 16)


def read_latest_manifest(remote: str, *, rclone_fn: Callable[..., bytes] = rclone) -> dict | None:
    entries = set(rclone_fn("lsf", remote, "--files-only").decode("utf-8").splitlines())
    if "latest.json" not in entries:
        return None
    raw = rclone_fn("cat", f"{remote}/latest.json")
    manifest = json.loads(raw.decode("utf-8"))
    if "version" not in manifest or "files" not in manifest:
        raise ValueError("Invalid remote latest.json manifest")
    return manifest


def restore_latest_db(
    remote: str,
    dest_db: Path,
    *,
    rclone_fn: Callable[..., bytes] = rclone,
) -> dict | None:
    """Restore the latest verified DB from remote if present. Returns manifest or None on first run."""
    rclone_fn("mkdir", remote)
    manifest = read_latest_manifest(remote, rclone_fn=rclone_fn)
    if manifest is None:
        return None

    version = manifest["version"]
    expected_gz = manifest["files"]["economy.sqlite3.gz"]
    expected_db = manifest["db_sha256"]

    with tempfile.TemporaryDirectory() as tmp:
        gz_path = Path(tmp) / "economy.sqlite3.gz"
        rclone_fn("copyto", f"{remote}/versions/{version}/economy.sqlite3.gz", str(gz_path), "--ignore-times")
        if sha256_file(gz_path) != expected_gz:
            raise ValueError("Downloaded economy.sqlite3.gz SHA-256 mismatch")
        dest_db.parent.mkdir(parents=True, exist_ok=True)
        decompress_db(gz_path, dest_db)
        if sha256_file(dest_db) != expected_db:
            raise ValueError("Decompressed economy.sqlite3 SHA-256 mismatch")
        with closing(connect(dest_db, readonly=True)) as conn:
            check_integrity(conn)
    return manifest


def publish_version(
    remote: str,
    db_path: Path,
    briefing_files: dict[str, Path],
    *,
    as_of_kst: str,
    run_id: str,
    run_status: str,
    rclone_fn: Callable[..., bytes] = rclone,
) -> dict:
    """Upload versioned artifacts, verify readback hashes, then atomically swap latest.json."""
    with closing(connect(db_path, readonly=True)) as conn:
        check_integrity(conn)
    db_sha = sha256_file(db_path)

    version = now_utc().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:12]
    version_remote = f"{remote}/versions/{version}"
    rclone_fn("mkdir", version_remote)
    rclone_fn("mkdir", f"{remote}/reports")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        gz_path = tmp_dir / "economy.sqlite3.gz"
        compress_db(db_path, gz_path)

        artifacts: list[Path] = [gz_path] + list(briefing_files.values())
        hashes: dict[str, str] = {}

        for local_file in artifacts:
            digest = sha256_file(local_file)
            hashes[local_file.name] = digest
            target = f"{version_remote}/{local_file.name}"
            rclone_fn("copyto", str(local_file), target, "--immutable")
            check_copy = tmp_dir / ("verify-" + local_file.name)
            rclone_fn("copyto", target, str(check_copy), "--ignore-times")
            if sha256_file(check_copy) != digest:
                raise ValueError(f"Remote readback hash mismatch for {local_file.name}")

        # Also place human-friendly copies of MD/PDF reports under reports/
        for key in ("markdown", "pdf"):
            if key in briefing_files:
                rep = briefing_files[key]
                rclone_fn("copyto", str(rep), f"{remote}/reports/{rep.name}", "--ignore-times")

        manifest = {
            "format": 1,
            "version": version,
            "as_of_kst": as_of_kst,
            "published_at_utc": now_utc().isoformat(),
            "run_id": run_id,
            "run_status": run_status,
            "db_sha256": db_sha,
            "files": hashes,
            "reports": {k: v.name for k, v in briefing_files.items()},
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        manifest_path = tmp_dir / "latest.json"
        manifest_path.write_bytes(manifest_bytes)

        # Atomic pointer swap: only happens after EVERY artifact passed readback verification.
        rclone_fn("copyto", str(manifest_path), f"{remote}/latest.json", "--ignore-times")
        if rclone_fn("cat", f"{remote}/latest.json") != manifest_bytes:
            raise ValueError("latest.json readback mismatch after atomic swap")

    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cloud restore -> collect -> briefing -> atomic publish")
    parser.add_argument("--remote", default=DEFAULT_REMOTE)
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--sources", type=str, help="Optional comma-separated subset of source names")
    parser.add_argument("--no-pdf", action="store_true")
    args = parser.parse_args(argv)

    ecos_key = "sample" if args.sample else os.getenv("ECOS_API_KEY", "")
    as_of = today_kst()
    secrets = () if args.sample else (ecos_key,)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        db_path = work / "economy.sqlite3"
        prev = restore_latest_db(args.remote, db_path)
        print(
            f"Baseline restored: {prev['version']}" if prev else "No prior baseline found; initializing new DB",
            flush=True,
        )

        sources = default_sources(ecos_key=ecos_key, today=as_of, sample=args.sample)
        if args.sources:
            wanted = {s.strip() for s in args.sources.split(",") if s.strip()}
            sources = [s for s in sources if s.name in wanted]
            if not sources:
                parser.error("No matching source names")

        summary = run_pipeline(db_path, sources, today=as_of, secrets=secrets)
        if not summary.core_ok:
            print(
                f"ABORTED publish: core collection failed (status={summary.status}). Prior remote baseline preserved.",
                flush=True,
            )
            return 1

        out_dir = work / "out"
        files = generate_briefing_files(db_path, out_dir, as_of=as_of, with_pdf=not args.no_pdf)
        manifest = publish_version(
            args.remote,
            db_path,
            files,
            as_of_kst=as_of.isoformat(),
            run_id=summary.run_id,
            run_status=summary.status,
        )
        print(
            f"Published version {manifest['version']} (status={summary.status}, "
            f"files={list(manifest['files'].keys())})",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
