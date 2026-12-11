# FluxDL-Web/web_engine.py
"""Cross-platform web transfer engine with multi-socket acceleration and per-client isolation."""

from __future__ import annotations

import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import requests
import yt_dlp
from requests.adapters import HTTPAdapter
from yt_dlp.networking.impersonate import ImpersonateTarget

from media_core import (
    CREATE_NO_WINDOW,
    _TempCookies,
    classify_song_folder,
    detect_media_platform,
    ffmpeg_convert_mp3,
    ffmpeg_mux_mp4,
    find_ffmpeg,
    normalize_song_mood,
    probe_media,
    resolve_media_streams,
    search_youtube as yt_search_videos,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CATEGORY_MAP = {
    "Videos": {".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv", ".m4v"},
    "Songs": {".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".opus"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst", ".tgz"},
    "Installers": {".exe", ".msi", ".msix", ".iso", ".img", ".dmg", ".apk", ".deb", ".rpm"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".md"},
    "Images": {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".bmp", ".ico"},
}


def find_curl() -> str | None:
    """Locate curl binary across Linux Docker containers and Windows."""
    here = Path(__file__).resolve().parent
    sibling_bin = here.parent / "FluxDL" / "bin"
    candidates = []
    if os.name == "nt":
        candidates.extend([here / "bin" / "curl.exe", sibling_bin / "curl.exe"])
        candidates.append(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe")
    else:
        candidates.append(here / "bin" / "curl")

    for c in candidates:
        if c.exists():
            return str(c)
    return shutil.which("curl") or (shutil.which("curl.exe") if os.name == "nt" else None)


CURL_EXE = find_curl()
JOB_TTL_SECONDS = int(os.environ.get("FLUX_JOB_TTL_SEC", "2700"))


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "")).strip(" .")
    return cleaned[:160] or "download_file.bin"


def sanitize_client_id(raw_id: str | None) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "", str(raw_id or "")).strip()
    return cleaned[:64] or "default-client"


def resolve_category_folder(
    filename: str,
    *,
    auto_categorize: bool = True,
    media_folders: bool = True,
    song_mood_folders: bool = True,
    song_mood: str = "auto",
    title_hint: str = "",
    search_query: str = "",
    tags: list[str] | tuple[str, ...] = (),
    uploader: str = "",
) -> str:
    ext = Path(filename).suffix.lower()

    def _songs_rel() -> str:
        if song_mood_folders:
            mood_dir = classify_song_folder(
                title_hint or filename,
                mood=song_mood,
                query=search_query,
                tags=tags,
                uploader=uploader,
            )
            return f"Songs/{mood_dir}"
        return "Songs"

    if media_folders:
        if ext in CATEGORY_MAP["Videos"]:
            return "Videos"
        if ext in CATEGORY_MAP["Songs"]:
            return _songs_rel()

    if not auto_categorize:
        return "Downloads"

    for folder, exts in CATEGORY_MAP.items():
        if ext in exts:
            return _songs_rel() if folder == "Songs" else folder
    return "Other"


def parse_content_disposition(header: str | None) -> str | None:
    if not header:
        return None
    m_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", header)
    if m_ext:
        return sanitize_filename(urllib.parse.unquote(m_ext.group(1).strip().strip('"')))
    m_std = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)', header, re.IGNORECASE)
    if m_std:
        raw = (m_std.group(1) or m_std.group(2) or "").strip().strip('"')
        if raw:
            return sanitize_filename(urllib.parse.unquote(raw))
    return None


def unwrap_google_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = f"https://{url}"

    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower()

    if "google." in host and parsed.path == "/url":
        qs = urllib.parse.parse_qs(parsed.query)
        target = (qs.get("url") or qs.get("q") or [""])[0]
        if target.startswith("http"):
            return unwrap_google_url(target)

    if "drive.google.com" in host:
        m = re.search(r"/file/d/([a-zA-Z0-9_-]+)", parsed.path)
        file_id = m.group(1) if m else (urllib.parse.parse_qs(parsed.query).get("id") or [None])[0]
        if file_id:
            return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"

    return url


def extract_gdrive_confirm_url(html_text: str, base_url: str) -> str | None:
    action_match = re.search(r'<form[^>]+action="([^"]+)"', html_text, re.IGNORECASE)
    if action_match:
        action = html.unescape(action_match.group(1))
        full_action = urllib.parse.urljoin(base_url, action)
        inputs = re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', html_text, re.IGNORECASE)
        if inputs:
            parsed = urllib.parse.urlparse(full_action)
            params = dict(urllib.parse.parse_qsl(parsed.query))
            for k, v in inputs:
                params[html.unescape(k)] = html.unescape(v)
            return parsed._replace(query=urllib.parse.urlencode(params)).geturl()

    token_m = re.search(r"confirm=([0-9A-Za-z_-]+)", html_text)
    if token_m:
        parsed = urllib.parse.urlparse(base_url)
        params = dict(urllib.parse.parse_qsl(parsed.query))
        params["confirm"] = token_m.group(1)
        return parsed._replace(query=urllib.parse.urlencode(params)).geturl()
    return None


def make_session(pool_size: int = 16, keep_alive: bool = True) -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size, max_retries=2)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Connection": "keep-alive" if keep_alive else "close",
    })
    return session


@dataclass
class ProbeResult:
    final_url: str
    filename: str
    total_bytes: int
    supports_ranges: bool
    host: str
    cookie_header: str


