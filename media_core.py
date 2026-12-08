# FluxDL-Web/media_core.py
"""Cross-platform media extraction, stream probing, classification, and FFmpeg helpers."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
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
        "socket_timeout": 20,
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


def _extract_info_with_platform(
    raw_url: str,
    platform: str,
    cookies_txt: str | None = None,
) -> tuple[dict[str, Any], str]:
    url = _normalize_media_url(raw_url, platform)
    with _TempCookies(cookies_txt) as ck_path:
        opts = _base_ydl_opts(platform, cookiefile=ck_path)
        attempts: list[dict[str, Any]] = [opts]
        if platform == "youtube" and not ck_path:
            alt = dict(opts)
            alt["extractor_args"] = {"youtube": {"player_client": ["tv", "mweb", "android"]}}
            attempts.append(alt)

        last_exc: Exception | None = None
        for idx, cur_opts in enumerate(attempts):
            try:
                with yt_dlp.YoutubeDL(cur_opts) as ydl:
                    raw_info = ydl.extract_info(url, download=False)
                info = _unwrap_info(raw_info)
                return info, (info.get("webpage_url") or url)
            except Exception as exc:
                last_exc = exc
                msg_low = str(exc).lower()
                if idx == 0 and platform == "youtube" and any(
                    k in msg_low for k in ("bot", "sign in", "403", "forbidden")
                ) and len(attempts) > 1:
                    continue
                break

    msg = str(last_exc or "Extraction failed")
    msg_low = msg.lower()
    if platform == "instagram" and any(k in msg_low for k in ("login", "rate-limit", "empty media", "cookies", "restricted")):
        raise RuntimeError("Instagram blocked or requires login for this link (public Reel/Post or paste cookies).")
    if platform == "youtube" and ("sign in" in msg_low or "not a bot" in msg_low):
        raise RuntimeError("YouTube asked for session verification on cloud IP — paste optional YouTube Cookies in Settings / Vault.")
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
    }


def search_youtube(query: str, limit: int = 8) -> dict[str, Any]:
    """Fast flat YouTube search returning playable songs/videos with thumbnails and durations."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Enter a song or video name to search."}

    cap = max(1, min(12, int(limit or 8)))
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
            info = ydl.extract_info(f"ytsearch{cap}:{q}", download=False)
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
    return {"ok": True, "query": q, "results": results}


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
        return {
            "platform": detected,
            "url": canonical_url,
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


def ffmpeg_convert_mp3(
    audio_path: Path,
    out_mp3: Path,
    kbps: int,
    title: str = "",
    artist: str = "",
    mood_folder: str = "",
) -> None:
    ff, _ = find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg binary not found — required to convert audio to MP3.")

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(audio_path),
        "-vn",
        "-c:a", "libmp3lame",
        "-b:a", f"{kbps}k",
        "-id3v2_version", "3",
    ]
    if title:
        cmd.extend(["-metadata", f"title={title}"])
    if artist:
        cmd.extend(["-metadata", f"artist={artist}"])
    if mood_folder:
        cmd.extend(["-metadata", f"genre={mood_folder}", "-metadata", f"album=FluxDL · {mood_folder}"])
    cmd.append(str(out_mp3))

    res = subprocess.run(cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if res.returncode != 0:
        err = res.stderr or ""
        if "does not contain any stream" in err.lower() or "matches no streams" in err.lower():
            raise RuntimeError("This video has no audio track to extract as MP3.")
        raise RuntimeError(f"FFmpeg MP3 conversion error: {err[:160]}")
