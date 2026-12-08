# FluxDL-Web/server.py
"""FastAPI cross-platform server for FluxDL Web (PC, Android, and iOS Safari PWA)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import mimetypes
import os
import re
import socket
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from media_core import find_ffmpeg, probe_media, search_youtube
from web_engine import CURL_EXE, WebDownloadEngine, sanitize_client_id

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

engine = WebDownloadEngine()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    engine.shutdown()


app = FastAPI(title="FluxDL Web Studio", version="3.0.0", lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _get_client(request: Request, x_flux_client: str | None = None, client_q: str | None = None) -> str:
    return sanitize_client_id(x_flux_client or client_q or request.headers.get("X-Flux-Client") or "default")


class DirectDownloadReq(BaseModel):
    url: str
    threads: int = 0
    auto_categorize: bool = True
    media_folders: bool = True
    song_mood_folders: bool = True


class MediaProbeReq(BaseModel):
    url: str
    expected_platform: str | None = None
    cookies_txt: str = ""


class MediaSearchReq(BaseModel):
    query: str
    limit: int = 8


class MediaDownloadReq(BaseModel):
    url: str
    media_type: str
    quality: int
    title: str = ""
    est_bytes: int = 0
    threads: int = 0
    platform: str | None = None
    song_mood: str = "auto"
    search_query: str = ""
    auto_categorize: bool = True
    media_folders: bool = True
    song_mood_folders: bool = True
    cookies_txt: str = ""


class BulkReq(BaseModel):
    action: str


@app.api_route("/", methods=["GET", "HEAD"])
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="UI missing")
    return FileResponse(str(index_path), media_type="text/html; charset=utf-8")


@app.get("/manifest.webmanifest")
def serve_manifest() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "manifest.webmanifest"), media_type="application/manifest+json")


@app.get("/sw.js")
def serve_sw() -> FileResponse:
    resp = FileResponse(str(STATIC_DIR / "sw.js"), media_type="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.api_route("/api/health", methods=["GET", "HEAD"])
def api_health() -> dict[str, Any]:
    ff, _ = find_ffmpeg()
    return {
        "ok": True,
        "ffmpeg": bool(ff),
        "curl": bool(CURL_EXE),
        "yt_dlp_version": getattr(yt_dlp.version, "__version__", "unknown"),
    }


@app.get("/api/state")
def api_state(request: Request, client: str = Query(default=""), x_flux_client: str | None = Header(default=None)) -> dict[str, Any]:
    cid = _get_client(request, x_flux_client, client)
    return engine.get_snapshot(cid)


@app.get("/api/stream")
async def api_stream(request: Request, client: str = Query(default="default")) -> StreamingResponse:
    cid = sanitize_client_id(client)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=16)

    def push(snap: dict[str, Any]) -> None:
        payload = json.dumps(snap)

        def enqueue() -> None:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass

        loop.call_soon_threadsafe(enqueue)

    engine.add_listener(cid, push)

    async def event_gen():
        try:
            yield f"data: {json.dumps(engine.get_snapshot(cid))}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {data}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            engine.remove_listener(cid, push)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.post("/api/downloads")
def api_add_direct(
    req: DirectDownloadReq,
    request: Request,
    x_flux_client: str | None = Header(default=None),
) -> dict[str, Any]:
    cid = _get_client(request, x_flux_client)
    return engine.add_direct_download(
        cid,
        req.url,
        threads=req.threads,
        auto_categorize=req.auto_categorize,
        media_folders=req.media_folders,
        song_mood_folders=req.song_mood_folders,
    )


@app.post("/api/media/probe")
def api_probe_media(req: MediaProbeReq) -> dict[str, Any]:
    return probe_media(req.url, expected_platform=req.expected_platform, cookies_txt=req.cookies_txt)


@app.post("/api/media/search")
def api_search_youtube(req: MediaSearchReq) -> dict[str, Any]:
    return search_youtube(req.query, limit=req.limit)


@app.post("/api/media/download")
def api_add_media(
    req: MediaDownloadReq,
    request: Request,
    x_flux_client: str | None = Header(default=None),
) -> dict[str, Any]:
    cid = _get_client(request, x_flux_client)
    return engine.add_media_download(
        cid,
        req.url,
        req.media_type,
        req.quality,
        title_hint=req.title,
        est_bytes=req.est_bytes,
        threads=req.threads,
        platform=req.platform,
        song_mood=req.song_mood,
        search_query=req.search_query,
        auto_categorize=req.auto_categorize,
        media_folders=req.media_folders,
        song_mood_folders=req.song_mood_folders,
        cookies_txt=req.cookies_txt,
    )


@app.post("/api/jobs/{item_id}/pause")
def api_pause_job(item_id: str, request: Request, x_flux_client: str | None = Header(default=None)) -> dict[str, Any]:
    return engine.pause(_get_client(request, x_flux_client), item_id)


@app.post("/api/jobs/{item_id}/resume")
def api_resume_job(item_id: str, request: Request, x_flux_client: str | None = Header(default=None)) -> dict[str, Any]:
    return engine.resume(_get_client(request, x_flux_client), item_id)


@app.delete("/api/jobs/{item_id}")
def api_delete_job(item_id: str, request: Request, x_flux_client: str | None = Header(default=None)) -> dict[str, Any]:
    return engine.remove(_get_client(request, x_flux_client), item_id)


@app.post("/api/jobs/bulk")
def api_bulk_jobs(req: BulkReq, request: Request, x_flux_client: str | None = Header(default=None)) -> dict[str, Any]:
    count = engine.bulk_action(_get_client(request, x_flux_client), req.action)
    return {"ok": True, "count": count}


def _content_disposition_header(filename: str) -> str:
    ascii_name = re.sub(r"[^a-zA-Z0-9._() -]+", "_", filename).strip() or "FluxDL_file"
    utf8_quoted = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_quoted}"


def _ranged_file_response(file_path: Path, download_name: str, request: Request) -> Response:
    file_size = file_path.stat().st_size
    mime_type, _ = mimetypes.guess_type(download_name)
    media_type = mime_type or "application/octet-stream"
    cd_val = _content_disposition_header(download_name)

    range_header = request.headers.get("range")
    if not range_header:
        def full_iter():
            with open(file_path, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(
            full_iter(),
            status_code=200,
            media_type=media_type,
            headers={
                "Content-Length": str(file_size),
                "Accept-Ranges": "bytes",
                "Content-Disposition": cd_val,
                "Cache-Control": "no-store",
            },
        )

    m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
    if not m or file_size == 0:
        raise HTTPException(status_code=416, detail="Invalid Range")

    start_s, end_s = m.group(1), m.group(2)
    if start_s == "" and end_s == "":
        raise HTTPException(status_code=416, detail="Empty Range")
    if start_s == "":
        suffix = int(end_s)
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
        end = min(end, file_size - 1)

    if start > end or start >= file_size:
        raise HTTPException(status_code=416, detail="Range Not Satisfiable")

    length = end - start + 1

    def ranged_iter():
        remaining = length
        with open(file_path, "rb") as f:
            f.seek(start)
            while remaining > 0:
                chunk = f.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        ranged_iter(),
        status_code=206,
        media_type=media_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Disposition": cd_val,
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/jobs/{item_id}/file")
def api_download_job_file(
    item_id: str,
    request: Request,
    client: str = Query(default=""),
    x_flux_client: str | None = Header(default=None),
) -> Response:
    cid = _get_client(request, x_flux_client, client)
    item = engine.get_item(cid, item_id)
    if not item or item.status != "done" or not item.dest_path:
        raise HTTPException(status_code=404, detail="File not ready or expired")
    fp = Path(item.dest_path)
    if not fp.exists():
        raise HTTPException(status_code=404, detail="File missing from temp vault")
    return _ranged_file_response(fp, item.name, request)


@app.get("/api/vault/zip")
def api_vault_zip(
    request: Request,
    client: str = Query(default=""),
    x_flux_client: str | None = Header(default=None),
) -> Response:
    cid = _get_client(request, x_flux_client, client)
    zip_path = engine.build_vault_zip(cid)
    if not zip_path or not zip_path.exists():
        raise HTTPException(status_code=404, detail="No completed files in vault yet")
    return _ranged_file_response(zip_path, "FluxDL_Organized_Vault.zip", request)


def _is_safe_public_url(raw_url: str) -> bool:
    try:
        p = urllib.parse.urlparse(raw_url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        infos = socket.getaddrinfo(p.hostname, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


@app.get("/api/thumb")
def api_thumb_proxy(url: str = Query(default="")) -> Response:
    if not url or not _is_safe_public_url(url):
        return Response(status_code=400)
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": ""},
            timeout=10,
            stream=True,
        )
        ct = (resp.headers.get("Content-Type") or "image/jpeg").lower()
        if resp.status_code >= 400 or not ct.startswith("image/"):
            return Response(status_code=404)
        content = resp.content[: 3 * 1024 * 1024]
        return Response(content=content, media_type=ct, headers={"Cache-Control": "public, max-age=3600"})
    except Exception:
        return Response(status_code=502)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "7860"))
    uvicorn.run("server:app", host="0.0.0.0", port=port, log_level="info")