def probe_download(session: requests.Session, raw_url: str) -> ProbeResult:
    url = unwrap_google_url(raw_url)
    current_url = url

    for _ in range(3):
        resp = None
        try:
            resp = session.head(current_url, allow_redirects=True, timeout=18)
            cl_head = resp.headers.get("Content-Length")
            ct_head = (resp.headers.get("Content-Type") or "").lower()

            if resp.status_code >= 400 or not cl_head or ("text/html" in ct_head and "google" in resp.url):
                resp.close()
                resp = session.get(
                    current_url,
                    headers={"Range": "bytes=0-0"},
                    stream=True,
                    allow_redirects=True,
                    timeout=18,
                )
        except requests.RequestException:
            if resp is not None:
                resp.close()
            resp = session.get(
                current_url,
                headers={"Range": "bytes=0-0"},
                stream=True,
                allow_redirects=True,
                timeout=18,
            )

        try:
            final_url = resp.url
            ct = (resp.headers.get("Content-Type") or "").lower()
            cd = resp.headers.get("Content-Disposition")

            if "text/html" in ct and ("google" in final_url or "googleusercontent" in final_url) and not cd:
                body = resp.text[:65536]
                confirmed = extract_gdrive_confirm_url(body, final_url)
                if confirmed and confirmed != current_url:
                    current_url = confirmed
                    continue

            resp.raise_for_status()

            total_bytes = 0
            supports_ranges = False
            cr = resp.headers.get("Content-Range", "")
            cr_match = re.search(r"bytes\s+\d+-\d+/(\d+)", cr, re.IGNORECASE)
            if cr_match:
                total_bytes = int(cr_match.group(1))
                supports_ranges = True
            else:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_bytes = int(cl)
                ar = (resp.headers.get("Accept-Ranges") or "").lower()
                if "bytes" in ar and total_bytes > 0:
                    supports_ranges = True

            filename = parse_content_disposition(cd)
            if not filename:
                parsed_final = urllib.parse.urlparse(final_url)
                tail = urllib.parse.unquote(parsed_final.path.split("/")[-1])
                filename = sanitize_filename(tail) if tail and "." in tail else "Flux_Download.bin"

            host = urllib.parse.urlparse(final_url).hostname or "direct-link"
            cookie_header = "; ".join(f"{k}={v}" for k, v in session.cookies.get_dict().items())
            return ProbeResult(
                final_url=final_url,
                filename=filename,
                total_bytes=total_bytes,
                supports_ranges=supports_ranges,
                host=host,
                cookie_header=cookie_header,
            )
        finally:
            resp.close()

    raise RuntimeError("Could not resolve direct file stream after redirects")


class RangeIgnoredError(Exception):
    """Raised when a server ignores Range headers and sends HTTP 200."""


class YtPausedError(Exception):
    """Raised internally to halt yt-dlp cleanly on pause."""


@dataclass
class ChunkSpec:
    index: int
    start: int
    end: int
    done: bool = False


@dataclass
class WebDownloadItem:
    id: str
    client_id: str
    url: str
    final_url: str
    name: str
    ext: str
    host: str
    dest_path: str
    folder_rel: str
    total_bytes: int
    done_bytes: int
    threads: int
    supports_ranges: bool
    status: str  # probing | active | paused | done | error
    error: str = ""
    speed_bps: float = 0.0
    eta_sec: float = 0.0
    active_sockets: int = 0
    cookie_header: str = ""
    yt_cookies_txt: str = ""
    media_type: str = ""  # "" | "mp4" | "mp3"
    quality: int = 0
    stage: str = ""
    platform: str = ""  # "" | "youtube" | "instagram" | "pinterest"
    song_mood: str = "auto"
    search_query: str = ""
    thumbnail_url: str = ""
    trim_intro: bool = False
    auto_categorize: bool = True
    media_folders: bool = True
    song_mood_folders: bool = True
    created_at: float = field(default_factory=time.time)
    slot_speeds_bps: list[float] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "final_url": self.final_url,
            "name": self.name,
            "ext": self.ext,
            "host": self.host,
            "folder_rel": self.folder_rel,
            "download_url": f"/api/jobs/{self.id}/file?client={urllib.parse.quote(self.client_id)}" if self.status == "done" else "",
            "total_bytes": self.total_bytes,
            "done_bytes": self.done_bytes,
            "threads": self.threads,
            "active_sockets": self.active_sockets,
            "supports_ranges": self.supports_ranges,
            "status": self.status,
            "error": self.error,
            "speed_bps": round(self.speed_bps, 1),
            "eta_sec": round(self.eta_sec, 1),
            "media_type": self.media_type,
            "quality": self.quality,
            "stage": self.stage,
            "platform": self.platform,
            "song_mood": self.song_mood,
            "search_query": self.search_query,
            "created_at": self.created_at,
            "slot_speeds_bps": [round(s, 1) for s in self.slot_speeds_bps[:64]],
        }


