# FluxDL-Web/media_core.py
"""Cross-platform media extraction, stream probing, classification, and FFmpeg helpers."""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget

MP4_QUALITIES = [1080, 720, 480, 360, 240, 144]
MP3_QUALITIES = [320, 256, 192, 128, 96, 64]

SONG_MOOD_FOLDERS = {
    "sad": "Sad Songs",
    "dj": "DJ Songs",
    "normal": "Normal Songs",
}

_DJ_RE = re.compile(
    r"(?<![a-z0-9])("
    r"dj|d\.j\.|remix|re-mix|remixed|mashup|megamix|mega\s+mix|bass\s*boosted|"
    r"hard\s*bass|hardbass|club\s+mix|party\s+mix|dance\s+mix|edm|electro|"
    r"jhankar|dholki|tapori|bhangra\s+mix|non\s*stop|vibration\s+mix|dhol\s+mix|"
    r"trap\s+mix|nightcore|disco"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

_SAD_RE = re.compile(
    r"(?<![a-z0-9])("
    r"sad(?:\s+songs?|\s+version|\s+status|\s+lofi)?|bewafa(?:i)?|judai|judaai|"
    r"dard|dukh|tanhai|tanha|ashq|aansu|ansoo|rona|rote|dil\s+tod(?:a|na)?|"
    r"toota\s+dil|tuta\s+dil|tute\s+dil|dil\s+toot(?:a|na)?|dil\s+tut|"
    r"dhokha|dhoka|khafa|intezaar|intezar|yaadein|bhula\s+dena|alvida|"
    r"heart\s*break|heart\s*broken|broken\s+heart|breakup|break\s+up|"
    r"lonely|crying|tears|miss\s+you|missing\s+you|painful|emotional|"
    r"tadap|gham|gam|lofi\s+sad|hamari\s+adhuri|channa\s+mereya"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def normalize_song_mood(mood: str | None) -> str:
    m = (mood or "auto").strip().lower()
    return m if m in SONG_MOOD_FOLDERS else "auto"


def classify_song_folder(
    title: str,
    mood: str = "auto",
    query: str = "",
    tags: list[str] | tuple[str, ...] = (),
    uploader: str = "",
) -> str:
    """Return 'Sad Songs', 'DJ Songs', or 'Normal Songs' using explicit mood or metadata scoring."""
    fixed = normalize_song_mood(mood)
    if fixed in SONG_MOOD_FOLDERS:
        return SONG_MOOD_FOLDERS[fixed]

    clean_title = re.sub(r"[_\-\.\[\]\(\)\|]+", " ", str(title or ""))
    clean_query = re.sub(r"[_\-\.\[\]\(\)\|]+", " ", str(query or ""))
    clean_tags = " ".join(str(t) for t in (tags or ())[:25])
    clean_up = str(uploader or "")

    dj_score = (
        len(_DJ_RE.findall(clean_title)) * 3
        + len(_DJ_RE.findall(clean_query)) * 4
        + len(_DJ_RE.findall(clean_tags))
        + len(_DJ_RE.findall(clean_up))
    )
    sad_score = (
        len(_SAD_RE.findall(clean_title)) * 3
        + len(_SAD_RE.findall(clean_query)) * 4
        + len(_SAD_RE.findall(clean_tags))
    )

    if dj_score > 0 and dj_score >= sad_score:
        return "DJ Songs"
    if sad_score > 0:
        return "Sad Songs"
    return "Normal Songs"


def _ensure_https(raw_url: str) -> str:
    u = raw_url.strip()
    if u and not re.match(r"^https?://", u, re.IGNORECASE):
        return f"https://{u}"
    return u


def _hostname(raw_url: str) -> str:
    u = _ensure_https(raw_url)
    if not u:
        return ""
    try:
        return (urllib.parse.urlparse(u).hostname or "").lower()
    except Exception:
        return ""


def is_youtube_url(raw_url: str) -> bool:
    host = _hostname(raw_url)
    return host in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "www.youtu.be",
    } or host.endswith(".youtube.com")


def is_instagram_url(raw_url: str) -> bool:
    host = _hostname(raw_url)
    return host in {
        "instagram.com",
        "www.instagram.com",
        "m.instagram.com",
        "instagr.am",
        "www.instagr.am",
    } or host.endswith(".instagram.com")


def is_pinterest_url(raw_url: str) -> bool:
    host = _hostname(raw_url)
    if host in ("pin.it", "www.pin.it"):
        return True
    return bool(re.search(r"(?:^|\.)pinterest\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$", host))


def detect_media_platform(raw_url: str) -> str | None:
    if is_youtube_url(raw_url):
        return "youtube"
    if is_instagram_url(raw_url):
        return "instagram"
    if is_pinterest_url(raw_url):
        return "pinterest"
    return None


def _resolve_short_redirect(url: str, domain_hint: str, block_marker: str = "") -> str:
    try:
        from curl_cffi import requests as cffi_requests

        resp = cffi_requests.get(url, impersonate="chrome", allow_redirects=True, timeout=12)
        if resp.url and domain_hint in resp.url and (not block_marker or block_marker not in resp.url):
            return resp.url
    except Exception:
        try:
            resp2 = requests.get(url, allow_redirects=True, timeout=10)
            if resp2.url and domain_hint in resp2.url and (not block_marker or block_marker not in resp2.url):
                return resp2.url
        except Exception:
            pass
    return url


def _canonical_pinterest_pin_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    m = re.search(r"/pin/([^/?#]+)", parsed.path or "")
    if m:
        pin_id = m.group(1).strip()
        if pin_id:
            return f"{parsed.scheme}://{parsed.netloc}/pin/{pin_id}/"
    return url


def _normalize_media_url(raw_url: str, platform: str) -> str:
    url = _ensure_https(raw_url)
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if platform == "instagram" and (host in ("instagr.am", "www.instagr.am") or "/share/" in parsed.path):
        return _resolve_short_redirect(url, "instagram.com", "/accounts/login")
    if platform == "pinterest":
        canon = _canonical_pinterest_pin_url(url)
        if canon != url or "/pin/" in (parsed.path or ""):
            return canon
        if host in ("pin.it", "www.pin.it") or "/sent/" in (parsed.path or ""):
            resolved = _resolve_short_redirect(url, "pinterest.")
            return _canonical_pinterest_pin_url(resolved)
    return url


def find_ffmpeg() -> tuple[str | None, str | None]:
    """Locate ffmpeg and ffprobe cleanly across Linux Docker containers and Windows."""
    here = Path(__file__).resolve().parent
    sibling_bin = here.parent / "FluxDL" / "bin"
    exe_names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg",)
    probe_names = ("ffprobe.exe", "ffprobe") if os.name == "nt" else ("ffprobe",)

    for folder in (here / "bin", sibling_bin, Path(sys.executable).resolve().parent / "bin"):
        for ename, pname in zip(exe_names, probe_names):
            ff_p = folder / ename
            fp_p = folder / pname
            if ff_p.exists():
                return str(ff_p), (str(fp_p) if fp_p.exists() else None)

    ff = shutil.which("ffmpeg") or (shutil.which("ffmpeg.exe") if os.name == "nt" else None)
    fp = shutil.which("ffprobe") or (shutil.which("ffprobe.exe") if os.name == "nt" else None)
    if ff:
        return ff, fp

    if os.name == "nt":
        for folder in (
            Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links",
            Path("C:/ffmpeg/bin"),
            Path("C:/Program Files/ffmpeg/bin"),
        ):
            ff_p = folder / "ffmpeg.exe"
            fp_p = folder / "ffprobe.exe"
            if ff_p.exists():
                return str(ff_p), (str(fp_p) if fp_p.exists() else None)
    return None, None


def _base_ydl_opts(platform: str = "youtube", cookiefile: str | None = None) -> dict[str, Any]:
    ff, _ = find_ffmpeg()
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "nocheckcertificate": True,
        "skip_download": True,
        "check_formats": False,
        "socket_timeout": 20,
        "js_runtimes": {"deno": {}, "node": {}},
    }
    if ff:
        opts["ffmpeg_location"] = str(Path(ff).parent)
    if platform in ("instagram", "pinterest"):
        opts["impersonate"] = ImpersonateTarget("chrome")
    if cookiefile:
        opts["cookiefile"] = cookiefile
    return opts


