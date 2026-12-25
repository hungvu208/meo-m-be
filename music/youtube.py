from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp
import yt_dlp

logger = logging.getLogger(__name__)

_YOUTUBEI_SEARCH_URL = "https://www.youtube.com/youtubei/v1/search?prettyPrint=false"
_YOUTUBEI_HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
}
_SEARCH_CACHE_TTL_SECONDS = 300.0
_SEARCH_CACHE_MAX_ENTRIES = 128


def _parse_duration_text(text: str | None) -> int | None:
    """Parse YouTube duration strings like '4:32' or '1:02:15' into seconds."""
    if not text:
        return None
    parts = text.strip().split(":")
    if not (2 <= len(parts) <= 3):
        return None
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def _extract_runs_text(obj: Any) -> str:
    if not isinstance(obj, dict):
        return ""
    simple = obj.get("simpleText")
    if isinstance(simple, str) and simple:
        return simple.strip()
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(str(r.get("text", "")) for r in runs if isinstance(r, dict)).strip()
    return ""


def _parse_youtubei_search_response(
    body: dict[str, Any],
    *,
    limit: int,
    requester_id: int | None = None,
    requester_name: str | None = None,
) -> list[Track]:
    """Parse videoRenderer entries from YouTube's youtubei/v1/search JSON response."""
    tracks: list[Track] = []
    seen_ids: set[str] = set()

    def _walk(node: Any) -> None:
        if len(tracks) >= limit:
            return
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict):
                vid = vr.get("videoId")
                if isinstance(vid, str) and vid and vid not in seen_ids:
                    seen_ids.add(vid)
                    title = _extract_runs_text(vr.get("title")) or "Không rõ tiêu đề"
                    uploader = (
                        _extract_runs_text(vr.get("ownerText"))
                        or _extract_runs_text(vr.get("longBylineText"))
                        or _extract_runs_text(vr.get("shortBylineText"))
                        or None
                    )
                    length_text = _extract_runs_text(vr.get("lengthText"))
                    duration = _parse_duration_text(length_text)

                    is_live = False
                    if duration is None:
                        badges = vr.get("badges") or []
                        for badge in badges:
                            label = str(
                                badge.get("metadataBadgeRenderer", {}).get("label", "")
                            ).upper()
                            style = str(
                                badge.get("metadataBadgeRenderer", {}).get("style", "")
                            ).upper()
                            if "LIVE" in label or "LIVE" in style:
                                is_live = True
                                break

                    thumb_list = vr.get("thumbnail", {}).get("thumbnails") or []
                    thumbnail = None
                    if isinstance(thumb_list, list) and thumb_list:
                        last_url = thumb_list[-1].get("url")
                        if isinstance(last_url, str) and last_url:
                            thumbnail = last_url
                    if not thumbnail:
                        thumbnail = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

                    tracks.append(
                        Track(
                            title=title,
                            webpage_url=f"https://www.youtube.com/watch?v={vid}",
                            duration=duration,
                            uploader=uploader,
                            thumbnail=thumbnail,
                            is_live=is_live,
                            requester_id=requester_id,
                            requester_name=requester_name,
                        )
                    )
                return
            for value in node.values():
                if isinstance(value, (dict, list)):
                    _walk(value)
                    if len(tracks) >= limit:
                        return
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk(item)
                    if len(tracks) >= limit:
                        return

    _walk(body)
    return tracks


def resolve_deno_executable() -> str | None:
    """Locate deno executable in the current Python environment or system PATH."""
    exe_dir = Path(sys.executable).resolve().parent
    for candidate_name in ("deno.exe", "deno"):
        candidate = exe_dir / candidate_name
        if candidate.is_file():
            return str(candidate)
    return shutil.which("deno")


class YouTubeError(Exception):
    """Raised when YouTube search or extraction fails."""