class WebTaskRunner:
    """High-speed curl multi-segment & yt-dlp/ffmpeg worker for a single browser job."""

    def __init__(self, item: WebDownloadItem, engine: WebDownloadEngine, stop_event: threading.Event) -> None:
        self.item = item
        self.engine = engine
        self.stop_event = stop_event
        self._proc_lock = threading.Lock()
        self._procs: set[subprocess.Popen[str]] = set()
        self._active_chunks: list[ChunkSpec] | None = None

    def abort_streams(self) -> None:
        self.stop_event.set()
        with self._proc_lock:
            procs = list(self._procs)
        for p in procs:
            try:
                p.kill()
            except Exception:
                pass

    def _job_dir(self) -> Path:
        return self.engine.job_dir(self.item.client_id, self.item.id)

    def _parts_dir(self) -> Path:
        return self._job_dir() / "parts"

    def _chunk_slices(self, parts_dir: Path, chunk_idx: int) -> list[Path]:
        return sorted(parts_dir.glob(f"c{chunk_idx:04d}_s*"))

    def _chunk_disk_bytes(self, parts_dir: Path, ch: ChunkSpec) -> int:
        total = sum(p.stat().st_size for p in self._chunk_slices(parts_dir, ch.index) if p.exists())
        return min(total, ch.end - ch.start + 1)

    def _total_disk_bytes(self, parts_dir: Path, chunks: list[ChunkSpec]) -> int:
        return sum(self._chunk_disk_bytes(parts_dir, c) for c in chunks)

    def _load_or_build_chunks(
        self,
        worker_count: int,
        stream_total: int,
        state_path: Path,
        stream_url: str,
    ) -> list[ChunkSpec]:
        if state_path.exists():
            try:
                data = json.loads(state_path.read_text(encoding="utf-8"))
                if data.get("format") == "parts_v2" and data.get("total_bytes") == stream_total and data.get("final_url") == stream_url:
                    return [ChunkSpec(index=i, start=int(r[0]), end=int(r[1]), done=bool(r[2])) for i, r in enumerate(data.get("chunks", []))]
            except Exception:
                pass

        if not self.item.supports_ranges or stream_total < 1 * 1024 * 1024:
            return [ChunkSpec(index=0, start=0, end=max(0, stream_total - 1), done=False)]

        num_chunks = min(256, max(worker_count * 3, 32))
        min_chunk = 512 * 1024 if worker_count >= 16 else 1024 * 1024
        max_chunk = 512 * 1024 * 1024
        chunk_size = max(min_chunk, min(max_chunk, math.ceil(stream_total / num_chunks)))
        chunks: list[ChunkSpec] = []
        pos = 0
        idx = 0
        while pos < stream_total:
            end = min(stream_total - 1, pos + chunk_size - 1)
            chunks.append(ChunkSpec(index=idx, start=pos, end=end, done=False))
            pos = end + 1
            idx += 1
        return chunks

    def _save_chunk_state(self, chunks: list[ChunkSpec], stream_total: int, state_path: Path, stream_url: str) -> None:
        try:
            state_path.write_text(
                json.dumps({
                    "format": "parts_v2",
                    "total_bytes": stream_total,
                    "final_url": stream_url,
                    "chunks": [[c.start, c.end, c.done] for c in chunks],
                }),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _run_curl_cmd(self, args: list[str]) -> tuple[int, str]:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        with self._proc_lock:
            self._procs.add(proc)
        try:
            out, err = proc.communicate()
            return proc.returncode, (out or "").strip() or (err or "").strip()
        finally:
            with self._proc_lock:
                self._procs.discard(proc)

    def _base_curl_args(self, extra_headers: dict[str, str] | None = None) -> list[str]:
        assert CURL_EXE
        args = [
            CURL_EXE,
            "-s",
            "-S",
            "-N",
            "-L",
            "--tcp-nodelay",
            "-A", USER_AGENT,
            "--connect-timeout", "15",
            "--speed-limit", "1024",
            "--speed-time", "25",
        ]
        if os.name == "nt":
            args.insert(5, "--ssl-no-revoke")
        if extra_headers:
            for k, v in extra_headers.items():
                if k.lower() != "user-agent":
                    args.extend(["-H", f"{k}: {v}"])
        elif self.item.cookie_header:
            args.extend(["-H", f"Cookie: {self.item.cookie_header}"])
        return args

    def _run_curl_segmented(
        self,
        parts_dir: Path,
        target_url: str,
        stream_total: int,
        state_path: Path,
        extra_headers: dict[str, str] | None = None,
        progress_offset: int = 0,
    ) -> list[ChunkSpec]:
        if self.item.threads <= 0:
            if stream_total <= 16 * 1024 * 1024:
                worker_count = 16
            elif stream_total <= 128 * 1024 * 1024:
                worker_count = 32
            else:
                worker_count = 64
        else:
            worker_count = max(1, min(64, self.item.threads))

        chunks = self._load_or_build_chunks(worker_count, stream_total, state_path, target_url)
        self._active_chunks = chunks
        self._save_chunk_state(chunks, stream_total, state_path, target_url)

        for ch in chunks:
            expected_len = ch.end - ch.start + 1
            if not ch.done and self._chunk_disk_bytes(parts_dir, ch) >= expected_len:
                ch.done = True
        self.item.done_bytes = progress_offset + self._total_disk_bytes(parts_dir, chunks)

        pending = [c for c in chunks if not c.done]
        if not pending:
            return chunks

        actual_workers = min(worker_count, len(pending))
        self.item.active_sockets = actual_workers

        queue_lock = threading.Lock()
        pending_iter = iter(pending)
        local_abort = threading.Event()
        slot_chunk: list[ChunkSpec | None] = [None] * actual_workers

        def next_chunk() -> ChunkSpec | None:
            with queue_lock:
                return next(pending_iter, None)

        def download_chunk(ch: ChunkSpec) -> None:
            expected_len = ch.end - ch.start + 1
            attempts = 0
            while attempts < 5 and not self.stop_event.is_set() and not local_abort.is_set():
                done_so_far = self._chunk_disk_bytes(parts_dir, ch)
                if done_so_far >= expected_len:
                    ch.done = True
                    return
                attempts += 1
                start_pos = ch.start + done_so_far
                slice_idx = len(self._chunk_slices(parts_dir, ch.index))
                out_file = parts_dir / f"c{ch.index:04d}_s{slice_idx:04d}"

                args = self._base_curl_args(extra_headers) + [
                    "-r", f"{start_pos}-{ch.end}",
                    "-w", "%{http_code}",
                    "-o", str(out_file),
                    target_url,
                ]
                rc, status_out = self._run_curl_cmd(args)
                if self.stop_event.is_set() or local_abort.is_set():
                    return

                code_m = re.search(r"(\d{3})$", status_out)
                http_code = int(code_m.group(1)) if code_m else 0

                if http_code == 200 and len(chunks) > 1:
                    local_abort.set()
                    raise RangeIgnoredError("Server returned HTTP 200 instead of 206")

                if rc == 0 and http_code in (200, 206) and self._chunk_disk_bytes(parts_dir, ch) >= expected_len:
                    ch.done = True
                    self._save_chunk_state(chunks, stream_total, state_path, target_url)
                    return

                if attempts >= 5:
                    raise RuntimeError(f"Segment {ch.index} failed (HTTP {http_code}, rc={rc})")
                self.stop_event.wait(min(2.5, 0.4 * (1.5 ** (attempts - 1))))

        def worker(slot_idx: int) -> None:
            try:
                while not self.stop_event.is_set() and not local_abort.is_set():
                    ch = next_chunk()
                    if ch is None:
                        slot_chunk[slot_idx] = None
                        return
                    slot_chunk[slot_idx] = ch
                    download_chunk(ch)
            except Exception:
                local_abort.set()
                raise
            finally:
                slot_chunk[slot_idx] = None

        meter_done = threading.Event()

        def meter_loop() -> None:
            prev_bytes = self.item.done_bytes
            prev_time = time.perf_counter()
            prev_chunk_bytes = {c.index: self._chunk_disk_bytes(parts_dir, c) for c in chunks}
            local_slot_speeds = [0.0] * actual_workers

            while not meter_done.wait(0.22):
                if self.stop_event.is_set():
                    return
                now = time.perf_counter()
                dt = max(now - prev_time, 0.05)
                cur_bytes = progress_offset + self._total_disk_bytes(parts_dir, chunks)
                delta = max(0, cur_bytes - prev_bytes)
                inst_speed = delta / dt
                self.item.done_bytes = cur_bytes
                self.item.speed_bps = self.item.speed_bps * 0.35 + inst_speed * 0.65
                self.item.eta_sec = (
                    (self.item.total_bytes - cur_bytes) / self.item.speed_bps
                    if (self.item.speed_bps > 100 and self.item.total_bytes > cur_bytes)
                    else 0.0
                )

                for i in range(actual_workers):
                    ch = slot_chunk[i]
                    if ch is not None:
                        cb = self._chunk_disk_bytes(parts_dir, ch)
                        cd = max(0, cb - prev_chunk_bytes.get(ch.index, cb))
                        prev_chunk_bytes[ch.index] = cb
                        local_slot_speeds[i] = local_slot_speeds[i] * 0.4 + (cd / dt) * 0.6
                    else:
                        local_slot_speeds[i] *= 0.5
                self.item.slot_speeds_bps = list(local_slot_speeds)
                prev_bytes = cur_bytes
                prev_time = now
                self.engine.notify_client(self.item.client_id, force=True)

        meter_thread = threading.Thread(target=meter_loop, daemon=True)
        meter_thread.start()
        try:
            with ThreadPoolExecutor(max_workers=actual_workers) as pool:
                for fut in [pool.submit(worker, i) for i in range(actual_workers)]:
                    fut.result()
        finally:
            meter_done.set()
            meter_thread.join(timeout=1.0)
            self.item.done_bytes = progress_offset + self._total_disk_bytes(parts_dir, chunks)
            self._save_chunk_state(chunks, stream_total, state_path, target_url)
        return chunks

    def _run_curl_single(
        self,
        parts_dir: Path,
        target_url: str,
        extra_headers: dict[str, str] | None = None,
        progress_offset: int = 0,
    ) -> None:
        self._active_chunks = None
        out_file = parts_dir / "single.part"
        existing = out_file.stat().st_size if out_file.exists() else 0
        self.item.done_bytes = progress_offset + existing
        self.item.active_sockets = 1

        args = self._base_curl_args(extra_headers)
        if existing > 0:
            args.extend(["-C", "-"])
        args.extend(["-f", "-o", str(out_file), target_url])

        meter_done = threading.Event()

        def meter_loop() -> None:
            prev_b = existing
            prev_t = time.perf_counter()
            while not meter_done.wait(0.25):
                if self.stop_event.is_set():
                    return
                now = time.perf_counter()
                dt = max(now - prev_t, 0.05)
                cur_b = out_file.stat().st_size if out_file.exists() else 0
                spd = max(0, cur_b - prev_b) / dt
                self.item.done_bytes = progress_offset + cur_b
                self.item.speed_bps = self.item.speed_bps * 0.35 + spd * 0.65
                self.item.slot_speeds_bps = [self.item.speed_bps]
                if self.item.total_bytes > self.item.done_bytes and self.item.speed_bps > 100:
                    self.item.eta_sec = (self.item.total_bytes - self.item.done_bytes) / self.item.speed_bps
                prev_b = cur_b
                prev_t = now
                self.engine.notify_client(self.item.client_id, force=True)

        meter_thread = threading.Thread(target=meter_loop, daemon=True)
        meter_thread.start()
        try:
            rc, msg = self._run_curl_cmd(args)
            if self.stop_event.is_set():
                return
            if rc != 0 and existing > 0:
                out_file.unlink(missing_ok=True)
                self.item.done_bytes = progress_offset
                fresh = self._base_curl_args(extra_headers) + ["-f", "-o", str(out_file), target_url]
                rc, msg = self._run_curl_cmd(fresh)
            if rc != 0 and not self.stop_event.is_set():
                raise RuntimeError(f"Stream download failed (rc={rc}): {msg[:100]}")
            self.item.done_bytes = progress_offset + (out_file.stat().st_size if out_file.exists() else 0)
        finally:
            meter_done.set()
            meter_thread.join(timeout=1.0)

    def _assemble_parts(self, parts_dir: Path, out_path: Path, chunks_override: list[ChunkSpec] | None) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        chunks = chunks_override if chunks_override is not None else (self._active_chunks or [])
        if chunks:
            all_files: list[Path] = []
            for ch in chunks:
                all_files.extend(self._chunk_slices(parts_dir, ch.index))
        else:
            single = parts_dir / "single.part"
            all_files = [single] if single.exists() else []

        if not all_files:
            raise RuntimeError("No downloaded parts found to merge")

        all_files[0].replace(out_path)
        if len(all_files) > 1:
            buf = 8 * 1024 * 1024
            with open(out_path, "ab", buffering=buf) as wf:
                for p in all_files[1:]:
                    with open(p, "rb", buffering=buf) as rf:
                        while True:
                            blk = rf.read(buf)
                            if not blk:
                                break
                            wf.write(blk)
                    p.unlink(missing_ok=True)
        return out_path

    def run(self) -> None:
        if self.item.media_type in ("mp4", "mp3"):
            self._run_media()
            return

        session = make_session(pool_size=4)
        try:
            if not self.item.final_url or self.item.status == "probing":
                self.item.status = "probing"
                self.item.stage = "Probing server..."
                self.engine.notify_client(self.item.client_id, force=True)
                probe = probe_download(session, self.item.url)
                self.item.final_url = probe.final_url
                self.item.host = probe.host
                self.item.name = probe.filename
                self.item.ext = (Path(probe.filename).suffix.lstrip(".").upper() or "BIN")[:5]
                self.item.total_bytes = probe.total_bytes
                self.item.supports_ranges = probe.supports_ranges
                self.item.cookie_header = probe.cookie_header
                self.item.folder_rel = resolve_category_folder(
                    probe.filename,
                    auto_categorize=self.item.auto_categorize,
                    media_folders=self.item.media_folders,
                    song_mood_folders=self.item.song_mood_folders,
                )
        except Exception as exc:
            self._mark_error_or_paused(exc)
            session.close()
            return
        finally:
            session.close()

        if self.stop_event.is_set():
            self._mark_paused()
            return

        job_dir = self._job_dir()
        parts_dir = self._parts_dir()
        parts_dir.mkdir(parents=True, exist_ok=True)
        state_path = job_dir / "state.fluxstate"
        final_file = job_dir / self.item.name

        self.item.status = "active"
        self.item.stage = "Pulling sockets..."
        self.item.error = ""
        self.engine.notify_client(self.item.client_id, force=True)

        try:
            if not CURL_EXE:
                raise RuntimeError("curl binary unavailable inside container")
            chunks: list[ChunkSpec] | None = None
            if self.item.supports_ranges and self.item.total_bytes > 0:
                try:
                    chunks = self._run_curl_segmented(parts_dir, self.item.final_url, self.item.total_bytes, state_path)
                except RangeIgnoredError:
                    self.item.supports_ranges = False
                    shutil.rmtree(parts_dir, ignore_errors=True)
                    parts_dir.mkdir(parents=True, exist_ok=True)
                    state_path.unlink(missing_ok=True)
                    self._run_curl_single(parts_dir, self.item.final_url)
            else:
                self._run_curl_single(parts_dir, self.item.final_url)

            if self.stop_event.is_set():
                self._mark_paused()
                return

            self._assemble_parts(parts_dir, final_file, chunks)
            shutil.rmtree(parts_dir, ignore_errors=True)
            state_path.unlink(missing_ok=True)
            self._mark_done(final_file)
        except Exception as exc:
            self._mark_error_or_paused(exc)

    def _run_media(self) -> None:
        job_dir = self._job_dir()
        parts_dir = self._parts_dir()
        job_dir.mkdir(parents=True, exist_ok=True)
        parts_dir.mkdir(parents=True, exist_ok=True)

        try:
            plat = self.item.platform or detect_media_platform(self.item.url) or "youtube"
            plat_label = {"instagram": "Instagram", "pinterest": "Pinterest"}.get(plat, "YouTube")
            self.item.status = "probing"
            self.item.stage = f"Fetching {plat_label} streams..."
            self.engine.notify_client(self.item.client_id, force=True)

            resolved = resolve_media_streams(
                self.item.url,
                self.item.media_type,
                self.item.quality,
                platform=plat,
                cookies_txt=self.item.yt_cookies_txt,
            )
            if self.stop_event.is_set():
                self._mark_paused()
                return

            title = resolved["title"]
            uploader = resolved["uploader"]
            tags = resolved.get("tags") or []
            canonical_url = resolved.get("url") or self.item.url
            thumb_url = resolved.get("thumbnail") or self.item.thumbnail_url or ""
            vid_id = str(resolved.get("video_id") or "")
            dur_sec = float(resolved.get("duration") or 0)
            if thumb_url and not self.item.thumbnail_url:
                self.item.thumbnail_url = thumb_url
            v_fmt = resolved["video"]
            a_fmt = resolved["audio"]

            suffix = f" ({self.item.quality}p).mp4" if self.item.media_type == "mp4" else f" ({self.item.quality}kbps).mp3"
            self.item.name = sanitize_filename(title)[:130] + suffix
            self.item.folder_rel = resolve_category_folder(
                self.item.name,
                auto_categorize=self.item.auto_categorize,
                media_folders=self.item.media_folders,
                song_mood_folders=self.item.song_mood_folders,
                song_mood=self.item.song_mood,
                title_hint=title,
                search_query=self.item.search_query,
                tags=tags,
                uploader=uploader,
            )

            if not CURL_EXE or not resolved["direct_https"]:
                self._run_media_hls_fallback(job_dir, parts_dir, title, uploader, media_url=canonical_url)
                return

            v_len = int((v_fmt or {}).get("filesize") or (v_fmt or {}).get("filesize_approx") or 0)
            a_len = int((a_fmt or {}).get("filesize") or (a_fmt or {}).get("filesize_approx") or 0)
            if v_len + a_len > 0:
                self.item.total_bytes = v_len + a_len

            self.item.status = "active"
            self.item.error = ""
            self.engine.notify_client(self.item.client_id, force=True)

            v_ready: Path | None = None
            a_ready: Path | None = None
            progress_offset = 0

            if v_fmt is not None:
                v_ext = v_fmt.get("ext") or "mp4"
                v_candidate = parts_dir / f"video_ready.{v_ext}"
                self.item.stage = f"Video {self.item.quality}p"
                self.engine.notify_client(self.item.client_id, force=True)
                v_ready = self._pull_stream(v_fmt, parts_dir / "v", parts_dir / "v.fluxstate", v_candidate, progress_offset=0)
                if self.stop_event.is_set():
                    self._mark_paused()
                    return
                progress_offset = v_ready.stat().st_size

            if a_fmt is not None:
                a_ext = a_fmt.get("ext") or "m4a"
                a_candidate = parts_dir / f"audio_ready.{a_ext}"
                self.item.stage = f"Audio ({self.item.quality}kbps)" if self.item.media_type == "mp3" else "Audio Stream"
                self.engine.notify_client(self.item.client_id, force=True)
                a_ready = self._pull_stream(a_fmt, parts_dir / "a", parts_dir / "a.fluxstate", a_candidate, progress_offset=progress_offset)
                if self.stop_event.is_set():
                    self._mark_paused()
                    return

            final_file = job_dir / self.item.name
            tmp_out = parts_dir / f"final_out.{self.item.media_type}"
            self.item.speed_bps = 0.0
            self.item.eta_sec = 0.0
            self.item.active_sockets = 0
            self.item.slot_speeds_bps = []

            if self.item.media_type == "mp4":
                self.item.stage = "Merging MP4..."
                self.engine.notify_client(self.item.client_id, force=True)
                assert v_ready is not None
                ffmpeg_mux_mp4(v_ready, a_ready, tmp_out, vcodec=str((v_fmt or {}).get("vcodec") or ""))
            else:
                mood_tag = self.item.folder_rel.split("/")[-1] if "/" in self.item.folder_rel else ""
                self.item.stage = f"Converting MP3 + Cover Art ({self.item.quality}kbps)..."
                self.engine.notify_client(self.item.client_id, force=True)
                assert a_ready is not None
                ffmpeg_convert_mp3(
                    a_ready,
                    tmp_out,
                    self.item.quality,
                    title=title,
                    artist=uploader,
                    mood_folder=mood_tag,
                    thumbnail_url=thumb_url,
                    trim_intro=self.item.trim_intro,
                    video_id=vid_id,
                    duration_sec=dur_sec,
                )

            tmp_out.replace(final_file)
            shutil.rmtree(parts_dir, ignore_errors=True)
            self._mark_done(final_file)
        except Exception as exc:
            if isinstance(exc, YtPausedError):
                self._mark_paused()
            else:
                self._mark_error_or_paused(exc)

    def _pull_stream(
        self,
        fmt: dict[str, Any],
        sub_dir: Path,
        state_path: Path,
        ready_file: Path,
        progress_offset: int,
    ) -> Path:
        if ready_file.exists() and ready_file.stat().st_size > 0:
            return ready_file
        sub_dir.mkdir(parents=True, exist_ok=True)
        url = fmt["url"]
        headers = fmt.get("http_headers") or {}
        stream_len = int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
        if stream_len <= 0:
            m_clen = re.search(r"[?&]clen=(\d+)", url)
            if m_clen:
                stream_len = int(m_clen.group(1))
            else:
                try:
                    pr = requests.head(url, headers=headers, allow_redirects=True, timeout=8)
                    cl = pr.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        stream_len = int(cl)
                except Exception:
                    pass

        if stream_len > 0:
            try:
                self.item.supports_ranges = True
                chunks = self._run_curl_segmented(sub_dir, url, stream_len, state_path, headers, progress_offset)
                if self.stop_event.is_set():
                    return ready_file
                out = self._assemble_parts(sub_dir, ready_file, chunks)
                shutil.rmtree(sub_dir, ignore_errors=True)
                state_path.unlink(missing_ok=True)
                return out
            except RangeIgnoredError:
                shutil.rmtree(sub_dir, ignore_errors=True)
                sub_dir.mkdir(parents=True, exist_ok=True)
                state_path.unlink(missing_ok=True)

        self._run_curl_single(sub_dir, url, headers, progress_offset)
        if self.stop_event.is_set():
            return ready_file
        out = self._assemble_parts(sub_dir, ready_file, [])
        shutil.rmtree(sub_dir, ignore_errors=True)
        state_path.unlink(missing_ok=True)
        return out

    def _run_media_hls_fallback(
        self,
        job_dir: Path,
        parts_dir: Path,
        title: str,
        uploader: str,
        media_url: str,
    ) -> None:
        self.item.status = "active"
        self.item.stage = f"HLS Stream ({self.item.quality}{'kbps' if self.item.media_type == 'mp3' else 'p'})"
        self.item.active_sockets = 8
        self.engine.notify_client(self.item.client_id, force=True)

        ff, _ = find_ffmpeg()
        out_stem = parts_dir / "hls_media"

        def hook(d: dict[str, Any]) -> None:
            if self.stop_event.is_set():
                raise YtPausedError("Paused")
            if d.get("status") == "downloading":
                dl = int(d.get("downloaded_bytes") or 0)
                tot = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
                spd = float(d.get("speed") or 0.0)
                self.item.done_bytes = dl
                if tot > 0:
                    self.item.total_bytes = tot
                self.item.speed_bps = spd
                self.item.eta_sec = float(d.get("eta") or 0.0)
                self.item.slot_speeds_bps = [spd / 8.0] * 8 if spd > 0 else []
                self.engine.notify_client(self.item.client_id)
            elif d.get("status") == "finished":
                self.item.stage = "Converting FFmpeg..."
                self.item.speed_bps = 0.0
                self.engine.notify_client(self.item.client_id, force=True)

        opts: dict[str, Any] = {
            "outtmpl": f"{out_stem}.%(ext)s",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "concurrent_fragment_downloads": 24,
            "progress_hooks": [hook],
            "continuedl": True,
            "js_runtimes": {"deno": {}, "node": {}},
        }
        if ff:
            opts["ffmpeg_location"] = str(Path(ff).parent)
        plat_cur = self.item.platform or detect_media_platform(self.item.url)
        if plat_cur == "youtube":
            opts["impersonate"] = ImpersonateTarget("chrome")
            opts["extractor_args"] = {"youtube": {"player_client": ["default,-web", "android_vr"]}}

        if self.item.media_type == "mp3":
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": str(self.item.quality)}]
        else:
            q = min(1080, max(144, self.item.quality))
            plat_fb = self.item.platform or detect_media_platform(self.item.url)
            if plat_fb in ("instagram", "pinterest"):
                opts["format"] = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
            else:
                opts["format"] = f"bestvideo[height<={q}][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<={q}]+bestaudio/best[height<={q}]"
            opts["merge_output_format"] = "mp4"

        if (self.item.platform or detect_media_platform(self.item.url)) in ("instagram", "pinterest"):
            opts["impersonate"] = ImpersonateTarget("chrome")

        with _TempCookies(self.item.yt_cookies_txt) as ck_path:
            if ck_path:
                opts["cookiefile"] = ck_path
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([media_url or self.item.url])

        candidates = list(parts_dir.glob(f"hls_media*.{self.item.media_type}")) or list(parts_dir.glob("hls_media*"))
        if not candidates:
            raise RuntimeError("Media conversion produced no output file")
        final_file = job_dir / self.item.name
        produced = candidates[0]
        if self.item.media_type == "mp3" and (self.item.thumbnail_url or self.item.trim_intro):
            try:
                mood_tag = self.item.folder_rel.split("/")[-1] if "/" in self.item.folder_rel else ""
                tagged_tmp = parts_dir / "hls_tagged.mp3"
                ffmpeg_convert_mp3(
                    produced,
                    tagged_tmp,
                    self.item.quality,
                    title=title,
                    artist=uploader,
                    mood_folder=mood_tag,
                    thumbnail_url=self.item.thumbnail_url,
                    trim_intro=self.item.trim_intro,
                )
                if tagged_tmp.exists() and tagged_tmp.stat().st_size > 1024:
                    produced = tagged_tmp
            except Exception:
                pass
        produced.replace(final_file)
        shutil.rmtree(parts_dir, ignore_errors=True)
        self._mark_done(final_file)

    def _mark_paused(self) -> None:
        self.item.status = "paused"
        self.item.stage = ""
        self.item.speed_bps = 0.0
        self.item.eta_sec = 0.0
        self.item.active_sockets = 0
        self.item.slot_speeds_bps = []
        self.engine.notify_client(self.item.client_id, force=True)

    def _mark_done(self, final_file: Path) -> None:
        self.item.dest_path = str(final_file)
        self.item.total_bytes = final_file.stat().st_size
        self.item.done_bytes = self.item.total_bytes
        self.item.stage = ""
        self.item.status = "done"
        self.item.speed_bps = 0.0
        self.item.eta_sec = 0.0
        self.item.active_sockets = 0
        self.item.slot_speeds_bps = []
        self.engine.notify_client(self.item.client_id, force=True)

    def _mark_error_or_paused(self, exc: Exception) -> None:
        if self.stop_event.is_set():
            self._mark_paused()
            return
        self.item.status = "error"
        self.item.error = str(exc)[:200]
        self.item.stage = ""
        self.item.speed_bps = 0.0
        self.item.eta_sec = 0.0
        self.item.active_sockets = 0
        self.item.slot_speeds_bps = []
        self.engine.notify_client(self.item.client_id, force=True)


class WebDownloadEngine:
    """Thread-safe multi-client job manager with SSE push callbacks and auto temp cleanup."""

    def __init__(self, root_dir: Path | None = None) -> None:
        self.root_dir = root_dir or (Path(tempfile.gettempdir()) / "fluxdl_web")
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0
        self._items_by_client: dict[str, list[WebDownloadItem]] = {}
        self._runners: dict[str, tuple[threading.Event, WebTaskRunner, threading.Thread]] = {}
        self._listeners: dict[str, set[Callable[[dict[str, Any]], None]]] = {}
        self._last_push: dict[str, float] = {}
        self._stop_gc = threading.Event()
        threading.Thread(target=self._gc_loop, daemon=True).start()

    def job_dir(self, client_id: str, item_id: str) -> Path:
        return self.root_dir / sanitize_client_id(client_id) / item_id

    def add_listener(self, client_id: str, cb: Callable[[dict[str, Any]], None]) -> None:
        cid = sanitize_client_id(client_id)
        with self._lock:
            self._listeners.setdefault(cid, set()).add(cb)

    def remove_listener(self, client_id: str, cb: Callable[[dict[str, Any]], None]) -> None:
        cid = sanitize_client_id(client_id)
        with self._lock:
            s = self._listeners.get(cid)
            if s:
                s.discard(cb)

    def notify_client(self, client_id: str, force: bool = False) -> None:
        cid = sanitize_client_id(client_id)
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._last_push.get(cid, 0.0)) < 0.25:
                return
            self._last_push[cid] = now
            cbs = list(self._listeners.get(cid, ()))
        if cbs:
            snap = self.get_snapshot(cid)
            for cb in cbs:
                try:
                    cb(snap)
                except Exception:
                    pass

    def get_snapshot(self, client_id: str) -> dict[str, Any]:
        cid = sanitize_client_id(client_id)
        with self._lock:
            items = list(self._items_by_client.get(cid, []))
        total_spd = sum(i.speed_bps for i in items if i.status == "active")
        return {
            "items": [i.to_dict() for i in items],
            "total_speed_bps": round(total_spd, 1),
            "server_caps": {
                "curl": bool(CURL_EXE),
                "ffmpeg": bool(find_ffmpeg()[0]),
                "max_sockets": 64,
            },
        }

    def get_item(self, client_id: str, item_id: str) -> WebDownloadItem | None:
        cid = sanitize_client_id(client_id)
        with self._lock:
            return next((i for i in self._items_by_client.get(cid, []) if i.id == item_id), None)

    def add_direct_download(
        self,
        client_id: str,
        raw_url: str,
        threads: int = 0,
        *,
        auto_categorize: bool = True,
        media_folders: bool = True,
        song_mood_folders: bool = True,
    ) -> dict[str, Any]:
        cid = sanitize_client_id(client_id)
        cleaned = raw_url.strip()
        if not cleaned:
            return {"ok": False, "error": "URL cannot be empty"}

        social = detect_media_platform(cleaned)
        if social:
            names = {"youtube": "YT Video", "instagram": "Insta Video", "pinterest": "Pin Video"}
            return {"ok": False, "platform_redirect": social, "error": f"Open {names[social]} tab for this link."}

        url = cleaned if re.match(r"^https?://", cleaned, re.IGNORECASE) else f"https://{cleaned}"
        try:
            parsed = urllib.parse.urlparse(url)
            if not parsed.netloc:
                raise ValueError("Invalid host")
            host = parsed.netloc.lower()
            tail = urllib.parse.unquote(parsed.path.split("/")[-1])
            guess_name = sanitize_filename(tail) if tail and "." in tail else f"{host}_download.bin"
        except Exception:
            return {"ok": False, "error": "Invalid URL format"}

        with self._lock:
            self._seq += 1
            item_id = f"dl-{int(time.time() * 1000)}-{self._seq}"

        item = WebDownloadItem(
            id=item_id,
            client_id=cid,
            url=url,
            final_url="",
            name=guess_name,
            ext=(Path(guess_name).suffix.lstrip(".").upper() or "WEB")[:5],
            host=host,
            dest_path="",
            folder_rel=resolve_category_folder(
                guess_name,
                auto_categorize=auto_categorize,
                media_folders=media_folders,
                song_mood_folders=song_mood_folders,
            ),
            total_bytes=0,
            done_bytes=0,
            threads=max(0, min(64, int(threads or 0))),
            supports_ranges=True,
            status="probing",
            stage="Probing link...",
            auto_categorize=auto_categorize,
            media_folders=media_folders,
            song_mood_folders=song_mood_folders,
        )
        with self._lock:
            self._items_by_client.setdefault(cid, []).insert(0, item)
        self._launch_runner(item)
        self.notify_client(cid, force=True)
        return {"ok": True, "item": item.to_dict()}

    def add_media_download(
        self,
        client_id: str,
        raw_url: str,
        media_type: str,
        quality: int,
        title_hint: str = "",
        est_bytes: int = 0,
        threads: int = 0,
        platform: str | None = None,
        song_mood: str = "auto",
        search_query: str = "",
        *,
        thumbnail_url: str = "",
        trim_intro: bool = False,
        auto_categorize: bool = True,
        media_folders: bool = True,
        song_mood_folders: bool = True,
        cookies_txt: str = "",
    ) -> dict[str, Any]:
        cid = sanitize_client_id(client_id)
        fmt = media_type.lower().strip()
        if fmt not in ("mp4", "mp3"):
            return {"ok": False, "error": "Unsupported media format (choose MP4 or MP3)."}

        plat = platform or detect_media_platform(raw_url) or "youtube"
        mood = normalize_song_mood(song_mood)
        q = min(1080, max(144, int(quality))) if fmt == "mp4" else min(320, max(64, int(quality)))

        default_names = {"instagram": "Instagram_Media", "pinterest": "Pinterest_Media", "youtube": "YouTube_Media"}
        base_title = sanitize_filename(title_hint)[:130] if title_hint else default_names.get(plat, "Media_Video")
        suffix = f" ({q}p).mp4" if fmt == "mp4" else f" ({q}kbps).mp3"
        fname = f"{base_title}{suffix}"

        prefix_map = {"instagram": "ig", "pinterest": "pin", "youtube": "yt"}
        host_map = {"instagram": "instagram.com", "pinterest": "pinterest.com", "youtube": "youtube.com"}

        with self._lock:
            self._seq += 1
            item_id = f"{prefix_map.get(plat, 'yt')}-{int(time.time() * 1000)}-{self._seq}"

        item = WebDownloadItem(
            id=item_id,
            client_id=cid,
            url=raw_url.strip(),
            final_url="",
            name=fname,
            ext=fmt.upper(),
            host=host_map.get(plat, "youtube.com"),
            dest_path="",
            folder_rel=resolve_category_folder(
                fname,
                auto_categorize=auto_categorize,
                media_folders=media_folders,
                song_mood_folders=song_mood_folders,
                song_mood=mood,
                title_hint=title_hint,
                search_query=search_query,
            ),
            total_bytes=max(0, int(est_bytes or 0)),
            done_bytes=0,
            threads=max(0, min(64, int(threads or 0))),
            supports_ranges=True,
            status="probing",
            media_type=fmt,
            quality=q,
            stage="Fetching streams...",
            platform=plat,
            song_mood=mood,
            search_query=str(search_query or ""),
            thumbnail_url=str(thumbnail_url or ""),
            trim_intro=bool(trim_intro),
            yt_cookies_txt=cookies_txt or "",
            auto_categorize=auto_categorize,
            media_folders=media_folders,
            song_mood_folders=song_mood_folders,
        )
        with self._lock:
            self._items_by_client.setdefault(cid, []).insert(0, item)
        self._launch_runner(item)
        self.notify_client(cid, force=True)
        return {"ok": True, "item": item.to_dict()}

    def _launch_runner(self, item: WebDownloadItem) -> None:
        stop_evt = threading.Event()
        runner = WebTaskRunner(item, self, stop_evt)
        t = threading.Thread(target=runner.run, daemon=True)
        self._runners[item.id] = (stop_evt, runner, t)
        t.start()

    def pause(self, client_id: str, item_id: str) -> dict[str, Any]:
        item = self.get_item(client_id, item_id)
        if not item:
            return {"ok": False}
        pair = self._runners.get(item_id)
        if pair:
            _, runner, t = pair
            runner.abort_streams()
            if t.is_alive():
                t.join(timeout=2.0)
        item.status = "paused"
        item.speed_bps = 0.0
        item.eta_sec = 0.0
        item.active_sockets = 0
        item.slot_speeds_bps = []
        self.notify_client(client_id, force=True)
        return {"ok": True}

    def resume(self, client_id: str, item_id: str) -> dict[str, Any]:
        item = self.get_item(client_id, item_id)
        if not item or item.status == "done":
            return {"ok": False}
        pair = self._runners.get(item_id)
        if pair and pair[2].is_alive():
            if pair[0].is_set():
                pair[2].join(timeout=2.5)
            else:
                return {"ok": True}
        item.status = "active" if item.final_url else "probing"
        item.error = ""
        self._launch_runner(item)
        self.notify_client(client_id, force=True)
        return {"ok": True}

    def remove(self, client_id: str, item_id: str) -> dict[str, Any]:
        cid = sanitize_client_id(client_id)
        item = self.get_item(cid, item_id)
        if not item:
            return {"ok": False}
        pair = self._runners.pop(item_id, None)
        if pair:
            pair[1].abort_streams()
            pair[2].join(timeout=2.0)
        with self._lock:
            lst = self._items_by_client.get(cid, [])
            self._items_by_client[cid] = [i for i in lst if i.id != item_id]
        shutil.rmtree(self.job_dir(cid, item_id), ignore_errors=True)
        self.notify_client(cid, force=True)
        return {"ok": True}

    def bulk_action(self, client_id: str, action: str) -> int:
        cid = sanitize_client_id(client_id)
        with self._lock:
            items = list(self._items_by_client.get(cid, []))
        count = 0
        if action == "pause_all":
            for i in items:
                if i.status in ("active", "probing") and self.pause(cid, i.id).get("ok"):
                    count += 1
        elif action == "resume_all":
            for i in items:
                if i.status in ("paused", "error") and self.resume(cid, i.id).get("ok"):
                    count += 1
        elif action == "clear_done":
            done_ids = [i.id for i in items if i.status == "done"]
            with self._lock:
                self._items_by_client[cid] = [i for i in self._items_by_client.get(cid, []) if i.status != "done"]
            for iid in done_ids:
                shutil.rmtree(self.job_dir(cid, iid), ignore_errors=True)
            count = len(done_ids)
            self.notify_client(cid, force=True)
        return count

    def build_vault_zip(self, client_id: str) -> Path | None:
        cid = sanitize_client_id(client_id)
        with self._lock:
            done_items = [
                i for i in self._items_by_client.get(cid, [])
                if i.status == "done" and i.dest_path and Path(i.dest_path).exists()
            ]
        if not done_items:
            return None

        zip_path = self.root_dir / cid / "FluxDL_Organized_Vault.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        seen_names: set[str] = set()

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            for it in done_items:
                folder = (it.folder_rel or "Other").strip("/")
                candidate = f"{folder}/{it.name}"
                idx = 1
                stem = Path(it.name).stem
                suf = Path(it.name).suffix
                while candidate in seen_names:
                    candidate = f"{folder}/{stem} ({idx}){suf}"
                    idx += 1
                seen_names.add(candidate)
                zf.write(it.dest_path, arcname=candidate)
        return zip_path

    def _gc_loop(self) -> None:
        while not self._stop_gc.wait(120):
            cutoff = time.time() - JOB_TTL_SECONDS
            with self._lock:
                expired: list[tuple[str, str]] = []
                for cid, lst in list(self._items_by_client.items()):
                    kept = []
                    for it in lst:
                        if it.status in ("done", "error", "paused") and it.created_at < cutoff:
                            expired.append((cid, it.id))
                        else:
                            kept.append(it)
                    if kept:
                        self._items_by_client[cid] = kept
                    else:
                        self._items_by_client.pop(cid, None)
            for cid, iid in expired:
                self._runners.pop(iid, None)
                shutil.rmtree(self.job_dir(cid, iid), ignore_errors=True)

    def shutdown(self) -> None:
        self._stop_gc.set()
        for _, runner, _ in list(self._runners.values()):
            runner.abort_streams()
        for _, _, t in list(self._runners.values()):
            t.join(timeout=1.5)