def _format_resolution(fmt: dict[str, Any]) -> int:
    w = int(fmt.get("width") or 0)
    h = int(fmt.get("height") or 0)
    if w > 0 and h > 0:
        return min(w, h)
    return h or w or 0


def _has_video(fmt: dict[str, Any]) -> bool:
    vc = fmt.get("vcodec")
    if vc == "none":
        return False
    return (
        vc is not None
        or _format_resolution(fmt) > 0
        or (fmt.get("ext") or "").lower() in ("mp4", "mov", "webm", "m4v")
    )


def _has_audio(fmt: dict[str, Any], allow_none_muxed: bool = False) -> bool:
    ac = fmt.get("acodec")
    if ac == "none":
        return False
    if ac is not None:
        return True
    fid = str(fmt.get("format_id") or "").lower()
    proto = (fmt.get("protocol") or "").lower()
    ext = (fmt.get("ext") or "").lower()
    if fid.startswith(("dash", "v_hls")) or "m3u8" in proto or ext == "m3u8":
        return False
    return allow_none_muxed


def _pick_best_audio_fmt(
    formats: list[dict[str, Any]],
    prefer_m4a: bool = True,
    allow_none_muxed: bool = False,
) -> dict[str, Any] | None:
    audio_only = [
        f for f in formats
        if f.get("url") and f.get("vcodec") == "none" and _has_audio(f, allow_none_muxed=allow_none_muxed)
    ]
    if not audio_only:
        return None

    def score(f: dict[str, Any]) -> tuple[int, int, float]:
        ext = (f.get("ext") or "").lower()
        proto = (f.get("protocol") or "").lower()
        is_https = 1 if proto in ("http", "https") else 0
        m4a_rank = 1 if (prefer_m4a and ext == "m4a") else (1 if (not prefer_m4a and ext in ("webm", "m4a")) else 0)
        abr = float(f.get("abr") or f.get("tbr") or 0)
        return (is_https, m4a_rank, abr)

    return max(audio_only, key=score)


def _pick_best_video_fmt(formats: list[dict[str, Any]], max_res: int, include_unknown: bool = False) -> dict[str, Any] | None:
    videos = [
        f for f in formats
        if f.get("url")
        and _has_video(f)
        and (
            (0 < _format_resolution(f) <= max_res)
            or (include_unknown and _format_resolution(f) == 0)
        )
    ]
    if not videos:
        return None

    def score(f: dict[str, Any]) -> tuple[int, int, int, int, float, float]:
        res = _format_resolution(f)
        proto = (f.get("protocol") or "").lower()
        is_https = 1 if proto in ("http", "https") else 0
        ext = (f.get("ext") or "").lower()
        vcodec = (f.get("vcodec") or "").lower()
        is_avc = 1 if ("avc1" in vcodec and ext == "mp4") else 0
        is_mp4 = 1 if ext == "mp4" else 0
        fps = float(f.get("fps") or 0)
        tbr = float(f.get("tbr") or f.get("vbr") or 0)
        return (res, is_https, is_avc, is_mp4, fps, tbr)

    return max(videos, key=score)


def _unwrap_info(info: dict[str, Any] | None) -> dict[str, Any]:
    if not info:
        raise RuntimeError("Could not retrieve media info from this link.")
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        video_entry = next((e for e in entries if any(_has_video(f) for f in (e.get("formats") or []))), None)
        chosen = video_entry or (entries[0] if entries else None)
        if not chosen:
            raise RuntimeError("No downloadable video found in this post.")
        merged = dict(chosen)
        for key in ("webpage_url", "title", "uploader", "channel", "thumbnail"):
            if not merged.get(key) and info.get(key):
                merged[key] = info[key]
        return merged
    return info


