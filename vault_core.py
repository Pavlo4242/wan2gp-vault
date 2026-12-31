"""Gradio-free SQLite FTS5 vault indexer, thumbnail cache, and safe file operations."""
from __future__ import annotations

import concurrent.futures
import ctypes
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from .metadata_reader import (
    ALL_MEDIA_EXTS,
    detect_kind,
    extract_selected_fields,
    normalize_metadata,
    read_raw_metadata,
)

INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _fts_quote(query: str) -> str:
    """Convert free-text user input into a safe FTS5 prefix query."""
    tokens = re.findall(r"[\w.-]+", query or "", flags=re.UNICODE)
    if not tokens:
        return ""
    cleaned = []
    for tok in tokens:
        safe = tok.replace('"', '""')
        cleaned.append(f'"{safe}"*')
    return " ".join(cleaned)


def _send_to_recycle_bin(paths: list[str]) -> tuple[list[str], list[dict[str, str]]]:
    """Move files to the OS Recycle Bin on Windows (falls back to unlink elsewhere)."""
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    if not paths:
        return deleted, errors

    if os.name == "nt":
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", ctypes.c_uint),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400

        shell32 = ctypes.windll.shell32
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int

        for raw_path in paths:
            abs_path = os.path.abspath(raw_path)
            if not os.path.exists(abs_path):
                deleted.append(raw_path)
                continue
            op = SHFILEOPSTRUCTW()
            op.wFunc = FO_DELETE
            op.pFrom = abs_path + "\0\0"
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
            rc = shell32.SHFileOperationW(ctypes.byref(op))
            if rc == 0 and not op.fAnyOperationsAborted and not os.path.exists(abs_path):
                deleted.append(raw_path)
            else:
                errors.append({"path": raw_path, "error": f"Recycle Bin failed (code {rc})"})
        return deleted, errors

    for raw_path in paths:
        try:
            if os.path.exists(raw_path):
                os.remove(raw_path)
            deleted.append(raw_path)
        except OSError as exc:
            errors.append({"path": raw_path, "error": str(exc)})
    return deleted, errors