@dataclass
class Track:
    """Represents a YouTube track queued or currently playing."""

    title: str
    webpage_url: str
    duration: int | None = None
    uploader: str | None = None
    thumbnail: str | None = None
    is_live: bool = False
    requester_id: int | None = None
    requester_name: str | None = None
    stream_url: str | None = None
    http_headers: dict[str, str] = field(default_factory=dict)

    @property
    def formatted_duration(self) -> str:
        if self.is_live:
            return "LIVE"
        if self.duration is None or self.duration < 0:
            return "Không rõ"
        total = int(self.duration)
        hours, remainder = divmod(total, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours > 0:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"


def is_url(text: str) -> bool:
    """Return True if text looks like an HTTP(S) URL."""
    parsed = urlparse(text.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def is_playlist_url(url: str) -> bool:
    """Return True if URL explicitly targets a YouTube playlist (not a single watch?v=...&list=RD mix)."""
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    path = parsed.path.rstrip("/").lower()
    if path.endswith("/playlist") and "list" in query:
        return True
    if "list" in query and "v" not in query:
        return True
    return False


def _pick_thumbnail(info: dict[str, Any]) -> str | None:
    thumb = info.get("thumbnail")
    if isinstance(thumb, str) and thumb:
        return thumb
    thumbnails = info.get("thumbnails")
    if isinstance(thumbnails, list) and thumbnails:
        for item in reversed(thumbnails):
            if isinstance(item, dict) and item.get("url"):
                return str(item["url"])
    video_id = info.get("id")
    if isinstance(video_id, str) and len(video_id) == 11:
        return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return None


def _normalize_webpage_url(info: dict[str, Any]) -> str:
    for key in ("webpage_url", "original_url"):
        val = info.get(key)
        if isinstance(val, str) and val.startswith(("http://", "https://")):
            return val
    raw_url = info.get("url")
    if isinstance(raw_url, str) and raw_url.startswith(("http://", "https://")):
        return raw_url
    video_id = info.get("id")
    if isinstance(video_id, str) and video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def _is_non_video_search_entry(info: dict[str, Any]) -> bool:
    """Return True if a yt-dlp search entry is a channel/playlist tab rather than a video."""
    ie_key = str(info.get("ie_key") or "").lower()
    if ie_key and ie_key not in {"youtube", "generic"}:
        return True
    url = _normalize_webpage_url(info).lower()
    if any(part in url for part in ("/channel/", "/@", "/c/", "/user/", "/playlist?")):
        return True
    return False


def _entry_to_track(
    info: dict[str, Any],
    *,
    requester_id: int | None = None,
    requester_name: str | None = None,
    include_stream: bool = False,
    videos_only: bool = False,
) -> Track | None:
    if videos_only and _is_non_video_search_entry(info):
        return None
    webpage_url = _normalize_webpage_url(info)
    if not webpage_url:
        return None

    title = str(info.get("title") or "Không rõ tiêu đề").strip()
    duration_raw = info.get("duration")
    duration = int(duration_raw) if isinstance(duration_raw, (int, float)) else None
    uploader = info.get("uploader") or info.get("channel") or info.get("artist")
    is_live = bool(info.get("is_live") or info.get("live_status") == "is_live")

    stream_url: str | None = None
    http_headers: dict[str, str] = {}
    if include_stream:
        candidate = info.get("url")
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            # Avoid mistaking the webpage URL itself for a direct audio stream URL.
            if candidate != webpage_url and "youtube.com/watch" not in candidate:
                stream_url = candidate
        headers = info.get("http_headers")
        if isinstance(headers, dict):
            http_headers = {str(k): str(v) for k, v in headers.items()}

    return Track(
        title=title,
        webpage_url=webpage_url,
        duration=duration,
        uploader=str(uploader) if uploader else None,
        thumbnail=_pick_thumbnail(info),
        is_live=is_live,
        requester_id=requester_id,
        requester_name=requester_name,
        stream_url=stream_url,
        http_headers=http_headers,
    )


class YouTubeService:
    """Async wrapper around yt-dlp for searching and resolving YouTube audio."""

    def __init__(
        self,
        *,
        cookies_file: str | None = None,
        cookies_from_browser: str | None = None,
        max_playlist_items: int = 50,
    ) -> None:
        self.cookies_file = cookies_file
        self.cookies_from_browser = cookies_from_browser
        self.max_playlist_items = max(1, max_playlist_items)
        self.deno_executable = resolve_deno_executable()
        self._http_session: aiohttp.ClientSession | None = None
        self._search_cache: dict[tuple[str, int], tuple[float, list[Track]]] = {}

    @property
    def has_cookies(self) -> bool:
        return bool(
            (self.cookies_file and os.path.isfile(self.cookies_file))
            or self.cookies_from_browser
        )

    async def _get_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession(
                headers=_YOUTUBEI_HEADERS,
                timeout=aiohttp.ClientTimeout(total=8),
            )
        return self._http_session

    async def close(self) -> None:
        if self._http_session is not None and not self._http_session.closed:
            await self._http_session.close()
            self._http_session = None

    def _base_options(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            # Prefer HLS audio-only (e.g. 234/233) or progressive mp4 (18) before DASH webm/m4a
            # because YouTube returns HTTP 403 on DASH 251/140 without a PO token.
            "format": (
                "bestaudio[protocol*=m3u8]/"
                "best[ext=mp4][acodec!=none][protocol^=http]/"
                "bestaudio/best"
            ),
            "quiet": True,
            "no_warnings": True,
            "default_search": "ytsearch",
            "ignoreerrors": False,
            "nocheckcertificate": False,
        }
        if self.deno_executable:
            opts["js_runtimes"] = {"deno": {"path": self.deno_executable}}
        if self.cookies_file and os.path.isfile(self.cookies_file):
            opts["cookiefile"] = self.cookies_file
        elif self.cookies_from_browser:
            parts = [p.strip() for p in self.cookies_from_browser.split(":", 1)]
            opts["cookiesfrombrowser"] = tuple(p for p in parts if p)
        return opts

    def _fast_stream_extra_options(self) -> dict[str, Any]:
        """Skip slow JS-challenge clients when cookies aren't needed (3-4x faster)."""
        return {
            "noplaylist": True,
            "extract_flat": False,
            "extractor_args": {
                "youtube": {
                    "player_client": ["visionos"],
                    "player_skip": ["js"],
                }
            },
        }

    def _extract_sync(self, query: str, extra_opts: dict[str, Any]) -> dict[str, Any]:
        opts = self._base_options()
        opts.update(extra_opts)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                data = ydl.extract_info(query, download=False)
        except yt_dlp.utils.DownloadError as exc:
            logger.warning("yt-dlp DownloadError for %r: %s", query, exc)
            raise YouTubeError(f"Không thể lấy dữ liệu từ YouTube: {exc}") from exc
        except Exception as exc:
            logger.exception("Unexpected yt-dlp failure for %r", query)
            raise YouTubeError(f"Lỗi khi truy vấn YouTube: {exc}") from exc

        if not isinstance(data, dict):
            raise YouTubeError("Không tìm thấy kết quả phù hợp trên YouTube.")
        return data

    async def _fast_youtubei_search(
        self,
        query: str,
        *,
        limit: int,
        requester_id: int | None = None,
        requester_name: str | None = None,
    ) -> list[Track]:
        session = await self._get_http_session()
        payload = {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": "2.20250101.00.00",
                    "hl": "vi",
                    "gl": "VN",
                }
            },
            "query": query,
            "params": "EgIQAQ%3D%3D",  # Videos only
        }
        async with session.post(_YOUTUBEI_SEARCH_URL, json=payload) as resp:
            if resp.status != 200:
                raise YouTubeError(f"YouTube search HTTP {resp.status}")
            body = await resp.json()
        return _parse_youtubei_search_response(
            body,
            limit=limit,
            requester_id=requester_id,
            requester_name=requester_name,
        )

    async def search(
        self,
        query: str,
        *,
        limit: int = 5,
        requester_id: int | None = None,
        requester_name: str | None = None,
    ) -> list[Track]:
        """Search YouTube and return up to `limit` tracks with direct YouTube links."""
        cleaned = query.strip()
        if not cleaned:
            raise YouTubeError("Vui lòng nhập từ khóa cần tìm.")

        limit = max(1, min(limit, 10))
        cache_key = (cleaned.casefold(), limit)
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached is not None and (now - cached[0]) < _SEARCH_CACHE_TTL_SECONDS:
            return [
                Track(
                    title=t.title,
                    webpage_url=t.webpage_url,
                    duration=t.duration,
                    uploader=t.uploader,
                    thumbnail=t.thumbnail,
                    is_live=t.is_live,
                    requester_id=requester_id,
                    requester_name=requester_name,
                )
                for t in cached[1]
            ]

        tracks: list[Track] = []
        try:
            tracks = await self._fast_youtubei_search(
                cleaned,
                limit=limit,
                requester_id=requester_id,
                requester_name=requester_name,
            )
        except Exception as exc:
            logger.debug("Fast YouTube search failed for %r, falling back to yt-dlp: %s", cleaned, exc)

        if not tracks:
            search_expr = f"ytsearch{limit}:{cleaned}"
            data = await asyncio.to_thread(
                self._extract_sync,
                search_expr,
                {
                    "extract_flat": "in_playlist",
                    "noplaylist": True,
                    "ignoreerrors": True,
                },
            )

            entries = data.get("entries") or []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                track = _entry_to_track(
                    entry,
                    requester_id=requester_id,
                    requester_name=requester_name,
                    include_stream=False,
                    videos_only=True,
                )
                if track is not None:
                    tracks.append(track)

        if not tracks:
            raise YouTubeError(f"Không tìm thấy video nào cho từ khóa: `{cleaned}`")

        if len(self._search_cache) >= _SEARCH_CACHE_MAX_ENTRIES:
            oldest_key = min(self._search_cache, key=lambda k: self._search_cache[k][0])
            self._search_cache.pop(oldest_key, None)
        self._search_cache[cache_key] = (now, list(tracks))
        return tracks

    async def resolve_query(
        self,
        query: str,
        *,
        requester_id: int | None = None,
        requester_name: str | None = None,
    ) -> list[Track]:
        """Resolve a YouTube URL (single video or playlist) or search text (top result) into Track(s)."""
        cleaned = query.strip()
        if not cleaned:
            raise YouTubeError("Vui lòng nhập tên bài hát hoặc link YouTube.")

        if not is_url(cleaned):
            # Fast keyword search (~0.5s): returns the top video immediately; stream URL is
            # resolved by the player right before playback.
            results = await self.search(
                cleaned,
                limit=1,
                requester_id=requester_id,
                requester_name=requester_name,
            )
            return [results[0]]

        playlist = is_playlist_url(cleaned)
        extra_opts: dict[str, Any] = {
            "noplaylist": not playlist,
            "extract_flat": "in_playlist" if playlist else False,
            "ignoreerrors": playlist,
        }
        if playlist:
            extra_opts["playlistend"] = self.max_playlist_items
        elif not self.has_cookies:
            extra_opts = self._fast_stream_extra_options()

        try:
            data = await asyncio.to_thread(self._extract_sync, cleaned, extra_opts)
        except YouTubeError:
            if not playlist and not self.has_cookies:
                # Fallback to default yt-dlp extraction if fast client failed.
                data = await asyncio.to_thread(
                    self._extract_sync,
                    cleaned,
                    {"noplaylist": True, "extract_flat": False},
                )
            else:
                raise

        if "entries" in data and isinstance(data["entries"], list):
            tracks: list[Track] = []
            for entry in data["entries"]:
                if not isinstance(entry, dict):
                    continue
                track = _entry_to_track(
                    entry,
                    requester_id=requester_id,
                    requester_name=requester_name,
                    include_stream=not playlist,
                )
                if track is not None:
                    tracks.append(track)
                if len(tracks) >= self.max_playlist_items:
                    break
            if not tracks:
                raise YouTubeError("Không tìm thấy bài hát hợp lệ để phát.")
            return tracks

        track = _entry_to_track(
            data,
            requester_id=requester_id,
            requester_name=requester_name,
            include_stream=True,
        )
        if track is None:
            raise YouTubeError("Không thể đọc thông tin video từ link đã cung cấp.")
        return [track]

    async def get_stream_info(self, track: Track, *, force_refresh: bool = False) -> tuple[str, dict[str, str]]:
        """Return a fresh direct audio stream URL and HTTP headers for a Track."""
        if track.stream_url and not force_refresh:
            return track.stream_url, track.http_headers

        if not self.has_cookies:
            try:
                data = await asyncio.to_thread(
                    self._extract_sync,
                    track.webpage_url,
                    self._fast_stream_extra_options(),
                )
            except YouTubeError:
                data = await asyncio.to_thread(
                    self._extract_sync,
                    track.webpage_url,
                    {"noplaylist": True, "extract_flat": False},
                )
        else:
            data = await asyncio.to_thread(
                self._extract_sync,
                track.webpage_url,
                {"noplaylist": True, "extract_flat": False},
            )

        # Update metadata if track came from flat search/playlist extraction.
        if not track.duration and isinstance(data.get("duration"), (int, float)):
            track.duration = int(data["duration"])
        if not track.uploader:
            uploader = data.get("uploader") or data.get("channel")
            if uploader:
                track.uploader = str(uploader)
        if not track.thumbnail:
            track.thumbnail = _pick_thumbnail(data)
        track.is_live = bool(data.get("is_live") or data.get("live_status") == "is_live")

        stream_url = data.get("url")
        if not isinstance(stream_url, str) or not stream_url.startswith(("http://", "https://")):
            raise YouTubeError(f"Không lấy được luồng âm thanh cho: {track.title}")

        headers_raw = data.get("http_headers")
        headers = (
            {str(k): str(v) for k, v in headers_raw.items()}
            if isinstance(headers_raw, dict)
            else {}
        )
        track.stream_url = stream_url
        track.http_headers = headers
        return stream_url, headers
