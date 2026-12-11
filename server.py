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
import threading
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from media_core import (
    expand_media_batch,
    find_ffmpeg,
    probe_media,
    resolve_audio_stream_url,
    search_youtube,
    suggest_youtube_queries,
)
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


class BatchProbeReq(BaseModel):
    text: str
    expected_platform: str | None = None
    cookies_txt: str = ""
    limit: int = 35


class BatchDownloadReq(BaseModel):
    items: list[dict[str, Any]]
    media_type: str = "mp3"
    quality: int = 320
    threads: int = 0
    platform: str | None = None
    song_mood: str = "auto"
    auto_categorize: bool = True
    media_folders: bool = True
    song_mood_folders: bool = True
    trim_intro: bool = False
    cookies_txt: str = ""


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
    thumbnail_url: str = ""
    trim_intro: bool = False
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


@app.get("/api/media/suggest")
def api_suggest_youtube(
    q: str = Query(default=""),
    limit: int = Query(default=8, ge=1, le=10),
) -> dict[str, Any]:
    return suggest_youtube_queries(q, limit=limit)


@app.post("/api/media/search")
def api_search_youtube(req: MediaSearchReq) -> dict[str, Any]:
    return search_youtube(req.query, limit=req.limit)


@app.post("/api/media/batch_probe")
def api_batch_probe(req: BatchProbeReq) -> dict[str, Any]:
    return expand_media_batch(
        req.text,
        expected_platform=req.expected_platform,
        cookies_txt=req.cookies_txt,
        limit=req.limit,
    )


@app.post("/api/media/batch_download")
def api_batch_download(
    req: BatchDownloadReq,
    request: Request,
    x_flux_client: str | None = Header(default=None),
) -> dict[str, Any]:
    cid = _get_client(request, x_flux_client)
    queued = 0
    for raw_item in (req.items or [])[:35]:
        u = str((raw_item or {}).get("url") or "").strip()
        if not u:
            continue
        res = engine.add_media_download(
            cid,
            u,
            req.media_type,
            req.quality,
            title_hint=str((raw_item or {}).get("title") or ""),
            threads=req.threads,
            platform=str((raw_item or {}).get("platform") or req.platform or "") or None,
            song_mood=req.song_mood,
            search_query="",
            thumbnail_url=str((raw_item or {}).get("thumbnail") or ""),
            trim_intro=req.trim_intro,
            auto_categorize=req.auto_categorize,
            media_folders=req.media_folders,
            song_mood_folders=req.song_mood_folders,
            cookies_txt=req.cookies_txt,
        )
        if res.get("ok"):
            queued += 1
    return {"ok": queued > 0, "queued": queued}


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
        thumbnail_url=req.thumbnail_url,
        trim_intro=req.trim_intro,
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


_MIME_OVERRIDES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".zip": "application/zip",
    ".apk": "application/vnd.android.package-archive",
    ".pdf": "application/pdf",
}


def _content_disposition_header(filename: str) -> str:
    ascii_name = re.sub(r"[^a-zA-Z0-9._() -]+", "_", filename).strip() or "FluxDL_file"
    utf8_quoted = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_quoted}"


def _ranged_file_response(file_path: Path, download_name: str, request: Request) -> Response:
    file_size = file_path.stat().st_size
    ext_low = Path(download_name).suffix.lower()
    mime_type = _MIME_OVERRIDES.get(ext_low) or mimetypes.guess_type(download_name)[0]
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


_AUDIO_LOCK = threading.Lock()
_AUDIO_CACHE: dict[str, dict[str, Any]] = {}


class PlaySessionReq(BaseModel):
    url: str
    cookies_txt: str = ""


