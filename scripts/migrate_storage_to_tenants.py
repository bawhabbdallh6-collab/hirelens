"""Copy legacy CV objects into tenant-prefixed paths without deleting originals.

Default mode is ``dry-run``. This trusted administrative script is never called
by the Dashboard, pipeline, or watcher. It requires an explicit organization
UUID and writes a local rollback manifest. It never prints object paths or file
names and intentionally provides no option to delete legacy objects.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath
from uuid import UUID

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from supabase import create_client  # noqa: E402

import config  # noqa: E402


def _organization_id(value: str) -> str:
    try:
        parsed = UUID(str(value or "").strip())
    except (TypeError, ValueError, AttributeError):
        raise SystemExit("TENANT_CONTEXT_REQUIRED") from None
    if not parsed.int:
        raise SystemExit("TENANT_CONTEXT_REQUIRED")
    return str(parsed)


def _safe_name(value: str) -> str:
    leaf = PurePosixPath(str(value or "").replace("\\", "/")).name
    safe = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._\-]", "_", leaf))
    return safe[:180] or "resume.bin"


def _target_path(organization_id: str, row: dict) -> str:
    candidate_id = str(UUID(str(row["candidate_id"])))
    stored_hash = str(row["file_hash"] or "").strip()
    digest = stored_hash.lower()
    if stored_hash != digest or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RuntimeError("RESUME_HASH_INVALID")
    return f"{organization_id}/{candidate_id}/{digest}_{_safe_name(row.get('file_name'))}"


def _legacy_object_path(value: object) -> str:
    path = str(value or "").strip()
    parsed = PurePosixPath(path)
    if (not path or "\\" in path or "://" in path or parsed.is_absolute()
            or "." in parsed.parts or ".." in parsed.parts):
        raise SystemExit("STORAGE_MANIFEST_PATH_REJECTED")
    return path


def _manifest_target_path(value: object, organization_id: str,
                          candidate_id: str, expected_hash: str) -> str:
    path = str(value or "").strip()
    parsed = PurePosixPath(path)
    parts = parsed.parts
    if (not re.fullmatch(r"[0-9a-f]{64}", expected_hash)
            or "\\" in path or parsed.is_absolute() or len(parts) != 3
            or parts[0] != organization_id or parts[1] != candidate_id
            or not re.fullmatch(expected_hash + r"_[^/]+", parts[2])):
        raise SystemExit("STORAGE_MANIFEST_PATH_REJECTED")
    return path


def _write_manifest(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
    temporary.replace(path)


def _load_manifest(path: Path, organization_id: str) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raise SystemExit("ROLLBACK_MANIFEST_INVALID") from None
    if payload.get("organization_id") != organization_id:
        raise SystemExit("ROLLBACK_MANIFEST_TENANT_MISMATCH")
    if payload.get("version") != 2 or not isinstance(payload.get("entries"), list):
        raise SystemExit("ROLLBACK_MANIFEST_INVALID")
    required = {
        "resume_id", "candidate_id", "old_path", "new_path",
        "expected_hash", "copied", "db_updated",
    }
    for entry in payload["entries"]:
        if not isinstance(entry, dict) or not required.issubset(entry):
            raise SystemExit("ROLLBACK_MANIFEST_INVALID")
        try:
            UUID(str(entry["resume_id"]))
            UUID(str(entry["candidate_id"]))
        except (TypeError, ValueError, AttributeError):
            raise SystemExit("ROLLBACK_MANIFEST_INVALID") from None
        if (not isinstance(entry["old_path"], str)
                or not isinstance(entry["new_path"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(entry["expected_hash"]))
                or not isinstance(entry["copied"], bool)
                or not isinstance(entry["db_updated"], bool)):
            raise SystemExit("ROLLBACK_MANIFEST_INVALID")
    return payload


def _client():
    config.check_required("SUPABASE_URL", "SUPABASE_SERVICE_KEY")
    return create_client(config.SUPABASE_URL, config.SUPABASE_SERVICE_KEY)


def dry_run(client, organization_id: str, manifest_path: Path) -> int:
    # Never overwrite the only rollback record, even with the default dry-run.
    if manifest_path.exists():
        raise SystemExit("ROLLBACK_MANIFEST_ALREADY_EXISTS")
    rows = (client.table("resumes")
            .select("id,organization_id,candidate_id,file_url,file_name,file_hash")
            .eq("organization_id", organization_id).execute().data)
    entries = []
    for row in rows:
        old_path = _legacy_object_path(row.get("file_url"))
        new_path = _target_path(organization_id, row)
        candidate_id = str(UUID(str(row["candidate_id"])))
        expected_hash = str(row["file_hash"] or "").lower()
        entries.append({
            "resume_id": row["id"], "candidate_id": candidate_id,
            "old_path": old_path, "new_path": new_path,
            "expected_hash": expected_hash,
            "copied": False, "db_updated": False,
        })
    _write_manifest(manifest_path, {
        "version": 2, "organization_id": organization_id,
        "mode": "dry-run", "entries": entries,
        "legacy_objects_must_be_retained": True,
    })
    print(f"Storage migration dry-run: {len(entries)} objects planned")
    return 0


def copy_and_verify(client, organization_id: str, manifest_path: Path) -> int:
    manifest = _load_manifest(manifest_path, organization_id)
    if manifest.get("mode") not in {"dry-run", "copy-in-progress", "copy-verified"}:
        raise SystemExit("ROLLBACK_MANIFEST_STATE_INVALID")
    manifest["mode"] = "copy-in-progress"
    _write_manifest(manifest_path, manifest)
    bucket = client.storage.from_(config.SUPABASE_STORAGE_BUCKET)
    copied = updated = 0
    for entry in manifest.get("entries", []):
        expected_hash = str(entry.get("expected_hash") or "").lower()
        try:
            candidate_id = str(UUID(str(entry.get("candidate_id") or "")))
        except (TypeError, ValueError, AttributeError):
            raise SystemExit("STORAGE_MANIFEST_ID_REJECTED") from None
        old_path = _legacy_object_path(entry.get("old_path"))
        new_path = _manifest_target_path(
            entry.get("new_path"), organization_id, candidate_id, expected_hash)
        current = (client.table("resumes")
                   .select("file_url,candidate_id,file_hash")
                   .eq("organization_id", organization_id)
                   .eq("id", entry["resume_id"]).limit(1).execute().data)
        if (not current or str(current[0].get("candidate_id")) != candidate_id
                or str(current[0].get("file_hash") or "").lower() != expected_hash
                or current[0].get("file_url") not in {old_path, new_path}):
            raise SystemExit("DATABASE_REFERENCE_DRIFT_DETECTED")
        source = bucket.download(old_path)
        actual_hash = hashlib.sha256(source).hexdigest()
        if actual_hash != expected_hash:
            raise SystemExit("SOURCE_HASH_MISMATCH")
        try:
            bucket.upload(new_path, source, {"upsert": "false"})
        except Exception:
            # A retry may encounter an existing copy; it is accepted only after hash verify.
            existing = bucket.download(new_path)
            if hashlib.sha256(existing).hexdigest() != actual_hash:
                raise SystemExit("TARGET_HASH_MISMATCH") from None
        target = bucket.download(new_path)
        target_hash = hashlib.sha256(target).hexdigest()
        if target_hash != actual_hash:
            raise SystemExit("TARGET_HASH_MISMATCH")
        entry["copied"] = True
        entry["source_size"] = len(source)
        entry["target_size"] = len(target)
        entry["verified_hash"] = target_hash
        copied += 1
        # Persist verified object state before changing the database reference.
        _write_manifest(manifest_path, manifest)
        response = (client.table("resumes").update({"file_url": new_path})
                    .eq("organization_id", organization_id)
                    .eq("id", entry["resume_id"])
                    .eq("candidate_id", candidate_id)
                    .eq("file_hash", expected_hash)
                    .eq("file_url", old_path).execute())
        if response.data:
            entry["db_updated"] = True
            updated += 1
        else:
            # Reconcile a crash after DB update but before the manifest write.
            current = (client.table("resumes")
                       .select("file_url,candidate_id,file_hash")
                       .eq("organization_id", organization_id)
                       .eq("id", entry["resume_id"]).limit(1).execute().data)
            if (current and current[0].get("file_url") == new_path
                    and str(current[0].get("candidate_id")) == candidate_id
                    and str(current[0].get("file_hash") or "").lower() == expected_hash):
                entry["db_updated"] = True
            else:
                raise SystemExit("DATABASE_REFERENCE_UPDATE_FAILED")
        _write_manifest(manifest_path, manifest)
    if not all(entry.get("copied") and entry.get("db_updated")
               for entry in manifest.get("entries", [])):
        raise SystemExit("STORAGE_MIGRATION_INCOMPLETE")
    manifest["mode"] = "copy-verified"
    _write_manifest(manifest_path, manifest)
    print(f"Storage migration copy verified: copied={copied}, database_rows={updated}")
    print("Legacy objects retained: yes")
    return 0


def rollback_rows(client, organization_id: str, manifest_path: Path) -> int:
    manifest = _load_manifest(manifest_path, organization_id)
    if manifest.get("mode") not in {
        "copy-in-progress", "copy-verified", "rollback-in-progress", "rolled-back",
    }:
        raise SystemExit("ROLLBACK_MANIFEST_STATE_INVALID")
    manifest["mode"] = "rollback-in-progress"
    _write_manifest(manifest_path, manifest)
    bucket = client.storage.from_(config.SUPABASE_STORAGE_BUCKET)
    restored = 0
    for entry in manifest.get("entries", []):
        if not entry.get("copied"):
            entry["rolled_back"] = True
            entry["rollback_status"] = "not_changed"
            _write_manifest(manifest_path, manifest)
            continue
        expected_hash = str(entry.get("expected_hash") or "").lower()
        try:
            candidate_id = str(UUID(str(entry.get("candidate_id") or "")))
        except (TypeError, ValueError, AttributeError):
            raise SystemExit("STORAGE_MANIFEST_ID_REJECTED") from None
        old_path = _legacy_object_path(entry.get("old_path"))
        new_path = _manifest_target_path(
            entry.get("new_path"), organization_id, candidate_id, expected_hash)
        current = (client.table("resumes")
                   .select("file_url,candidate_id,file_hash")
                   .eq("organization_id", organization_id)
                   .eq("id", entry["resume_id"]).limit(1).execute().data)
        if (not current or str(current[0].get("candidate_id")) != candidate_id
                or str(current[0].get("file_hash") or "").lower() != expected_hash):
            raise SystemExit("DATABASE_REFERENCE_DRIFT_DETECTED")
        current_path = current[0].get("file_url")
        try:
            legacy_object = bucket.download(old_path)
        except Exception:
            raise SystemExit("ROLLBACK_SOURCE_MISSING") from None
        if hashlib.sha256(legacy_object).hexdigest() != expected_hash:
            raise SystemExit("ROLLBACK_SOURCE_HASH_MISMATCH")
        if current_path == new_path:
            response = (client.table("resumes").update({"file_url": old_path})
                        .eq("organization_id", organization_id)
                        .eq("id", entry["resume_id"])
                        .eq("candidate_id", candidate_id)
                        .eq("file_hash", expected_hash)
                        .eq("file_url", new_path).execute())
            if response.data:
                restored += 1
            else:
                reconciled = (client.table("resumes")
                              .select("file_url,candidate_id,file_hash")
                              .eq("organization_id", organization_id)
                              .eq("id", entry["resume_id"]).limit(1).execute().data)
                if (not reconciled or reconciled[0].get("file_url") != old_path
                        or str(reconciled[0].get("candidate_id")) != candidate_id
                        or str(reconciled[0].get("file_hash") or "").lower()
                        != expected_hash):
                    raise SystemExit("DATABASE_REFERENCE_ROLLBACK_FAILED")
        elif current_path != old_path:
            raise SystemExit("DATABASE_REFERENCE_DRIFT_DETECTED")
        entry["rolled_back"] = True
        entry["rollback_status"] = "restored"
        _write_manifest(manifest_path, manifest)
    if not all(entry.get("rolled_back") for entry in manifest.get("entries", [])):
        raise SystemExit("STORAGE_ROLLBACK_INCOMPLETE")
    manifest["mode"] = "rolled-back"
    _write_manifest(manifest_path, manifest)
    print(f"Storage migration rollback: database_rows={restored}")
    print("No Storage object was deleted")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Tenant Storage copy/verify utility")
    parser.add_argument("--organization-id", required=True)
    parser.add_argument("--mode", choices=("dry-run", "copy", "rollback"),
                        default="dry-run")
    parser.add_argument("--manifest")
    args = parser.parse_args()
    organization_id = _organization_id(args.organization_id)
    manifest_path = Path(args.manifest).resolve() if args.manifest else (
        PROJECT_ROOT / ".runtime" / f"storage-tenant-{organization_id[:8]}.json")
    client = _client()
    if args.mode == "dry-run":
        return dry_run(client, organization_id, manifest_path)
    if args.mode == "copy":
        return copy_and_verify(client, organization_id, manifest_path)
    return rollback_rows(client, organization_id, manifest_path)


if __name__ == "__main__":
    raise SystemExit(main())