def _resolve_ffmpeg() -> str | None:
    try:
        from shared.utils.video_decode import resolve_media_binary

        found = resolve_media_binary("ffmpeg")
        if found:
            return found
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _parse_tags(raw: str | list[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else []
        except ValueError:
            items = []
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        s = str(item or "").strip()
        low = s.lower()
        if s and low not in seen:
            seen.add(low)
            out.append(s[:40])
    return out


class VaultCore:
    """Persistent media index, thumbnail cache, root manager, and file actions."""

    def __init__(
        self,
        cache_dir: Path,
        default_roots_fn: Callable[[], list[Path]],
        *,
        workspaces_dir: Path | None = None,
        recycle_fn: Callable[[list[str]], tuple[list[str], list[dict[str, str]]]] | None = None,
    ):
        self.cache_dir = Path(cache_dir).resolve()
        self.thumbs_dir = self.cache_dir / "thumbs"
        self.staging_dir = self.cache_dir / "staging"
        self.db_path = self.cache_dir / "vault_index.sqlite3"
        self.config_path = self.cache_dir / "config.json"
        self._default_roots_fn = default_roots_fn
        self._workspaces_dir = Path(workspaces_dir).resolve() if workspaces_dir else None
        self._recycle_fn = recycle_fn or _send_to_recycle_bin

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

        self._db_lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._thumb_locks_guard = threading.Lock()
        self._thumb_locks: dict[str, threading.Lock] = {}
        self._scan_status: dict[str, Any] = {
            "scanning": False,
            "indexed": 0,
            "total": 0,
            "added": 0,
            "updated": 0,
            "removed": 0,
            "last_scan_ts": 0.0,
            "last_error": "",
        }
        self._init_db()
        self._cleanup_staging()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        with self._db_lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    abs_path TEXT NOT NULL UNIQUE,
                    root_path TEXT NOT NULL,
                    rel_dir TEXT NOT NULL DEFAULT '',
                    filename TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    ctime_ns INTEGER NOT NULL,
                    has_metadata INTEGER NOT NULL DEFAULT 0,
                    prompt TEXT NOT NULL DEFAULT '',
                    alt_prompt TEXT NOT NULL DEFAULT '',
                    seed TEXT NOT NULL DEFAULT '',
                    model_type TEXT NOT NULL DEFAULT '',
                    model_label TEXT NOT NULL DEFAULT '',
                    resolution TEXT NOT NULL DEFAULT '',
                    steps INTEGER,
                    cfg REAL,
                    fps REAL,
                    frames INTEGER,
                    duration_s REAL,
                    gen_time_s REAL,
                    created_at TEXT NOT NULL DEFAULT '',
                    loras_json TEXT NOT NULL DEFAULT '[]',
                    loras_text TEXT NOT NULL DEFAULT '',
                    loras_multipliers TEXT NOT NULL DEFAULT '',
                    raw_json TEXT,
                    rating INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    tags_text TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    thumb_key TEXT NOT NULL,
                    indexed_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_items_mtime ON items(mtime_ns DESC);
                CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind);
                CREATE INDEX IF NOT EXISTS idx_items_model ON items(model_type);
                CREATE INDEX IF NOT EXISTS idx_items_root ON items(root_path);
                CREATE INDEX IF NOT EXISTS idx_items_rating ON items(rating);

                CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
                    filename,
                    prompt,
                    alt_prompt,
                    model_type,
                    model_label,
                    seed,
                    loras_text,
                    tags_text,
                    notes,
                    content='items',
                    content_rowid='id',
                    tokenize='unicode61'
                );

                CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN
                    INSERT INTO items_fts(rowid, filename, prompt, alt_prompt, model_type, model_label, seed, loras_text, tags_text, notes)
                    VALUES (new.id, new.filename, new.prompt, new.alt_prompt, new.model_type, new.model_label, new.seed, new.loras_text, new.tags_text, new.notes);
                END;

                CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN
                    INSERT INTO items_fts(items_fts, rowid, filename, prompt, alt_prompt, model_type, model_label, seed, loras_text, tags_text, notes)
                    VALUES ('delete', old.id, old.filename, old.prompt, old.alt_prompt, old.model_type, old.model_label, old.seed, old.loras_text, old.tags_text, old.notes);
                END;

                CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE OF filename, prompt, alt_prompt, model_type, model_label, seed, loras_text, tags_text, notes ON items BEGIN
                    INSERT INTO items_fts(items_fts, rowid, filename, prompt, alt_prompt, model_type, model_label, seed, loras_text, tags_text, notes)
                    VALUES ('delete', old.id, old.filename, old.prompt, old.alt_prompt, old.model_type, old.model_label, old.seed, old.loras_text, old.tags_text, old.notes);
                    INSERT INTO items_fts(rowid, filename, prompt, alt_prompt, model_type, model_label, seed, loras_text, tags_text, notes)
                    VALUES (new.id, new.filename, new.prompt, new.alt_prompt, new.model_type, new.model_label, new.seed, new.loras_text, new.tags_text, new.notes);
                END;
                """
            )

    def _cleanup_staging(self, max_age_s: float = 86400.0) -> None:
        cutoff = time.time() - max_age_s
        for entry in self.staging_dir.glob("*.json"):
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                pass

    def load_config(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "custom_folders": [],
            "include_workspaces": True,
        }
        if self.config_path.is_file():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    defaults.update(data)
            except (OSError, ValueError):
                pass
        if not isinstance(defaults.get("custom_folders"), list):
            defaults["custom_folders"] = []
        return defaults

    def save_config(self, cfg: dict[str, Any]) -> None:
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)

    def get_roots(self) -> list[dict[str, Any]]:
        """Return deduplicated list of configured output, workspace, and custom roots."""
        cfg = self.load_config()
        seen: set[str] = set()
        roots: list[dict[str, Any]] = []

        def add(path: Path, source: str, label: str | None = None) -> None:
            try:
                resolved = path.resolve()
            except OSError:
                return
            key = os.path.normcase(str(resolved))
            if key in seen:
                return
            seen.add(key)
            roots.append(
                {
                    "path": str(resolved),
                    "label": label or resolved.name or str(resolved),
                    "source": source,
                    "exists": resolved.is_dir(),
                }
            )

        for p in self._default_roots_fn():
            add(Path(p), "default")

        if cfg.get("include_workspaces") and self._workspaces_dir and self._workspaces_dir.is_dir():
            add(self._workspaces_dir, "workspaces", "Workspaces")

        for folder in cfg.get("custom_folders", []):
            if folder:
                add(Path(folder), "custom")

        return roots

    def add_custom_folder(self, folder_path: str) -> dict[str, Any]:
        raw = str(folder_path or "").strip().strip('"').strip("'")
        if not raw:
            raise ValueError("Folder path is required.")
        resolved = Path(raw).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"Folder does not exist: {resolved}")
        cfg = self.load_config()
        folders = [str(Path(f).resolve()) for f in cfg.get("custom_folders", []) if f]
        norm_new = os.path.normcase(str(resolved))
        if all(os.path.normcase(f) != norm_new for f in folders):
            folders.append(str(resolved))
            cfg["custom_folders"] = folders
            self.save_config(cfg)
        return {"path": str(resolved), "roots": self.get_roots()}

    def remove_custom_folder(self, folder_path: str) -> dict[str, Any]:
        target = os.path.normcase(str(Path(folder_path).resolve()))
        cfg = self.load_config()
        remaining = [
            f for f in cfg.get("custom_folders", [])
            if os.path.normcase(str(Path(f).resolve())) != target
        ]
        cfg["custom_folders"] = remaining
        self.save_config(cfg)
        # Drop stale rows belonging only to the removed root (unless still covered by another root).
        active = {os.path.normcase(r["path"]) for r in self.get_roots()}
        if target not in active:
            with self._db_lock, self._connect() as conn:
                conn.execute("DELETE FROM items WHERE lower(root_path) = lower(?)", (str(Path(folder_path).resolve()),))
        return {"roots": self.get_roots()}

    def set_include_workspaces(self, enabled: bool) -> dict[str, Any]:
        cfg = self.load_config()
        cfg["include_workspaces"] = bool(enabled)
        self.save_config(cfg)
        return {"include_workspaces": cfg["include_workspaces"], "roots": self.get_roots()}

    def is_path_allowed(self, candidate: Path) -> bool:
        resolved = candidate.resolve()
        for root in self.get_roots():
            root_path = Path(root["path"]).resolve()
            try:
                if resolved.is_relative_to(root_path):
                    return True
            except ValueError:
                continue
        return False

    def is_staging_path(self, candidate: Path) -> bool:
        try:
            return candidate.resolve().is_relative_to(self.staging_dir)
        except ValueError:
            return False

    def scan_status(self) -> dict[str, Any]:
        return dict(self._scan_status)

    def start_scan_async(self) -> bool:
        if self._scan_lock.locked():
            return False

        def worker() -> None:
            self.scan_now()

        threading.Thread(target=worker, daemon=True, name="vault-scanner").start()
        return True

    def scan_now(self) -> dict[str, Any]:
        if not self._scan_lock.acquire(blocking=False):
            return self.scan_status()
        try:
            self._scan_status.update(
                {
                    "scanning": True,
                    "indexed": 0,
                    "total": 0,
                    "added": 0,
                    "updated": 0,
                    "removed": 0,
                    "last_error": "",
                }
            )
            roots = [r for r in self.get_roots() if r["exists"]]
            discovered: dict[str, tuple[str, str, str, os.stat_result]] = {}

            for root in roots:
                root_path = Path(root["path"]).resolve()
                for dirpath, dirnames, filenames in os.walk(str(root_path)):
                    # Skip hidden cache/system folders inside roots.
                    dirnames[:] = [
                        d for d in dirnames
                        if not d.startswith(".") and d not in ("__pycache__",)
                    ]
                    for name in filenames:
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in ALL_MEDIA_EXTS:
                            continue
                        full = os.path.join(dirpath, name)
                        try:
                            st = os.stat(full)
                        except OSError:
                            continue
                        norm_key = os.path.normcase(os.path.abspath(full))
                        if norm_key in discovered:
                            continue
                        rel_dir = os.path.relpath(dirpath, str(root_path))
                        if rel_dir == ".":
                            rel_dir = ""
                        discovered[norm_key] = (os.path.abspath(full), str(root_path), rel_dir.replace("\\", "/"), st)

            with self._db_lock, self._connect() as conn:
                existing_rows = conn.execute(
                    "SELECT id, abs_path, size, mtime_ns FROM items"
                ).fetchall()
            existing = {
                os.path.normcase(r["abs_path"]): (r["id"], r["size"], r["mtime_ns"])
                for r in existing_rows
            }

            to_parse: list[tuple[str, str, str, os.stat_result, int | None]] = []
            for norm_key, (abs_path, root_path, rel_dir, st) in discovered.items():
                prev = existing.get(norm_key)
                if prev is None:
                    to_parse.append((abs_path, root_path, rel_dir, st, None))
                elif prev[1] != st.st_size or prev[2] != st.st_mtime_ns:
                    to_parse.append((abs_path, root_path, rel_dir, st, prev[0]))

            removed_ids = [
                prev[0] for norm_key, prev in existing.items() if norm_key not in discovered
            ]

            self._scan_status["total"] = len(to_parse)
            added = 0
            updated = 0
            now = time.time()

            def parse_one(entry: tuple[str, str, str, os.stat_result, int | None]) -> tuple[Any, ...]:
                abs_path, root_path, rel_dir, st, existing_id = entry
                kind = detect_kind(abs_path) or "image"
                raw = read_raw_metadata(abs_path, kind)
                norm = normalize_metadata(raw)
                filename = os.path.basename(abs_path)
                ext = os.path.splitext(filename)[1].lower()
                thumb_key = hashlib.sha1(
                    f"{abs_path}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", errors="ignore")
                ).hexdigest()
                raw_json = json.dumps(norm["raw"], ensure_ascii=False) if norm["raw"] is not None else None
                return (
                    existing_id,
                    abs_path,
                    root_path,
                    rel_dir,
                    filename,
                    ext,
                    kind,
                    st.st_size,
                    st.st_mtime_ns,
                    st.st_ctime_ns,
                    1 if norm["has_metadata"] else 0,
                    norm["prompt"],
                    norm["alt_prompt"],
                    norm["seed"],
                    norm["model_type"],
                    norm["model_label"],
                    norm["resolution"],
                    norm["steps"],
                    norm["cfg"],
                    norm["fps"],
                    norm["frames"],
                    norm["duration_s"],
                    norm["gen_time_s"],
                    norm["created_at"],
                    json.dumps(norm["loras"], ensure_ascii=False),
                    norm["loras_text"],
                    norm["loras_multipliers"],
                    raw_json,
                    thumb_key,
                    now,
                )

            batch: list[tuple[Any, ...]] = []
            if to_parse:
                workers = min(8, max(2, os.cpu_count() or 4))
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                    for row in pool.map(parse_one, to_parse):
                        batch.append(row)
                        self._scan_status["indexed"] += 1
                        if len(batch) >= 50:
                            a, u = self._upsert_batch(batch)
                            added += a
                            updated += u
                            batch.clear()
                if batch:
                    a, u = self._upsert_batch(batch)
                    added += a
                    updated += u

            if removed_ids:
                with self._db_lock, self._connect() as conn:
                    conn.executemany("DELETE FROM items WHERE id = ?", [(i,) for i in removed_ids])

            self._scan_status.update(
                {
                    "added": added,
                    "updated": updated,
                    "removed": len(removed_ids),
                    "last_scan_ts": time.time(),
                }
            )
            return self.scan_status()
        except Exception as exc:
            self._scan_status["last_error"] = str(exc)
            return self.scan_status()
        finally:
            self._scan_status["scanning"] = False
            self._scan_lock.release()

    def _upsert_batch(self, rows: list[tuple[Any, ...]]) -> tuple[int, int]:
        added = 0
        updated = 0
        with self._db_lock, self._connect() as conn:
            for row in rows:
                existing_id = row[0]
                data = row[1:]
                if existing_id is None:
                    conn.execute(
                        """
                        INSERT INTO items (
                            abs_path, root_path, rel_dir, filename, ext, kind,
                            size, mtime_ns, ctime_ns, has_metadata,
                            prompt, alt_prompt, seed, model_type, model_label,
                            resolution, steps, cfg, fps, frames, duration_s,
                            gen_time_s, created_at, loras_json, loras_text,
                            loras_multipliers, raw_json, thumb_key, indexed_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(abs_path) DO UPDATE SET
                            root_path=excluded.root_path,
                            rel_dir=excluded.rel_dir,
                            filename=excluded.filename,
                            ext=excluded.ext,
                            kind=excluded.kind,
                            size=excluded.size,
                            mtime_ns=excluded.mtime_ns,
                            ctime_ns=excluded.ctime_ns,
                            has_metadata=excluded.has_metadata,
                            prompt=excluded.prompt,
                            alt_prompt=excluded.alt_prompt,
                            seed=excluded.seed,
                            model_type=excluded.model_type,
                            model_label=excluded.model_label,
                            resolution=excluded.resolution,
                            steps=excluded.steps,
                            cfg=excluded.cfg,
                            fps=excluded.fps,
                            frames=excluded.frames,
                            duration_s=excluded.duration_s,
                            gen_time_s=excluded.gen_time_s,
                            created_at=excluded.created_at,
                            loras_json=excluded.loras_json,
                            loras_text=excluded.loras_text,
                            loras_multipliers=excluded.loras_multipliers,
                            raw_json=excluded.raw_json,
                            thumb_key=excluded.thumb_key,
                            indexed_at=excluded.indexed_at
                        """,
                        data,
                    )
                    added += 1
                else:
                    conn.execute(
                        """
                        UPDATE items SET
                            abs_path=?, root_path=?, rel_dir=?, filename=?, ext=?, kind=?,
                            size=?, mtime_ns=?, ctime_ns=?, has_metadata=?,
                            prompt=?, alt_prompt=?, seed=?, model_type=?, model_label=?,
                            resolution=?, steps=?, cfg=?, fps=?, frames=?, duration_s=?,
                            gen_time_s=?, created_at=?, loras_json=?, loras_text=?,
                            loras_multipliers=?, raw_json=?, thumb_key=?, indexed_at=?
                        WHERE id=?
                        """,
                        (*data, existing_id),
                    )
                    updated += 1
        return added, updated

    def _row_to_summary(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "abs_path": row["abs_path"],
            "root_path": row["root_path"],
            "rel_dir": row["rel_dir"],
            "filename": row["filename"],
            "ext": row["ext"],
            "kind": row["kind"],
            "size": row["size"],
            "mtime": row["mtime_ns"] / 1e9,
            "has_metadata": bool(row["has_metadata"]),
            "prompt": row["prompt"],
            "prompt_preview": row["prompt"][:180],
            "alt_prompt": row["alt_prompt"],
            "seed": row["seed"],
            "model_type": row["model_type"],
            "model_label": row["model_label"],
            "resolution": row["resolution"],
            "steps": row["steps"],
            "cfg": row["cfg"],
            "fps": row["fps"],
            "frames": row["frames"],
            "duration_s": row["duration_s"],
            "gen_time_s": row["gen_time_s"],
            "created_at": row["created_at"],
            "loras": json.loads(row["loras_json"] or "[]"),
            "loras_multipliers": row["loras_multipliers"],
            "rating": row["rating"],
            "pinned": bool(row["pinned"]),
            "tags": _parse_tags(row["tags_json"]),
            "notes": row["notes"],
            "thumb_key": row["thumb_key"],
        }

    def query_items(
        self,
        *,
        q: str = "",
        kind: str = "",
        model: str = "",
        root: str = "",
        rel_dir: str = "",
        min_rating: int = 0,
        pinned_only: bool = False,
        has_meta: str = "",
        sort: str = "newest",
        offset: int = 0,
        limit: int = 120,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        joins = ""

        fts_query = _fts_quote(q)
        if fts_query:
            joins = "JOIN items_fts ON items_fts.rowid = items.id"
            clauses.append("items_fts MATCH ?")
            params.append(fts_query)

        if kind in ("image", "video", "audio", "3d"):
            clauses.append("items.kind = ?")
            params.append(kind)
        if model:
            clauses.append("items.model_type = ?")
            params.append(model)
        if root:
            clauses.append("lower(items.root_path) = lower(?)")
            params.append(str(Path(root).resolve()))
        if rel_dir == "__ROOT__":
            clauses.append("items.rel_dir = ''")
        elif rel_dir:
            clauses.append("items.rel_dir = ?")
            params.append(rel_dir)
        if min_rating > 0:
            clauses.append("items.rating >= ?")
            params.append(int(min_rating))
        if pinned_only:
            clauses.append("items.pinned = 1")
        if has_meta == "yes":
            clauses.append("items.has_metadata = 1")
        elif has_meta == "no":
            clauses.append("items.has_metadata = 0")

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        order_map = {
            "newest": "items.pinned DESC, items.mtime_ns DESC",
            "oldest": "items.pinned DESC, items.mtime_ns ASC",
            "name": "items.pinned DESC, lower(items.filename) ASC",
            "model": "items.pinned DESC, lower(items.model_label) ASC, items.mtime_ns DESC",
            "rating": "items.rating DESC, items.pinned DESC, items.mtime_ns DESC",
            "duration": "COALESCE(items.duration_s, 0) DESC, items.mtime_ns DESC",
            "size": "items.size DESC",
        }
        order_sql = order_map.get(sort, order_map["newest"])
        safe_limit = max(1, min(500, int(limit)))
        safe_offset = max(0, int(offset))

        with self._db_lock, self._connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM items {joins} {where_sql}", params
            ).fetchone()[0]
            rows = conn.execute(
                f"""
                SELECT items.id, items.abs_path, items.root_path, items.rel_dir, items.filename,
                       items.ext, items.kind, items.size, items.mtime_ns, items.has_metadata,
                       items.prompt, items.alt_prompt, items.seed, items.model_type, items.model_label,
                       items.resolution, items.steps, items.cfg, items.fps, items.frames,
                       items.duration_s, items.gen_time_s, items.created_at, items.loras_json,
                       items.loras_multipliers, items.rating, items.pinned, items.tags_json,
                       items.notes, items.thumb_key
                FROM items {joins} {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                (*params, safe_limit, safe_offset),
            ).fetchall()

            kind_counts = {
                r["kind"]: r["cnt"]
                for r in conn.execute("SELECT kind, COUNT(*) AS cnt FROM items GROUP BY kind").fetchall()
            }
            models = [
                {"value": r["model_type"], "label": r["model_label"] or r["model_type"], "count": r["cnt"]}
                for r in conn.execute(
                    """
                    SELECT model_type, MAX(model_label) AS model_label, COUNT(*) AS cnt
                    FROM items WHERE model_type != ''
                    GROUP BY model_type
                    ORDER BY cnt DESC, lower(model_type) ASC
                    """
                ).fetchall()
            ]
            dirs = [
                {"root_path": r["root_path"], "rel_dir": r["rel_dir"], "count": r["cnt"]}
                for r in conn.execute(
                    """
                    SELECT root_path, rel_dir, COUNT(*) AS cnt
                    FROM items
                    GROUP BY root_path, rel_dir
                    ORDER BY lower(root_path) ASC, lower(rel_dir) ASC
                    """
                ).fetchall()
            ]

        return {
            "total": total,
            "offset": safe_offset,
            "limit": safe_limit,
            "items": [self._row_to_summary(r) for r in rows],
            "facets": {
                "kinds": kind_counts,
                "models": models,
                "dirs": dirs,
            },
            "scan": self.scan_status(),
        }

    def get_item(self, item_id: int, include_raw: bool = True) -> dict[str, Any] | None:
        with self._db_lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (int(item_id),)).fetchone()
        if not row:
            return None
        data = self._row_to_summary(row)
        if include_raw:
            raw = json.loads(row["raw_json"]) if row["raw_json"] else None
            data["raw"] = raw
            data["available_groups"] = self._available_groups(raw) if isinstance(raw, dict) else []
        return data

    def _available_groups(self, raw: dict[str, Any]) -> list[str]:
        from .metadata_reader import REUSE_FIELD_GROUPS

        available: list[str] = []
        for group, keys in REUSE_FIELD_GROUPS.items():
            if any(k in raw and raw[k] not in (None, "", []) for k in keys):
                available.append(group)
        return available

    def _thumb_lock_for(self, key: str) -> threading.Lock:
        with self._thumb_locks_guard:
            lock = self._thumb_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._thumb_locks[key] = lock
            return lock

    def get_or_create_thumb(self, item_id: int) -> Path | None:
        item = self.get_item(item_id, include_raw=False)
        if not item:
            return None
        src = Path(item["abs_path"])
        if not src.is_file() or not self.is_path_allowed(src):
            return None
        if item["kind"] not in ("image", "video"):
            return None

        thumb_key = item["thumb_key"]
        thumb_path = self.thumbs_dir / f"{thumb_key}.webp"
        if thumb_path.is_file():
            return thumb_path

        with self._thumb_lock_for(thumb_key):
            if thumb_path.is_file():
                return thumb_path
            tmp_path = self.thumbs_dir / f"{thumb_key}.{uuid.uuid4().hex}.tmp.webp"
            try:
                if item["kind"] == "image":
                    with Image.open(str(src)) as im:
                        im = ImageOps.exif_transpose(im)
                        im.thumbnail((360, 360), Image.Resampling.LANCZOS)
                        if im.mode not in ("RGB", "RGBA"):
                            im = im.convert("RGB")
                        im.save(str(tmp_path), format="WEBP", quality=80, method=4)
                else:
                    ffmpeg = _resolve_ffmpeg()
                    if not ffmpeg:
                        return None
                    extracted = False
                    for ss in ("0.5", "0"):
                        proc = subprocess.run(
                            [
                                ffmpeg, "-y", "-v", "error",
                                "-ss", ss,
                                "-i", str(src),
                                "-frames:v", "1",
                                "-vf", "scale=360:360:force_original_aspect_ratio=decrease",
                                "-f", "webp",
                                "-quality", "78",
                                str(tmp_path),
                            ],
                            capture_output=True,
                            timeout=15,
                        )
                        if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                            extracted = True
                            break
                    if not extracted:
                        return None
                os.replace(tmp_path, thumb_path)
                return thumb_path
            except Exception:
                return None
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    def update_curation(
        self,
        item_id: int,
        *,
        rating: int | None = None,
        pinned: bool | None = None,
        tags: list[str] | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        with self._db_lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (int(item_id),)).fetchone()
            if not row:
                raise KeyError("Item not found.")
            new_rating = max(0, min(5, int(rating))) if rating is not None else row["rating"]
            new_pinned = (1 if pinned else 0) if pinned is not None else row["pinned"]
            new_tags = _parse_tags(tags) if tags is not None else _parse_tags(row["tags_json"])
            new_notes = str(notes)[:4000] if notes is not None else row["notes"]
            conn.execute(
                """
                UPDATE items SET rating=?, pinned=?, tags_json=?, tags_text=?, notes=?
                WHERE id=?
                """,
                (new_rating, new_pinned, json.dumps(new_tags, ensure_ascii=False), " ".join(new_tags), new_notes, int(item_id)),
            )
        updated = self.get_item(item_id, include_raw=True)
        assert updated is not None
        return updated

    def rename_item(self, item_id: int, new_name: str) -> dict[str, Any]:
        item = self.get_item(item_id, include_raw=False)
        if not item:
            raise KeyError("Item not found.")
        src = Path(item["abs_path"]).resolve()
        if not self.is_path_allowed(src):
            raise PermissionError("File is outside configured vault roots.")
        if not src.is_file():
            raise FileNotFoundError("Source file no longer exists.")

        stem = str(new_name or "").strip()
        # Strip matching extension if the user included it.
        if stem.lower().endswith(src.suffix.lower()):
            stem = stem[: -len(src.suffix)].strip()
        stem = stem.rstrip(". ")
        if not stem or stem in (".", "..") or INVALID_WIN_CHARS.search(stem):
            raise ValueError("Invalid filename. Avoid / \\ : * ? \" < > | characters.")
        if stem.upper() in RESERVED_WIN_NAMES:
            raise ValueError(f"Reserved filename: {stem}")
        if len(stem) > 180:
            raise ValueError("Filename is too long (max 180 characters).")

        dst = (src.parent / f"{stem}{src.suffix}").resolve()
        if dst.parent != src.parent:
            raise ValueError("Rename cannot move files across directories.")
        if dst == src:
            return self.get_item(item_id, include_raw=True)  # type: ignore[return-value]
        # Allow case-only rename on Windows; reject overwriting a different file.
        if dst.exists() and os.path.normcase(str(dst)) != os.path.normcase(str(src)):
            raise FileExistsError(f"A file named '{dst.name}' already exists.")

        sidecar_src = src.with_suffix(".json")
        sidecar_dst = dst.with_suffix(".json")
        if os.name == "nt" and os.path.normcase(str(dst)) == os.path.normcase(str(src)):
            tmp = src.parent / f".vault_tmp_{uuid.uuid4().hex}{src.suffix}"
            os.rename(src, tmp)
            os.rename(tmp, dst)
        else:
            os.rename(src, dst)

        if sidecar_src.is_file() and (not sidecar_dst.exists() or os.path.normcase(str(sidecar_dst)) == os.path.normcase(str(sidecar_src))):
            try:
                os.rename(sidecar_src, sidecar_dst)
            except OSError:
                pass

        with self._db_lock, self._connect() as conn:
            conn.execute(
                "UPDATE items SET abs_path=?, filename=? WHERE id=?",
                (str(dst), dst.name, int(item_id)),
            )
        updated = self.get_item(item_id, include_raw=True)
        assert updated is not None
        return updated

    def delete_items(self, item_ids: list[int]) -> dict[str, Any]:
        targets: list[tuple[int, Path, str]] = []
        skipped: list[dict[str, Any]] = []
        for raw_id in item_ids:
            item = self.get_item(int(raw_id), include_raw=False)
            if not item:
                skipped.append({"id": raw_id, "error": "Not found"})
                continue
            src = Path(item["abs_path"]).resolve()
            if not self.is_path_allowed(src):
                skipped.append({"id": raw_id, "error": "Outside vault roots"})
                continue
            targets.append((item["id"], src, item["thumb_key"]))

        to_recycle: list[str] = []
        for _, src, _ in targets:
            to_recycle.append(str(src))
            sidecar = src.with_suffix(".json")
            if sidecar.is_file():
                to_recycle.append(str(sidecar))

        deleted_paths, errors = self._recycle_fn(to_recycle)
        deleted_norm = {os.path.normcase(os.path.abspath(p)) for p in deleted_paths}

        removed_ids: list[int] = []
        with self._db_lock, self._connect() as conn:
            for item_id, src, thumb_key in targets:
                if os.path.normcase(str(src)) in deleted_norm:
                    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
                    removed_ids.append(item_id)
                    thumb_path = self.thumbs_dir / f"{thumb_key}.webp"
                    if thumb_path.is_file():
                        try:
                            thumb_path.unlink()
                        except OSError:
                            pass

        return {
            "deleted_ids": removed_ids,
            "errors": [*skipped, *errors],
        }

    def stage_reuse_payload(self, item_id: int, fields: list[str] | None = None) -> dict[str, Any]:
        """Return either the source file path (full load) or a staged partial JSON path."""
        item = self.get_item(item_id, include_raw=True)
        if not item:
            raise KeyError("Item not found.")
        src = Path(item["abs_path"]).resolve()
        if not self.is_path_allowed(src) or not src.is_file():
            raise FileNotFoundError("Source file is missing or outside vault roots.")
        raw = item.get("raw")
        if not isinstance(raw, dict):
            raise ValueError("This file has no reusable WanGP settings metadata.")

        # Full load sends the real media file so WanGP also extracts embedded source images.
        if not fields or "all" in fields:
            return {"mode": "full", "path": str(src), "filename": src.name, "fields": ["all"]}

        selected = extract_selected_fields(raw, fields)
        if not selected:
            raise ValueError("None of the selected fields exist in this file's metadata.")

        self._cleanup_staging()
        stage_file = self.staging_dir / f"reuse_{item_id}_{uuid.uuid4().hex[:10]}.json"
        payload = {
            "_vault_partial": True,
            "source_path": str(src),
            "source_filename": src.name,
            "source_model_type": str(raw.get("model_type") or raw.get("base_model_type") or ""),
            "switch_model": "model" in fields,
            "fields": selected,
            "groups": fields,
        }
        stage_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "mode": "partial",
            "path": str(stage_file.resolve()),
            "filename": src.name,
            "groups": fields,
            "keys": list(selected.keys()),
        }

    def render_frame_png_bytes(self, item_id: int, timestamp_s: float) -> tuple[bytes, str]:
        """Extract a single full-resolution PNG frame at timestamp_s in memory."""
        item = self.get_item(item_id, include_raw=False)
        if not item:
            raise KeyError("Item not found.")
        if item["kind"] != "video":
            raise ValueError("Frame extraction is only supported for video files.")
        src = Path(item["abs_path"]).resolve()
        if not self.is_path_allowed(src) or not src.is_file():
            raise FileNotFoundError("Source video is missing or outside vault roots.")
        ffmpeg = _resolve_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not available.")

        ts = max(0.0, float(timestamp_s or 0.0))
        proc = subprocess.run(
            [
                ffmpeg, "-v", "error",
                "-i", str(src),
                "-ss", f"{ts:.3f}",
                "-frames:v", "1",
                "-f", "image2pipe",
                "-vcodec", "png",
                "-",
            ],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            # Fallback to fast input-seek for edge timestamps near EOF.
            proc = subprocess.run(
                [
                    ffmpeg, "-v", "error",
                    "-sseof", "-0.05",
                    "-i", str(src),
                    "-frames:v", "1",
                    "-f", "image2pipe",
                    "-vcodec", "png",
                    "-",
                ],
                capture_output=True,
                timeout=30,
            )
        if proc.returncode != 0 or not proc.stdout:
            err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
            raise RuntimeError(err or "Failed to extract frame from video.")

        label = f"{ts:.2f}".replace(".", "_")
        download_name = f"{src.stem}_frame_{label}s.png"
        return proc.stdout, download_name

    def extract_frame_to_disk(self, item_id: int, timestamp_s: float) -> dict[str, Any]:
        """Save a full-resolution PNG frame next to the source video and index it."""
        item = self.get_item(item_id, include_raw=False)
        if not item:
            raise KeyError("Item not found.")
        src = Path(item["abs_path"]).resolve()
        png_bytes, suggested_name = self.render_frame_png_bytes(item_id, timestamp_s)

        base_stem = Path(suggested_name).stem
        out_path = src.parent / f"{base_stem}.png"
        counter = 2
        while out_path.exists():
            out_path = src.parent / f"{base_stem}_{counter}.png"
            counter += 1

        out_path.write_bytes(png_bytes)
        st = os.stat(out_path)
        thumb_key = hashlib.sha1(
            f"{out_path}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", errors="ignore")
        ).hexdigest()
        rel_dir = item["rel_dir"]
        row = (
            None,
            str(out_path),
            item["root_path"],
            rel_dir,
            out_path.name,
            ".png",
            "image",
            st.st_size,
            st.st_mtime_ns,
            st.st_ctime_ns,
            0,
            "",
            "",
            "",
            "",
            "",
            "",
            None,
            None,
            None,
            None,
            None,
            None,
            "",
            "[]",
            "",
            "",
            None,
            thumb_key,
            time.time(),
        )
        self._upsert_batch([row])
        with self._db_lock, self._connect() as conn:
            new_row = conn.execute("SELECT id FROM items WHERE abs_path = ?", (str(out_path),)).fetchone()
        new_item = self.get_item(int(new_row["id"]), include_raw=True) if new_row else None
        return {"path": str(out_path), "filename": out_path.name, "item": new_item}

    def _validate_trim_range(self, item_id: int, start_s: float, end_s: float) -> tuple[dict[str, Any], Path, float, float, str]:
        item = self.get_item(item_id, include_raw=False)
        if not item:
            raise KeyError("Item not found.")
        if item["kind"] not in ("video", "audio"):
            raise ValueError("Trimming is only supported for video and audio files.")
        src = Path(item["abs_path"]).resolve()
        if not self.is_path_allowed(src) or not src.is_file():
            raise FileNotFoundError("Source media is missing or outside vault roots.")
        s = max(0.0, float(start_s or 0.0))
        e = float(end_s or 0.0)
        if e <= s or (e - s) < 0.05:
            raise ValueError("End time must be at least 0.05s after start time.")
        if item["kind"] == "video":
            ext = src.suffix.lower() if src.suffix.lower() in (".mp4", ".mov", ".mkv") else ".mp4"
        else:
            ext = src.suffix.lower()
        return item, src, s, e, ext

    def _run_ffmpeg_trim(self, src: Path, kind: str, start_s: float, end_s: float, out_path: Path) -> None:
        ffmpeg = _resolve_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not available.")
        if kind == "video":
            cmd = [
                ffmpeg, "-y", "-v", "error",
                "-i", str(src),
                "-ss", f"{start_s:.3f}",
                "-to", f"{end_s:.3f}",
                "-map_metadata", "0",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "18",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-movflags", "+faststart",
                str(out_path),
            ]
        else:
            cmd = [
                ffmpeg, "-y", "-v", "error",
                "-i", str(src),
                "-ss", f"{start_s:.3f}",
                "-to", f"{end_s:.3f}",
                "-map_metadata", "0",
                str(out_path),
            ]
        proc = subprocess.run(cmd, capture_output=True, timeout=180)
        if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
            raise RuntimeError(err or "Failed to trim clip.")

        # Preserve WanGP's custom WAV RIFF json chunk if available.
        if kind == "audio" and src.suffix.lower() == ".wav" and out_path.suffix.lower() == ".wav":
            try:
                raw_meta = read_raw_metadata(str(src), "audio")
                if isinstance(raw_meta, dict):
                    from shared.utils.audio_metadata import write_wav_text_chunk

                    write_wav_text_chunk(str(out_path), str(out_path), json.dumps(raw_meta, ensure_ascii=False))
            except Exception:
                pass

    def _trim_suggested_name(self, src: Path, start_s: float, end_s: float, ext: str) -> str:
        s_lbl = f"{start_s:.2f}".replace(".", "_")
        e_lbl = f"{end_s:.2f}".replace(".", "_")
        return f"{src.stem}_trim_{s_lbl}s-{e_lbl}s{ext}"

    def render_trim_to_temp(self, item_id: int, start_s: float, end_s: float) -> tuple[Path, str]:
        """Trim a segment into a temporary staging file for download."""
        item, src, s, e, ext = self._validate_trim_range(item_id, start_s, end_s)
        suggested = self._trim_suggested_name(src, s, e, ext)
        tmp_path = self.staging_dir / f"trim_{item_id}_{uuid.uuid4().hex[:10]}{ext}"
        try:
            self._run_ffmpeg_trim(src, item["kind"], s, e, tmp_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
        return tmp_path, suggested

    def trim_clip_to_disk(self, item_id: int, start_s: float, end_s: float) -> dict[str, Any]:
        """Trim a video/audio clip next to the source (CPU-only, no overwrite) and index it."""
        item, src, s, e, ext = self._validate_trim_range(item_id, start_s, end_s)
        suggested = self._trim_suggested_name(src, s, e, ext)
        base_stem = Path(suggested).stem
        out_path = src.parent / f"{base_stem}{ext}"
        counter = 2
        while out_path.exists():
            out_path = src.parent / f"{base_stem}_{counter}{ext}"
            counter += 1

        tmp_path = src.parent / f".vault_trim_{uuid.uuid4().hex[:10]}{ext}"
        try:
            self._run_ffmpeg_trim(src, item["kind"], s, e, tmp_path)
            os.replace(tmp_path, out_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        st = os.stat(out_path)
        raw = read_raw_metadata(str(out_path), item["kind"])
        norm = normalize_metadata(raw)
        # Keep duration aligned to the trimmed segment rather than the source's metadata field.
        norm["duration_s"] = round(e - s, 2)
        thumb_key = hashlib.sha1(
            f"{out_path}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", errors="ignore")
        ).hexdigest()
        raw_json = json.dumps(norm["raw"], ensure_ascii=False) if norm["raw"] is not None else None
        row = (
            None,
            str(out_path),
            item["root_path"],
            item["rel_dir"],
            out_path.name,
            ext,
            item["kind"],
            st.st_size,
            st.st_mtime_ns,
            st.st_ctime_ns,
            1 if norm["has_metadata"] else 0,
            norm["prompt"],
            norm["alt_prompt"],
            norm["seed"],
            norm["model_type"],
            norm["model_label"],
            norm["resolution"],
            norm["steps"],
            norm["cfg"],
            norm["fps"],
            norm["frames"],
            norm["duration_s"],
            norm["gen_time_s"],
            norm["created_at"],
            json.dumps(norm["loras"], ensure_ascii=False),
            norm["loras_text"],
            norm["loras_multipliers"],
            raw_json,
            thumb_key,
            time.time(),
        )
        self._upsert_batch([row])
        with self._db_lock, self._connect() as conn:
            new_row = conn.execute("SELECT id FROM items WHERE abs_path = ?", (str(out_path),)).fetchone()
        new_item = self.get_item(int(new_row["id"]), include_raw=True) if new_row else None
        return {"path": str(out_path), "filename": out_path.name, "item": new_item}
