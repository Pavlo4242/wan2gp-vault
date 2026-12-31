"""FastAPI web application for Media Vault (mounted by WanGP at /vault/)."""
from __future__ import annotations

import json
import mimetypes
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .vault_core import VaultCore

WEB_DIR = Path(__file__).with_name("web")
ASSET_RE = re.compile(r"(?:js|css)/[\w.-]+\.(?:js|css)|[\w.-]+\.(?:svg|png|css|js)")


class RenameRequest(BaseModel):
    new_name: str = Field(min_length=1, max_length=220)


class DeleteRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)


class CurationRequest(BaseModel):
    rating: int | None = Field(default=None, ge=0, le=5)
    pinned: bool | None = None
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=4000)


class ReuseRequest(BaseModel):
    fields: list[str] | None = None


class ExtractFrameRequest(BaseModel):
    timestamp_s: float = Field(default=0.0, ge=0.0)


class TrimRequest(BaseModel):
    start_s: float = Field(default=0.0, ge=0.0)
    end_s: float = Field(gt=0.0)


class RootRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024)


class WorkspaceToggleRequest(BaseModel):
    enabled: bool


def create_app(vault: VaultCore, *, title: str = "Media Vault") -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        vault.start_scan_async()
        yield

    app = FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.get("/assets/{asset_path:path}")
    async def asset(asset_path: str) -> FileResponse:
        if not ASSET_RE.fullmatch(asset_path):
            raise HTTPException(404, "Asset not found")
        target = (WEB_DIR / asset_path).resolve()
        if not target.is_relative_to(WEB_DIR.resolve()) or not target.is_file():
            raise HTTPException(404, "Asset not found")
        media_type, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            media_type = "text/javascript"
        return FileResponse(target, media_type=media_type, headers={"Cache-Control": "no-cache"})

    @app.get("/api/items")
    async def list_items(
        q: str = "",
        kind: str = "",
        model: str = "",
        root: str = "",
        rel_dir: str = "",
        min_rating: int = Query(0, ge=0, le=5),
        pinned_only: bool = False,
        has_meta: str = "",
        sort: str = "newest",
        offset: int = Query(0, ge=0),
        limit: int = Query(120, ge=1, le=500),
    ) -> dict[str, Any]:
        return await run_in_threadpool(
            vault.query_items,
            q=q,
            kind=kind,
            model=model,
            root=root,
            rel_dir=rel_dir,
            min_rating=min_rating,
            pinned_only=pinned_only,
            has_meta=has_meta,
            sort=sort,
            offset=offset,
            limit=limit,
        )

    @app.get("/api/items/{item_id}")
    async def get_item(item_id: int) -> dict[str, Any]:
        item = await run_in_threadpool(vault.get_item, item_id, True)
        if not item:
            raise HTTPException(404, "Item not found")
        return item

    @app.get("/api/items/{item_id}/thumb")
    async def get_thumb(item_id: int) -> Response:
        thumb = await run_in_threadpool(vault.get_or_create_thumb, item_id)
        if not thumb or not thumb.is_file():
            raise HTTPException(404, "Thumbnail unavailable")
        etag = f'"{thumb.stem}"'
        return FileResponse(
            thumb,
            media_type="image/webp",
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "ETag": etag,
            },
        )

    @app.get("/api/items/{item_id}/media")
    async def get_media(item_id: int) -> FileResponse:
        item = await run_in_threadpool(vault.get_item, item_id, False)
        if not item:
            raise HTTPException(404, "Item not found")
        path = Path(item["abs_path"]).resolve()
        if not vault.is_path_allowed(path) or not path.is_file():
            raise HTTPException(404, "Media file not found")
        media_type, _ = mimetypes.guess_type(str(path))
        return FileResponse(
            path,
            media_type=media_type or "application/octet-stream",
            filename=path.name,
            content_disposition_type="inline",
        )

    @app.get("/api/items/{item_id}/json")
    async def download_json(item_id: int) -> Response:
        item = await run_in_threadpool(vault.get_item, item_id, True)
        if not item or not isinstance(item.get("raw"), dict):
            raise HTTPException(404, "No metadata available")
        payload = json.dumps(item["raw"], ensure_ascii=False, indent=2)
        stem = Path(item["filename"]).stem
        safe_stem = re.sub(r"[^\w.-]+", "_", stem)[:80] or "settings"
        return Response(
            content=payload,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{safe_stem}.json"'},
        )

    @app.post("/api/items/{item_id}/rename")
    async def rename_item(item_id: int, req: RenameRequest) -> dict[str, Any]:
        try:
            return await run_in_threadpool(vault.rename_item, item_id, req.new_name)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc))
        except FileExistsError as exc:
            raise HTTPException(409, str(exc))
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/items/delete")
    async def delete_items(req: DeleteRequest) -> dict[str, Any]:
        return await run_in_threadpool(vault.delete_items, req.ids)

    @app.patch("/api/items/{item_id}/curation")
    async def update_curation(item_id: int, req: CurationRequest) -> dict[str, Any]:
        try:
            return await run_in_threadpool(
                vault.update_curation,
                item_id,
                rating=req.rating,
                pinned=req.pinned,
                tags=req.tags,
                notes=req.notes,
            )
        except KeyError as exc:
            raise HTTPException(404, str(exc))

    @app.post("/api/items/{item_id}/reuse")
    async def stage_reuse(item_id: int, req: ReuseRequest) -> dict[str, Any]:
        try:
            return await run_in_threadpool(vault.stage_reuse_payload, item_id, req.fields)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/items/{item_id}/frame")
    async def get_frame_png(
        item_id: int,
        t: float = Query(0.0, ge=0.0),
        download: bool = False,
    ) -> Response:
        try:
            png_bytes, filename = await run_in_threadpool(vault.render_frame_png_bytes, item_id, t)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(500, str(exc))
        headers = {"Cache-Control": "no-store"}
        if download:
            safe_name = re.sub(r"[^\w.-]+", "_", filename)[:120] or "frame.png"
            headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
        return Response(content=png_bytes, media_type="image/png", headers=headers)

    @app.post("/api/items/{item_id}/extract-frame")
    async def extract_frame(item_id: int, req: ExtractFrameRequest) -> dict[str, Any]:
        try:
            return await run_in_threadpool(vault.extract_frame_to_disk, item_id, req.timestamp_s)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(500, str(exc))

    @app.get("/api/items/{item_id}/trim")
    async def download_trim(
        item_id: int,
        start: float = Query(0.0, ge=0.0),
        end: float = Query(..., gt=0.0),
    ) -> FileResponse:
        try:
            tmp_path, filename = await run_in_threadpool(vault.render_trim_to_temp, item_id, start, end)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(500, str(exc))
        media_type, _ = mimetypes.guess_type(str(tmp_path))
        safe_name = re.sub(r"[^\w.-]+", "_", filename)[:140] or f"trim{tmp_path.suffix}"
        return FileResponse(
            tmp_path,
            media_type=media_type or "application/octet-stream",
            filename=safe_name,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(lambda p=tmp_path: p.unlink(missing_ok=True)),
        )

    @app.post("/api/items/{item_id}/trim")
    async def trim_clip(item_id: int, req: TrimRequest) -> dict[str, Any]:
        try:
            return await run_in_threadpool(vault.trim_clip_to_disk, item_id, req.start_s, req.end_s)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(500, str(exc))

    @app.get("/api/roots")
    async def get_roots() -> dict[str, Any]:
        cfg = vault.load_config()
        return {
            "roots": vault.get_roots(),
            "include_workspaces": bool(cfg.get("include_workspaces", True)),
        }

    @app.post("/api/roots")
    async def add_root(req: RootRequest) -> dict[str, Any]:
        try:
            result = await run_in_threadpool(vault.add_custom_folder, req.path)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        vault.start_scan_async()
        return result

    @app.delete("/api/roots")
    async def remove_root(path: str = Query(..., min_length=1)) -> dict[str, Any]:
        result = await run_in_threadpool(vault.remove_custom_folder, path)
        return result

    @app.post("/api/roots/workspaces")
    async def toggle_workspaces(req: WorkspaceToggleRequest) -> dict[str, Any]:
        result = await run_in_threadpool(vault.set_include_workspaces, req.enabled)
        vault.start_scan_async()
        return result

    @app.post("/api/scan")
    async def trigger_scan() -> JSONResponse:
        started = vault.start_scan_async()
        return JSONResponse({"started": started, "scan": vault.scan_status()})

    @app.get("/api/scan/status")
    async def scan_status() -> dict[str, Any]:
        return vault.scan_status()

    return app