def _resolve_cached_audio(raw_url: str, cookies_txt: str = "", sid: str = "") -> dict[str, Any]:
    now = time.time()
    key = sid or raw_url
    with _AUDIO_LOCK:
        for k in list(_AUDIO_CACHE.keys()):
            if _AUDIO_CACHE[k]["expires_at"] < now:
                _AUDIO_CACHE.pop(k, None)
        if key in _AUDIO_CACHE and _AUDIO_CACHE[key].get("stream_url"):
            return _AUDIO_CACHE[key]
        if sid and sid in _AUDIO_CACHE and not raw_url:
            raw_url = _AUDIO_CACHE[sid]["raw_url"]
            cookies_txt = _AUDIO_CACHE[sid].get("cookies_txt", "")

    if not raw_url:
        raise HTTPException(status_code=400, detail="Audio URL missing")
    info = resolve_audio_stream_url(raw_url, cookies_txt=cookies_txt or None)
    entry = {
        "raw_url": raw_url,
        "cookies_txt": cookies_txt,
        "stream_url": info["stream_url"],
        "mime_type": info["mime_type"],
        "headers": info.get("headers") or {},
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or "",
        "thumbnail": info.get("thumbnail") or "",
        "detected_mood": info.get("detected_mood") or "Normal Songs",
        "expires_at": now + 900,
    }
    with _AUDIO_LOCK:
        _AUDIO_CACHE[key] = entry
    return entry


@app.post("/api/media/play_session")
def api_create_play_session(req: PlaySessionReq) -> dict[str, Any]:
    sid = uuid.uuid4().hex
    try:
        info = _resolve_cached_audio(req.url, cookies_txt=req.cookies_txt, sid=sid)
        return {
            "ok": True,
            "sid": sid,
            "title": info["title"],
            "uploader": info["uploader"],
            "thumbnail": info["thumbnail"],
            "detected_mood": info["detected_mood"],
            "stream_path": f"/api/media/stream_audio?sid={sid}",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


@app.api_route("/api/media/stream_audio", methods=["GET", "HEAD"])
def api_stream_audio(
    request: Request,
    url: str = Query(default=""),
    sid: str = Query(default=""),
) -> Response:
    try:
        resolved = _resolve_cached_audio(url, sid=sid)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:180])

    up_headers = dict(resolved["headers"])
    up_headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36")
    rng = request.headers.get("range")
    if rng:
        up_headers["Range"] = rng

    if request.method == "HEAD":
        try:
            hr = requests.head(resolved["stream_url"], headers=up_headers, allow_redirects=True, timeout=12)
            out_h = {"Accept-Ranges": "bytes", "Content-Type": resolved["mime_type"]}
            if hr.headers.get("Content-Length"):
                out_h["Content-Length"] = hr.headers["Content-Length"]
            return Response(status_code=200, headers=out_h)
        except Exception:
            return Response(status_code=200, headers={"Accept-Ranges": "bytes", "Content-Type": resolved["mime_type"]})

    try:
        upstream = requests.get(
            resolved["stream_url"],
            headers=up_headers,
            stream=True,
            allow_redirects=True,
            timeout=(10, 30),
        )
        if upstream.status_code == 403 or upstream.status_code == 410:
            upstream.close()
            with _AUDIO_LOCK:
                _AUDIO_CACHE.pop(sid or url, None)
            resolved = _resolve_cached_audio(resolved["raw_url"], cookies_txt=resolved.get("cookies_txt", ""), sid=sid)
            upstream = requests.get(
                resolved["stream_url"],
                headers=up_headers,
                stream=True,
                allow_redirects=True,
                timeout=(10, 30),
            )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Audio proxy error: {exc}")

    resp_headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }
    for h_name in ("Content-Length", "Content-Range"):
        if upstream.headers.get(h_name):
            resp_headers[h_name] = upstream.headers[h_name]

    def audio_iter():
        try:
            for chunk in upstream.iter_content(chunk_size=128 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return StreamingResponse(
        audio_iter(),
        status_code=upstream.status_code if upstream.status_code in (200, 206) else 200,
        media_type=resolved["mime_type"],
        headers=resp_headers,
    )


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "7860"))
    uvicorn.run("server:app", host="0.0.0.0", port=port, log_level="info")