class _TempCookies:
    """Context manager writing optional Netscape cookies text to an ephemeral temp file."""

    def __init__(self, cookies_txt: str | None) -> None:
        self.raw = (cookies_txt or "").strip()
        self.path: str | None = None

    def __enter__(self) -> str | None:
        if not self.raw:
            return None
        fd, p = tempfile.mkstemp(prefix="flux_ck_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as wf:
            wf.write(self.raw)
        self.path = p
        return p

    def __exit__(self, *args: Any) -> None:
        if self.path:
            try:
                Path(self.path).unlink(missing_ok=True)
            except OSError:
                pass


def _extract_youtube_id(raw_url: str) -> str:
    s = (raw_url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    try:
        p = urllib.parse.urlparse(s)
        qs = urllib.parse.parse_qs(p.query)
        if qs.get("v") and len(qs["v"][0]) == 11:
            return qs["v"][0]
        parts = [seg for seg in (p.path or "").split("/") if seg]
        if (p.hostname or "").lower().endswith("youtu.be") and parts and len(parts[0]) == 11:
            return parts[0]
        for idx, seg in enumerate(parts):
            if seg in ("shorts", "embed", "live", "v") and idx + 1 < len(parts) and len(parts[idx + 1]) == 11:
                return parts[idx + 1]
    except Exception:
        pass
    return ""


def _extract_youtube_list_id(raw_url: str) -> str:
    try:
        p = urllib.parse.urlparse((raw_url or "").strip())
        qs = urllib.parse.parse_qs(p.query)
        return (qs.get("list") or [""])[0].strip()
    except Exception:
        return ""


def _fallback_extract_youtube_piped(video_id: str) -> dict[str, Any] | None:
    """Secondary fallback via Piped/Invidious JSON mirrors if yt-dlp is IP-blocked on cloud hosts."""
    if not video_id or len(video_id) != 11:
        return None
    piped_env = [u.strip().rstrip("/") for u in os.environ.get("FLUX_PIPED_MIRRORS", "").split(",") if u.strip()]
    inv_env = [u.strip().rstrip("/") for u in os.environ.get("FLUX_INVIDIOUS_MIRRORS", "").split(",") if u.strip()]
    piped_bases = piped_env + [
        "https://pipedapi.kavin.rocks",
        "https://pipedapi.adminforge.de",
        "https://api.piped.private.coffee",
    ]
    inv_bases = inv_env + [
        "https://inv.tux.pizza",
        "https://invidious.nerdvpn.de",
        "https://yt.artemislena.eu",
    ]

    for base in piped_bases:
        try:
            r = requests.get(f"{base}/streams/{video_id}", timeout=4.5, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                continue
            data = r.json()
            formats: list[dict[str, Any]] = []
            for a in data.get("audioStreams") or []:
                if not a.get("url"):
                    continue
                mime = str(a.get("mimeType") or "")
                ext = "m4a" if "mp4" in mime or "m4a" in mime else "webm"
                formats.append({
                    "url": a["url"],
                    "ext": ext,
                    "vcodec": "none",
                    "acodec": a.get("codec") or "mp4a.40.2",
                    "abr": float(a.get("bitrate") or 128000) / 1000.0,
                    "tbr": float(a.get("bitrate") or 128000) / 1000.0,
                    "filesize": int(a.get("contentLength") or 0),
                    "protocol": "https",
                })
            for v in data.get("videoStreams") or []:
                if not v.get("url"):
                    continue
                h = int(v.get("height") or 0)
                if h <= 0:
                    m_q = re.search(r"(\d{3,4})p", str(v.get("quality") or ""))
                    h = int(m_q.group(1)) if m_q else 0
                is_vo = bool(v.get("videoOnly", True))
                formats.append({
                    "url": v["url"],
                    "ext": "mp4" if "mp4" in str(v.get("mimeType") or "") else "webm",
                    "width": int(v.get("width") or 0),
                    "height": h,
                    "vcodec": v.get("codec") or "avc1",
                    "acodec": "none" if is_vo else "mp4a.40.2",
                    "fps": float(v.get("fps") or 30),
                    "tbr": float(v.get("bitrate") or 0) / 1000.0,
                    "filesize": int(v.get("contentLength") or 0),
                    "protocol": "https",
                })
            if formats:
                return {
                    "id": video_id,
                    "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
                    "title": data.get("title") or "YouTube Video",
                    "uploader": data.get("uploader") or "YouTube",
                    "duration": float(data.get("duration") or 0),
                    "thumbnail": data.get("thumbnailUrl") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                    "tags": [],
                    "formats": formats,
                }
        except Exception:
            continue

    for base in inv_bases:
        try:
            r = requests.get(f"{base}/api/v1/videos/{video_id}", timeout=4.5, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                continue
            data = r.json()
            formats = []
            for f in (data.get("adaptiveFormats") or []) + (data.get("formatStreams") or []):
                u = f.get("url")
                if not u:
                    continue
                tp = str(f.get("type") or "")
                is_audio = tp.startswith("audio/")
                res_s = str(f.get("resolution") or "")
                m_h = re.search(r"(\d+)", res_s)
                h = int(m_h.group(1)) if m_h else 0
                formats.append({
                    "url": u,
                    "ext": str(f.get("container") or ("m4a" if is_audio else "mp4")),
                    "height": 0 if is_audio else h,
                    "vcodec": "none" if is_audio else (tp.split("codecs=")[-1].strip('"') or "avc1"),
                    "acodec": "mp4a.40.2" if (is_audio or f in (data.get("formatStreams") or [])) else "none",
                    "abr": float(f.get("bitrate") or 128000) / 1000.0 if is_audio else 0,
                    "tbr": float(f.get("bitrate") or 0) / 1000.0,
                    "fps": float(f.get("fps") or 30),
                    "filesize": int(f.get("clen") or 0),
                    "protocol": "https",
                })
            if formats:
                thumbs = data.get("videoThumbnails") or []
                thumb = thumbs[0].get("url") if thumbs and isinstance(thumbs[0], dict) else f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
                return {
                    "id": video_id,
                    "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
                    "title": data.get("title") or "YouTube Video",
                    "uploader": data.get("author") or "YouTube",
                    "duration": float(data.get("lengthSeconds") or 0),
                    "thumbnail": thumb,
                    "tags": list(data.get("keywords") or [])[:20],
                    "formats": formats,
                }
        except Exception:
            continue
    return None


def _extract_info_with_platform(
    raw_url: str,
    platform: str,
    cookies_txt: str | None = None,
) -> tuple[dict[str, Any], str]:
    url = _normalize_media_url(raw_url, platform)
    with _TempCookies(cookies_txt) as ck_path:
        opts = _base_ydl_opts(platform, cookiefile=ck_path)
        attempts: list[dict[str, Any]] = [opts]
        if platform == "youtube":
            for clients, use_imp in (
                (["default,-web"], True),
                (["android_vr"], True),
                (["ios", "web_safari"], True),
                (["tv_embedded", "mweb"], True),
                (["android", "tv_downgraded"], False),
            ):
                alt = dict(opts)
                if use_imp:
                    alt["impersonate"] = ImpersonateTarget("chrome")
                alt["extractor_args"] = {"youtube": {"player_client": clients}}
                attempts.append(alt)

        last_exc: Exception | None = None
        retry_markers = (
            "failed to extract",
            "player response",
            "bot",
            "sign in",
            "reload",
            "unavailable",
            "403",
            "forbidden",
            "requested format",
        )
        for idx, cur_opts in enumerate(attempts):
            try:
                with yt_dlp.YoutubeDL(cur_opts) as ydl:
                    raw_info = ydl.extract_info(url, download=False)
                info = _unwrap_info(raw_info)
                return info, (info.get("webpage_url") or url)
            except Exception as exc:
                last_exc = exc
                msg_low = str(exc).lower()
                if (
                    idx + 1 < len(attempts)
                    and platform == "youtube"
                    and any(k in msg_low for k in retry_markers)
                ):
                    continue
                break

    if platform == "youtube":
        vid = _extract_youtube_id(url)
        fb = _fallback_extract_youtube_piped(vid)
        if fb and fb.get("formats"):
            return fb, fb["webpage_url"]

    msg = str(last_exc or "Extraction failed")
    msg_low = msg.lower()
    if platform == "instagram" and any(k in msg_low for k in ("login", "rate-limit", "empty media", "cookies", "restricted")):
        raise RuntimeError("Instagram blocked or requires login for this link (public Reel/Post or paste cookies).")
    if platform == "youtube" and any(k in msg_low for k in ("sign in", "not a bot", "failed to extract any player response")):
        raise RuntimeError(
            "YouTube blocked cloud server IP — open Vault & Folders tab and paste YouTube cookies.txt (or use Insta / Pin / Direct links)."
        )
    raise RuntimeError(msg[:220])


def _social_bucket_match(formats: list[dict[str, Any]], target_h: int) -> dict[str, Any] | None:
    lower_bound = {
        1080: 721,
        720: 481,
        480: 361,
        360: 241,
        240: 145,
        144: 1,
    }.get(target_h, 1)
    in_bucket = [f for f in formats if f.get("url") and _has_video(f) and lower_bound <= _format_resolution(f) <= target_h]
    return _pick_best_video_fmt(in_bucket, target_h) if in_bucket else None


def probe_media(
    raw_url: str,
    expected_platform: str | None = None,
    cookies_txt: str | None = None,
) -> dict[str, Any]:
    """Extract metadata and available MP4 (<=1080p) and MP3 (<=320kbps) options for YouTube, Instagram, or Pinterest."""
    platform = detect_media_platform(raw_url)
    if expected_platform and platform != expected_platform:
        labels = {"youtube": "YouTube", "instagram": "Instagram", "pinterest": "Pinterest"}
        return {"ok": False, "error": f"Please paste a valid {labels.get(expected_platform, 'media')} link here."}
    if not platform:
        return {"ok": False, "error": "Unsupported media link."}

    is_social = platform in ("instagram", "pinterest")
    try:
        info, canonical_url = _extract_info_with_platform(raw_url, platform, cookies_txt=cookies_txt)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    formats = info.get("formats") or []
    if platform == "pinterest" and not any(f.get("url") and _has_video(f) for f in formats):
        return {"ok": False, "error": "This Pinterest Pin has no downloadable video (only Video Pins support MP4/MP3)."}

    duration = float(info.get("duration") or 0)
    best_audio = _pick_best_audio_fmt(formats, prefer_m4a=True, allow_none_muxed=is_social)
    audio_bytes = int((best_audio or {}).get("filesize") or (best_audio or {}).get("filesize_approx") or 0)
    if not audio_bytes and duration > 0:
        audio_bytes = int(duration * 16000)

    has_unknown_only = False
    highest_social = 720
    if is_social:
        res_values = [_format_resolution(f) for f in formats if f.get("url") and _has_video(f)]
        has_unknown_only = bool(res_values) and max(res_values) == 0
        highest_social = min(1080, max([r for r in res_values if r > 0], default=720))

    mp4_options: list[dict[str, Any]] = []
    avail_qualities: list[int] = []
    for h in MP4_QUALITIES:
        if is_social:
            matched_fmt = _social_bucket_match(formats, h)
            if not matched_fmt and has_unknown_only and h == 720:
                matched_fmt = _pick_best_video_fmt(formats, 1080, include_unknown=True)
            if not matched_fmt and h == 1080:
                hi = [f for f in formats if f.get("url") and _has_video(f) and _format_resolution(f) > 1080]
                if hi:
                    matched_fmt = min(hi, key=lambda f: _format_resolution(f))
        else:
            exact = [f for f in formats if f.get("url") and _has_video(f) and _format_resolution(f) == h]
            matched_fmt = _pick_best_video_fmt(exact, h)

        if matched_fmt:
            avail_qualities.append(h)
            v_sz = int(matched_fmt.get("filesize") or matched_fmt.get("filesize_approx") or 0)
            if not v_sz and duration > 0 and matched_fmt.get("tbr"):
                v_sz = int(duration * float(matched_fmt["tbr"]) * 125)
            has_own_audio = _has_audio(matched_fmt, allow_none_muxed=is_social)
            mp4_options.append({
                "quality": h,
                "label": f"{h}p",
                "tag": "Full HD" if h == 1080 else ("HD" if h == 720 else ("SD" if h == 480 else "Compact")),
                "fps": int(round(float(matched_fmt.get("fps") or 30))),
                "est_bytes": v_sz + (0 if has_own_audio else audio_bytes),
                "available": True,
            })
        else:
            mp4_options.append({
                "quality": h,
                "label": f"{h}p",
                "tag": "Unavailable",
                "fps": 0,
                "est_bytes": 0,
                "available": False,
            })

    any_audio = bool(
        best_audio
        or any(f.get("url") and _has_audio(f, allow_none_muxed=is_social) for f in formats)
    )
    mp3_options: list[dict[str, Any]] = []
    for kbps in MP3_QUALITIES:
        est_bytes = int(duration * kbps * 125) if duration > 0 else 0
        tag = "Studio" if kbps == 320 else ("High" if kbps == 256 else ("Balanced" if kbps == 192 else ("Standard" if kbps == 128 else "Lite")))
        mp3_options.append({
            "quality": kbps,
            "label": f"{kbps} kbps",
            "tag": tag if any_audio else "No Audio",
            "est_bytes": est_bytes,
            "available": any_audio,
        })

    default_mp4 = avail_qualities[0] if avail_qualities else (highest_social if is_social else 720)
    fallback_titles = {"instagram": "Instagram Reel", "pinterest": "Pinterest Video", "youtube": "YouTube Video"}
    fallback_uploaders = {"instagram": "Instagram", "pinterest": "Pinterest", "youtube": "YouTube"}
    thumbs = info.get("thumbnails") or []
    thumb = info.get("thumbnail") or (thumbs[-1].get("url") if thumbs else "")

    title_val = info.get("title") or info.get("description", "")[:80] or fallback_titles.get(platform, "Media Video")
    uploader_val = info.get("uploader") or info.get("channel") or fallback_uploaders.get(platform, "Web")
    tags_list = [str(t) for t in (info.get("tags") or [])[:25] if t]
    list_id = _extract_youtube_list_id(raw_url) if platform == "youtube" else ""
    playlist_url = f"https://www.youtube.com/playlist?list={list_id}" if list_id else ""

    return {
        "ok": True,
        "platform": platform,
        "url": canonical_url,
        "video_id": info.get("id") or "",
        "title": title_val,
        "uploader": uploader_val,
        "duration": int(duration),
        "thumbnail": thumb,
        "tags": tags_list,
        "detected_mood": classify_song_folder(title_val, tags=tags_list, uploader=uploader_val),
        "default_mp4": default_mp4,
        "mp4_options": mp4_options,
        "mp3_options": mp3_options,
        "has_playlist": bool(playlist_url),
        "playlist_url": playlist_url,
    }


def _quick_oembed_item(url: str) -> dict[str, Any]:
    plat = detect_media_platform(url) or "direct"
    vid = _extract_youtube_id(url) if plat == "youtube" else ""
    title = url
    uploader = plat.title() if plat != "direct" else "Direct Link"
    thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else ""
    if plat == "youtube" and vid:
        try:
            r = requests.get(
                "https://www.youtube.com/oembed",
                params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
                timeout=3.0,
            )
            if r.status_code == 200:
                d = r.json()
                title = str(d.get("title") or title)
                uploader = str(d.get("author_name") or uploader)
                thumb = str(d.get("thumbnail_url") or thumb)
        except Exception:
            pass
    return {
        "id": vid or f"lnk-{abs(hash(url)) % 999999}",
        "url": url,
        "title": title,
        "uploader": uploader,
        "duration": 0,
        "thumbnail": thumb,
        "platform": plat,
        "detected_mood": classify_song_folder(title, uploader=uploader),
    }


def expand_media_batch(
    raw_text: str,
    expected_platform: str | None = None,
    cookies_txt: str | None = None,
    limit: int = 35,
) -> dict[str, Any]:
    """Expand a YouTube Playlist/Album URL OR multi-line pasted links into a queueable track list."""
    lines = [ln.strip() for ln in re.split(r"[\r\n]+", raw_text or "") if ln.strip()]
    cap = max(1, min(40, int(limit or 35)))
    if not lines:
        return {"ok": False, "error": "Paste playlist URL or multiple links first."}

    if len(lines) >= 2:
        urls = [ln for ln in lines if re.match(r"^https?://", ln, re.IGNORECASE)]
        if expected_platform:
            urls = [u for u in urls if detect_media_platform(u) == expected_platform]
        urls = list(dict.fromkeys(urls))[:cap]
        if not urls:
            return {"ok": False, "error": "No valid links detected in pasted lines."}
        with ThreadPoolExecutor(max_workers=6) as pool:
            items = list(pool.map(_quick_oembed_item, urls))
        return {
            "ok": True,
            "mode": "multi_links",
            "batch_title": f"Bulk Links ({len(items)} items)",
            "items": items,
        }

    single = lines[0]
    list_id = _extract_youtube_list_id(single)
    if not list_id:
        return {"ok": False, "error": "Not a playlist or multi-link batch."}

    pl_url = f"https://www.youtube.com/playlist?list={list_id}"
    with _TempCookies(cookies_txt) as ck_path:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "playlistend": cap,
            "skip_download": True,
            "nocheckcertificate": True,
            "socket_timeout": 20,
        }
        if ck_path:
            opts["cookiefile"] = ck_path
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(pl_url, download=False)
        except Exception as exc:
            return {"ok": False, "error": f"Could not load playlist: {str(exc)[:160]}"}

    items: list[dict[str, Any]] = []
    for entry in (info or {}).get("entries") or []:
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "").strip()
        raw_u = str(entry.get("url") or "").strip()
        if not vid or len(vid) != 11:
            vid = _extract_youtube_id(raw_u)
        if not vid:
            continue
        title_s = str(entry.get("title") or "Playlist Track")
        if title_s in ("[Deleted video]", "[Private video]"):
            continue
        uploader_s = str(entry.get("channel") or entry.get("uploader") or "YouTube")
        thumbs = entry.get("thumbnails") or []
        thumb = str(thumbs[-1].get("url") or "") if (thumbs and isinstance(thumbs[-1], dict)) else ""
        if not thumb:
            thumb = str(entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
        items.append({
            "id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title_s,
            "uploader": uploader_s,
            "duration": int(round(float(entry.get("duration") or 0))),
            "thumbnail": thumb,
            "platform": "youtube",
            "detected_mood": classify_song_folder(title_s, uploader=uploader_s),
        })
    if not items:
        return {"ok": False, "error": "No playable videos found in this playlist."}
    return {
        "ok": True,
        "mode": "playlist",
        "batch_title": str((info or {}).get("title") or f"YouTube Playlist ({len(items)} tracks)"),
        "items": items,
    }


def _clean_query_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\u0900-\u097f]+", " ", (text or "").lower()).strip()


_MIX_QUERY_WORDS = {"remix", "mashup", "jukebox", "nonstop", "mix", "dj", "hour", "all", "playlist"}
_GENERIC_SEARCH_WORDS = {"song", "songs", "gaana", "gana", "video", "audio", "music", "mp3", "mp4", "hd", "full", "new", "latest"}
_ALT_QUERY_WORDS = {
    "reaction", "review", "status", "short", "shorts", "8d", "slowed", "reverb",
    "cover", "karaoke", "instrumental", "ringtone", "tutorial", "piano", "lofi", "lo",
}
_NOISE_TITLE_WORDS = (
    "reaction", "review", "whatsapp status", "status video", "8d audio", "slowed",
    "reverb", "karaoke", "ringtone", "tutorial", "piano cover", "guitar cover",
    "dance cover", "interview", "podcast", "vlog", "episode", "making of",
    "roast", "parody",
)
_OFFICIAL_TITLE_SIGNALS = (
    "official audio", "official video", "official music video", "music video",
    "full song", "full video", "lyrical", "lyrics", "audio song", "official lyric",
)
_LABEL_UPLOADER_SIGNALS = (
    "t series", "sony music", "zee music", "yrf", "tips", "saregama",
    "speed records", "vevo", "topic", "records", "music",
)


def suggest_youtube_queries(query: str, limit: int = 8) -> dict[str, Any]:
    """Return live YouTube search autocomplete suggestions while the user types a song name."""
    q = (query or "").strip()
    cap = max(1, min(10, int(limit or 8)))
    if len(q) < 2 or q.lower().startswith(("http://", "https://")) or detect_media_platform(q):
        return {"ok": True, "query": q, "suggestions": []}
    try:
        resp = requests.get(
            "https://suggestqueries.google.com/complete/search",
            params={"client": "firefox", "ds": "yt", "q": q},
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                )
            },
            timeout=3.5,
        )
        raw_list: list[Any] = []
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, list) and len(payload) >= 2 and isinstance(payload[1], list):
                raw_list = payload[1]
        seen: set[str] = set()
        suggestions: list[str] = []
        for item in raw_list:
            text = str(item or "").strip()
            low = text.lower()
            if not text or low in seen:
                continue
            seen.add(low)
            suggestions.append(text)
            if len(suggestions) >= cap:
                break
        return {"ok": True, "query": q, "suggestions": suggestions}
    except Exception:
        return {"ok": True, "query": q, "suggestions": []}


def _score_song_match(query: str, item: dict[str, Any], orig_idx: int) -> float:
    q_norm = _clean_query_text(query)
    q_tokens = q_norm.split()
    if not q_tokens:
        return float(max(0, 20 - orig_idx))

    core_tokens = [t for t in q_tokens if t not in _GENERIC_SEARCH_WORDS] or q_tokens
    core_phrase = " ".join(core_tokens)

    title_norm = _clean_query_text(item.get("title") or "")
    uploader_norm = _clean_query_text(item.get("uploader") or "")
    combined_norm = f"{title_norm} {uploader_norm}".strip()
    title_tokens = title_norm.split()
    combined_tokens = set(combined_norm.split())

    wants_mix = any(w in q_tokens for w in _MIX_QUERY_WORDS)
    wants_alt = any(w in q_tokens for w in _ALT_QUERY_WORDS)

    core_exact = sum(1 for t in core_tokens if t in combined_tokens)
    core_partial = sum(1 for t in core_tokens if any((t in ct or ct in t) for ct in combined_tokens))
    n_c = max(1, len(core_tokens))
    score = (core_exact / n_c) * 48.0 + (core_partial / n_c) * 14.0

    # Minor bonus for generic words ("song", "video", etc.) so core song match still dominates
    generic_hits = sum(1 for t in q_tokens if t in _GENERIC_SEARCH_WORDS and t in title_tokens)
    score += min(8.0, generic_hits * 4.0)

    if core_phrase in title_norm:
        score += 44.0
    elif core_phrase in combined_norm:
        score += 28.0
    if q_norm != core_phrase and q_norm in title_norm:
        score += 10.0
    if title_norm.startswith(core_phrase):
        score += 20.0

    seq_slice = title_norm[: max(len(core_phrase) + 24, 36)]
    score += difflib.SequenceMatcher(None, core_phrase, seq_slice).ratio() * 24.0

    pos = 0
    matched_seq = 0
    for t in core_tokens:
        while pos < len(title_tokens) and title_tokens[pos] != t:
            pos += 1
        if pos < len(title_tokens):
            matched_seq += 1
            pos += 1
    if matched_seq == len(core_tokens):
        score += 10.0

    if any(sig in title_norm for sig in _OFFICIAL_TITLE_SIGNALS):
        score += 18.0
    if any(sig in uploader_norm for sig in _LABEL_UPLOADER_SIGNALS):
        score += 10.0

    dur = int(item.get("duration") or 0)
    if 90 <= dur <= 540:
        score += 8.0
    elif dur > 900 and not wants_mix:
        score -= 28.0
    elif 0 < dur <= 58 and not wants_alt:
        score -= 24.0

    if not wants_alt and any(nw in title_norm for nw in _NOISE_TITLE_WORDS):
        score -= 48.0

    score += max(0.0, (15 - orig_idx) * 1.1)
    return score


def _rank_search_results(query: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not results:
        return []
    scored = [(_score_song_match(query, item, i), i, item) for i, item in enumerate(results)]
    scored.sort(key=lambda tup: (-tup[0], tup[1]))
    ranked: list[dict[str, Any]] = []
    for rank_idx, (score, _, item) in enumerate(scored):
        enriched = dict(item)
        enriched["match_score"] = round(score, 1)
        enriched["is_best_match"] = rank_idx == 0
        ranked.append(enriched)
    return ranked


def search_youtube(query: str, limit: int = 8) -> dict[str, Any]:
    """Fast flat YouTube search with auto-detection placing the closest matching song on top."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Enter a song or video name to search."}

    cap = max(1, min(12, int(limit or 8)))
    fetch_cap = min(15, max(cap + 4, 12))
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "nocheckcertificate": True,
        "socket_timeout": 15,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{fetch_cap}:{q}", download=False)
    except Exception as exc:
        return {"ok": False, "error": f"YouTube search failed: {str(exc)[:180]}"}

    results: list[dict[str, Any]] = []
    for entry in (info or {}).get("entries") or []:
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "").strip()
        raw_u = str(entry.get("url") or "").strip()
        if not vid or len(vid) != 11:
            continue
        url = raw_u if raw_u.startswith("http") else f"https://www.youtube.com/watch?v={vid}"
        thumbs = entry.get("thumbnails") or []
        thumb = str(thumbs[-1].get("url") or "") if (thumbs and isinstance(thumbs[-1], dict)) else ""
        if not thumb:
            thumb = str(entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
        title_s = str(entry.get("title") or "YouTube Video")
        uploader_s = str(entry.get("channel") or entry.get("uploader") or "YouTube")
        results.append({
            "id": vid,
            "url": url,
            "title": title_s,
            "uploader": uploader_s,
            "duration": int(round(float(entry.get("duration") or 0))),
            "thumbnail": thumb,
            "detected_mood": classify_song_folder(title_s, query=q, uploader=uploader_s),
        })

    if not results:
        return {"ok": False, "error": "No songs or videos found for this search."}
    ranked = _rank_search_results(q, results)[:cap]
    return {"ok": True, "query": q, "results": ranked}


def resolve_media_streams(
    raw_url: str,
    media_type: str,
    quality: int,
    platform: str | None = None,
    cookies_txt: str | None = None,
) -> dict[str, Any]:
    """Resolve fresh video/audio stream URLs and headers for downloading."""
    detected = platform or detect_media_platform(raw_url) or "youtube"
    is_social = detected in ("instagram", "pinterest")
    info, canonical_url = _extract_info_with_platform(raw_url, detected, cookies_txt=cookies_txt)

    formats = info.get("formats") or []
    fallback_titles = {"instagram": "Instagram_Media", "pinterest": "Pinterest_Media", "youtube": "YouTube_Media"}
    title = info.get("title") or fallback_titles.get(detected, "Media_File")
    uploader = info.get("uploader") or info.get("channel") or ""
    page_headers = info.get("http_headers") or {}

    def _is_direct_http(fmt: dict[str, Any] | None) -> bool:
        if fmt is None:
            return True
        proto = (fmt.get("protocol") or "").lower()
        ext = (fmt.get("ext") or "").lower()
        u = (fmt.get("url") or "").lower()
        if "m3u8" in proto or ext == "m3u8" or ".m3u8" in u:
            return False
        return proto in ("http", "https") or (proto == "" and u.startswith(("http://", "https://")))

    def attach_headers(fmt: dict[str, Any] | None) -> dict[str, Any] | None:
        if fmt is None:
            return None
        merged = dict(fmt)
        h = dict(page_headers)
        h.update(fmt.get("http_headers") or {})
        merged["http_headers"] = h
        return merged

    if media_type == "mp3":
        a_fmt = _pick_best_audio_fmt(formats, prefer_m4a=False, allow_none_muxed=is_social)
        if not a_fmt:
            muxed = [f for f in formats if f.get("url") and _has_audio(f, allow_none_muxed=is_social)]
            if not muxed:
                raise RuntimeError("No audio stream found for this video.")
            a_fmt = max(muxed, key=lambda f: float(f.get("abr") or f.get("tbr") or _format_resolution(f) or 0))
        a_fmt = attach_headers(a_fmt)
        thumbs = info.get("thumbnails") or []
        thumb = info.get("thumbnail") or (thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else "")
        return {
            "platform": detected,
            "url": canonical_url,
            "video_id": info.get("id") or _extract_youtube_id(canonical_url),
            "duration": float(info.get("duration") or 0),
            "thumbnail": thumb,
            "title": title,
            "uploader": uploader,
            "tags": [str(t) for t in (info.get("tags") or [])[:25] if t],
            "media_type": "mp3",
            "quality": quality,
            "video": None,
            "audio": a_fmt,
            "direct_https": _is_direct_http(a_fmt),
        }

    cap = min(1080, max(144, quality))
    v_fmt = _pick_best_video_fmt(formats, cap, include_unknown=is_social)
    if not v_fmt and is_social:
        any_v = [f for f in formats if f.get("url") and _has_video(f)]
        if any_v:
            v_fmt = min(any_v, key=lambda f: _format_resolution(f) or 9999)
    if not v_fmt:
        raise RuntimeError("No MP4 video stream available for this link.")

    has_own_audio = _has_audio(v_fmt, allow_none_muxed=is_social)
    a_fmt = None if has_own_audio else _pick_best_audio_fmt(formats, prefer_m4a=True, allow_none_muxed=is_social)
    if not has_own_audio and not a_fmt:
        muxed = [
            f for f in formats
            if f.get("url") and _has_video(f) and _has_audio(f, allow_none_muxed=is_social)
            and (_format_resolution(f) <= cap or _format_resolution(f) == 0)
        ]
        if muxed:
            v_fmt = max(muxed, key=lambda f: _format_resolution(f))
            a_fmt = None

    v_fmt = attach_headers(v_fmt)
    a_fmt = attach_headers(a_fmt)
    v_direct = _is_direct_http(v_fmt)
    a_direct = _is_direct_http(a_fmt)

    eff_q = _format_resolution(v_fmt) or quality
    if eff_q > 1080:
        eff_q = 1080

    return {
        "platform": detected,
        "url": canonical_url,
        "title": title,
        "uploader": uploader,
        "tags": [str(t) for t in (info.get("tags") or [])[:25] if t],
        "media_type": "mp4",
        "quality": eff_q,
        "video": v_fmt,
        "audio": a_fmt,
        "direct_https": v_direct and a_direct,
    }


def resolve_audio_stream_url(raw_url: str, cookies_txt: str | None = None) -> dict[str, Any]:
    """Resolve an iOS Safari / Android / PC compatible direct audio/m4a/mp4 playback stream."""
    detected = detect_media_platform(raw_url)
    if not detected:
        raise RuntimeError("Unsupported audio URL")
    is_social = detected in ("instagram", "pinterest")
    info, canonical_url = _extract_info_with_platform(raw_url, detected, cookies_txt=cookies_txt)
    formats = info.get("formats") or []
    page_headers = info.get("http_headers") or {}

    def _is_direct_http(fmt: dict[str, Any] | None) -> bool:
        if not fmt:
            return False
        proto = (fmt.get("protocol") or "").lower()
        ext = (fmt.get("ext") or "").lower()
        u = (fmt.get("url") or "").lower()
        if "m3u8" in proto or ext == "m3u8" or ".m3u8" in u:
            return False
        return proto in ("http", "https") or (proto == "" and u.startswith(("http://", "https://")))

    # Prefer m4a (AAC inside MP4 container) for universal playback across iOS Safari, Android, and PC
    candidates: list[dict[str, Any]] = []
    a_m4a = _pick_best_audio_fmt(formats, prefer_m4a=True, allow_none_muxed=is_social)
    if a_m4a:
        candidates.append(a_m4a)
    # Include direct progressive MP4/audio formats in case m4a wasn't direct HTTP (e.g. mobile/iOS)
    for f in formats:
        if f.get("url") and _has_audio(f, allow_none_muxed=is_social) and _is_direct_http(f):
            ext = (f.get("ext") or "").lower()
            if ext in ("m4a", "mp4", "mp3", "aac", "mov"):
                candidates.append(f)

    chosen = next((f for f in candidates if _is_direct_http(f) and (f.get("ext") or "").lower() in ("m4a", "mp4", "mp3", "aac")), None)
    if not chosen:
        chosen = next((f for f in candidates if _is_direct_http(f)), None)
    if not chosen or not chosen.get("url"):
        raise RuntimeError("No playable direct audio stream found for this link.")

    ext = (chosen.get("ext") or "m4a").lower()
    mime = "audio/mpeg" if ext == "mp3" else ("audio/mp4" if ext in ("m4a", "aac") else "video/mp4")
    headers = dict(page_headers)
    headers.update(chosen.get("http_headers") or {})
    title_val = info.get("title") or "FluxDL Audio"
    uploader_val = info.get("uploader") or info.get("channel") or detected.title()
    thumbs = info.get("thumbnails") or []
    thumb = info.get("thumbnail") or (thumbs[-1].get("url") if thumbs else "")
    tags_list = [str(t) for t in (info.get("tags") or [])[:25] if t]

    return {
        "ok": True,
        "platform": detected,
        "url": canonical_url,
        "stream_url": chosen["url"],
        "mime_type": mime,
        "headers": headers,
        "title": title_val,
        "uploader": uploader_val,
        "thumbnail": thumb,
        "detected_mood": classify_song_folder(title_val, tags=tags_list, uploader=uploader_val),
    }


def ffmpeg_mux_mp4(video_path: Path, audio_path: Path | None, out_mp4: Path, vcodec: str = "") -> None:
    ff, _ = find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg binary not found — required to prepare MP4.")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    if audio_path is None:
        if "avc" in (vcodec or "").lower() or not vcodec:
            cmd = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video_path),
                "-c", "copy",
                "-movflags", "+faststart",
                str(out_mp4),
            ]
        else:
            cmd = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video_path),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(out_mp4),
            ]
    else:
        a_ext = audio_path.suffix.lower()
        audio_args = ["-c:a", "copy"] if a_ext in (".m4a", ".aac", ".mp4") else ["-c:a", "aac", "-b:a", "192k"]
        cmd = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-i", str(audio_path),
            "-c:v", "copy",
            *audio_args,
            "-movflags", "+faststart",
            str(out_mp4),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if res.returncode != 0:
        if audio_path is not None:
            cmd_fb = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video_path), "-i", str(audio_path),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(out_mp4),
            ]
            res2 = subprocess.run(cmd_fb, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
            if res2.returncode == 0:
                return
        raise RuntimeError(f"FFmpeg MP4 merge error: {(res.stderr or '')[:160]}")


def _fetch_intro_outro_trim(video_id: str, duration_sec: float) -> tuple[float, float | None]:
    """Query SponsorBlock public API for non-music intro/outro segments on music videos."""
    if not video_id or len(video_id) != 11:
        return 0.0, None
    try:
        resp = requests.get(
            "https://sponsor.ajay.app/api/skipSegments",
            params={"videoID": video_id, "categories": json.dumps(["music_offtopic", "intro", "outro"])},
            timeout=2.4,
        )
        if resp.status_code != 200:
            return 0.0, None
        segs = resp.json()
        if not isinstance(segs, list):
            return 0.0, None
        trim_start = 0.0
        trim_end: float | None = None
        for entry in segs:
            seg = entry.get("segment") if isinstance(entry, dict) else None
            if not isinstance(seg, list) or len(seg) < 2:
                continue
            s0, s1 = float(seg[0] or 0), float(seg[1] or 0)
            if s0 <= 3.5 and s1 > trim_start and s1 < (duration_sec * 0.45 if duration_sec > 20 else 75.0):
                trim_start = round(s1, 2)
            elif duration_sec > 25 and s1 >= duration_sec - 4.0 and s0 > duration_sec * 0.55:
                if trim_end is None or s0 < trim_end:
                    trim_end = round(s0, 2)
        if trim_end is not None and trim_end <= trim_start + 8.0:
            trim_end = None
        return trim_start, trim_end
    except Exception:
        return 0.0, None


def _download_thumb_file(thumb_url: str, tmp_dir: Path) -> Path | None:
    if not thumb_url or not thumb_url.startswith(("http://", "https://")):
        return None
    try:
        resp = requests.get(
            thumb_url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": ""},
            timeout=6,
            stream=True,
        )
        if resp.status_code >= 400:
            return None
        raw = resp.content[: 4 * 1024 * 1024]
        if len(raw) < 256:
            return None
        out = tmp_dir / "cover_art.img"
        out.write_bytes(raw)
        return out
    except Exception:
        return None


def ffmpeg_convert_mp3(
    audio_path: Path,
    out_mp3: Path,
    kbps: int,
    title: str = "",
    artist: str = "",
    mood_folder: str = "",
    thumbnail_url: str = "",
    trim_intro: bool = False,
    video_id: str = "",
    duration_sec: float = 0.0,
) -> None:
    ff, _ = find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg binary not found — required to convert audio to MP3.")

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    trim_start = 0.0
    trim_end: float | None = None
    if trim_intro:
        trim_start, trim_end = _fetch_intro_outro_trim(video_id, duration_sec)

    cover_path = _download_thumb_file(thumbnail_url, out_mp3.parent)

    def _build_cmd(use_cover: bool, use_trim: bool) -> list[str]:
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"]
        if use_trim and trim_start > 0.25:
            cmd.extend(["-ss", str(trim_start)])
        if use_trim and trim_end is not None and trim_end > trim_start + 5.0:
            cmd.extend(["-to", str(trim_end)])
        cmd.extend(["-i", str(audio_path)])
        if use_cover and cover_path and cover_path.exists():
            cmd.extend(["-i", str(cover_path), "-map", "0:a", "-map", "1:v", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic"])
            cmd.extend(["-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"])
        else:
            cmd.append("-vn")
        if use_trim:
            cmd.extend(["-af", "silenceremove=start_periods=1:start_duration=0.35:start_threshold=-45dB"])
        cmd.extend(["-c:a", "libmp3lame", "-b:a", f"{kbps}k", "-id3v2_version", "3"])
        if title:
            cmd.extend(["-metadata", f"title={title}"])
        if artist:
            cmd.extend(["-metadata", f"artist={artist}"])
        if mood_folder:
            cmd.extend(["-metadata", f"genre={mood_folder}", "-metadata", f"album=FluxDL · {mood_folder}"])
        elif artist:
            cmd.extend(["-metadata", f"album={artist}"])
        cmd.append(str(out_mp3))
        return cmd

    try:
        attempts = [
            _build_cmd(bool(cover_path), bool(trim_intro)),
            _build_cmd(False, bool(trim_intro)),
            _build_cmd(False, False),
        ]
        last_err = ""
        for cmd in attempts:
            res = subprocess.run(cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
            if res.returncode == 0 and out_mp3.exists() and out_mp3.stat().st_size > 1024:
                return
            last_err = res.stderr or ""
        if "does not contain any stream" in last_err.lower() or "matches no streams" in last_err.lower():
            raise RuntimeError("This video has no audio track to extract as MP3.")
        raise RuntimeError(f"FFmpeg MP3 conversion error: {last_err[:160]}")
    finally:
        if cover_path:
            cover_path.unlink(missing_ok=True)
