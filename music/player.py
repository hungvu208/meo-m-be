from __future__ import annotations

import asyncio
import io
import logging
import os
import shlex
import shutil
import time
from collections import deque
from enum import Enum

import discord

from .views import (
    DEFAULT_VOLUME_PERCENT,
    MAX_VOLUME_PERCENT,
    PlayerControlView,
    format_volume_bar,
    volume_emoji,
)
from .youtube import Track, YouTubeError, YouTubeService

logger = logging.getLogger(__name__)

FFMPEG_BEFORE_OPTIONS = (
    "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -nostdin"
)
FFMPEG_HLS_BEFORE_OPTIONS = "-nostdin"
FFMPEG_OPTIONS = "-vn"


class _StderrRingBuffer(io.RawIOBase):
    """Captures the tail of FFmpeg stderr for diagnostics without blocking the pipe."""

    def __init__(self, max_bytes: int = 4096) -> None:
        self._buf = bytearray()
        self._max_bytes = max_bytes

    def writable(self) -> bool:
        return True

    def write(self, b: bytes | bytearray | memoryview) -> int:
        if not b:
            time.sleep(0.05)
            return 0
        data = bytes(b)
        self._buf.extend(data)
        if len(self._buf) > self._max_bytes:
            del self._buf[: len(self._buf) - self._max_bytes]
        return len(data)

    def get_text(self) -> str:
        return self._buf.decode("utf-8", errors="replace").strip()


class TrackedPCMVolumeTransformer(discord.PCMVolumeTransformer):
    """PCMVolumeTransformer that counts frames and exposes FFmpeg errors/stderr."""

    def __init__(
        self,
        original: discord.FFmpegPCMAudio,
        *,
        volume: float = 0.5,
        stderr_buffer: _StderrRingBuffer | None = None,
    ) -> None:
        super().__init__(original, volume=volume)
        self.frames_read: int = 0
        self.started_at: float = time.monotonic()
        self.stderr_buffer = stderr_buffer

    @property
    def _current_error(self) -> Exception | None:
        return getattr(self.original, "_current_error", None)

    def read(self) -> bytes:
        data = super().read()
        if data:
            self.frames_read += 1
        return data

    def stderr_text(self) -> str:
        return self.stderr_buffer.get_text() if self.stderr_buffer else ""


def build_ffmpeg_before_options(stream_url: str, headers: dict[str, str] | None = None) -> str:
    """Build safe FFmpeg before_options tailored to direct HTTP vs HLS streams."""
    is_hls = ".m3u8" in stream_url or "hls_playlist" in stream_url
    base = FFMPEG_HLS_BEFORE_OPTIONS if is_hls else FFMPEG_BEFORE_OPTIONS
    parts = [base]
    if headers:
        ua = headers.get("User-Agent") or headers.get("user-agent")
        if ua and "\n" not in ua and "\r" not in ua:
            parts.append(f"-user_agent {shlex.quote(ua)}")
        referer = headers.get("Referer") or headers.get("referer")
        if referer and "\n" not in referer and "\r" not in referer:
            parts.append(f"-referer {shlex.quote(referer)}")
    return " ".join(parts)


class LoopMode(Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"

    @property
    def label_vi(self) -> str:
        return {
            LoopMode.OFF: "Tắt",
            LoopMode.TRACK: "1 bài",
            LoopMode.QUEUE: "Cả hàng đợi",
        }[self]


def resolve_ffmpeg_executable() -> str:
    """Locate a working FFmpeg binary (env var -> PATH -> bundled imageio-ffmpeg)."""
    env_path = os.getenv("FFMPEG_PATH", "").strip()
    if env_path:
        if os.path.isfile(env_path):
            return env_path
        found = shutil.which(env_path)
        if found:
            return found

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and os.path.isfile(bundled):
            return bundled
    except Exception as exc:
        logger.debug("imageio_ffmpeg unavailable: %s", exc)

    raise RuntimeError(
        "Không tìm thấy FFmpeg. Hãy cài `imageio-ffmpeg` trong requirements.txt "
        "hoặc cài FFmpeg vào PATH / đặt biến môi trường FFMPEG_PATH."
    )


def build_now_playing_embed(
    track: Track,
    *,
    loop_mode: LoopMode,
    volume: float,
    queue_length: int,
    volume_updated_by: str | None = None,
) -> discord.Embed:
    """Create a rich Vietnamese Embed displaying the current track and its YouTube link."""
    embed = discord.Embed(
        title="🎵 Đang phát nhạc",
        description=f"**[{track.title}]({track.webpage_url})**",
        color=discord.Color.red(),
    )
    embed.add_field(
        name="🔗 Link YouTube",
        value=track.webpage_url,
        inline=False,
    )
    embed.add_field(
        name="⏱️ Thời lượng",
        value=track.formatted_duration,
        inline=True,
    )
    if track.uploader:
        embed.add_field(name="📺 Kênh", value=track.uploader, inline=True)
    embed.add_field(name="🔁 Lặp lại", value=loop_mode.label_vi, inline=True)
    embed.add_field(name="📜 Hàng đợi", value=f"{queue_length} bài", inline=True)
    if track.requester_name:
        embed.add_field(name="🙋 Yêu cầu bởi", value=track.requester_name, inline=True)
    vol_percent = int(round(max(0.0, min(volume, MAX_VOLUME_PERCENT / 100.0)) * 100))
    embed.add_field(
        name=f"{volume_emoji(volume)} Âm lượng (chung cả phòng)",
        value=f"`{format_volume_bar(volume)}` **{vol_percent}%**",
        inline=False,
    )
    if volume_updated_by:
        embed.set_footer(text=f"🎚️ Âm lượng chung vừa được chỉnh bởi {volume_updated_by}")
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed


class GuildMusicPlayer:
    """Manages queue, voice playback, volume, loop state, and idle timeout for one guild."""

    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        youtube: YouTubeService,
        *,
        ffmpeg_executable: str,
        idle_timeout: int = 180,
    ) -> None:
        self.bot = bot
        self.guild = guild
        self.youtube = youtube
        self.ffmpeg_executable = ffmpeg_executable
        self.idle_timeout = max(30, idle_timeout)

        self.queue: deque[Track] = deque()
        self.current: Track | None = None
        self.loop_mode: LoopMode = LoopMode.OFF
        self.volume: float = DEFAULT_VOLUME_PERCENT / 100.0
        self._volume_before_mute: float = self.volume
        self.volume_updated_by: str | None = None
        self.text_channel_id: int | None = None
        self.now_playing_message: discord.Message | None = None
        self.now_playing_view: PlayerControlView | None = None
        self.last_announce_error: str | None = None

        self._lock = asyncio.Lock()
        self._suppress_after = False
        self._skip_requested = False
        self._idle_task: asyncio.Task[None] | None = None
        self._active_source: TrackedPCMVolumeTransformer | None = None
        self._retried_urls: set[str] = set()

    @property
    def voice_client(self) -> discord.VoiceClient | None:
        vc = self.guild.voice_client
        return vc if isinstance(vc, discord.VoiceClient) else None

    @property
    def is_playing_or_paused(self) -> bool:
        vc = self.voice_client
        return bool(vc and (vc.is_playing() or vc.is_paused()))

    def set_text_channel(self, channel_id: int | None) -> None:
        if channel_id is not None:
            self.text_channel_id = channel_id

    def _get_text_channel(self) -> discord.abc.Messageable | None:
        if self.text_channel_id is None:
            return None
        channel = self.guild.get_channel(self.text_channel_id)
        if channel is None:
            channel = self.guild.get_thread(self.text_channel_id)
        if isinstance(channel, discord.abc.Messageable):
            return channel
        return None

    def _cancel_idle_timer(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    def _start_idle_timer(self) -> None:
        self._cancel_idle_timer()

        async def _disconnect_after_idle() -> None:
            try:
                await asyncio.sleep(self.idle_timeout)
            except asyncio.CancelledError:
                return
            vc = self.voice_client
            if vc and vc.is_connected() and not vc.is_playing() and not vc.is_paused() and not self.queue:
                await self.disconnect(
                    reason=f"👋 Bot tự rời kênh thoại sau {self.idle_timeout} giây không có nhạc phát."
                )

        self._idle_task = asyncio.create_task(_disconnect_after_idle())

    async def enqueue(self, tracks: list[Track], *, text_channel_id: int | None = None) -> None:
        self.set_text_channel(text_channel_id)
        self._cancel_idle_timer()
        should_start = False
        async with self._lock:
            self.queue.extend(tracks)
            if self.current is None and not self.is_playing_or_paused:
                self.last_announce_error = None
                should_start = True
        if should_start:
            await self.play_next()

    def set_volume(self, level_percent: int, *, updated_by: str | None = None) -> float:
        clamped = max(0, min(level_percent, MAX_VOLUME_PERCENT))
        self.volume = clamped / 100.0
        if self.volume > 0:
            self._volume_before_mute = self.volume
        if updated_by is not None:
            self.volume_updated_by = updated_by
        vc = self.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = self.volume
        return self.volume

    def adjust_volume(self, delta_percent: int, *, updated_by: str | None = None) -> float:
        current_percent = int(round(self.volume * 100))
        return self.set_volume(current_percent + delta_percent, updated_by=updated_by)

    def toggle_mute(self, *, updated_by: str | None = None) -> tuple[bool, float]:
        if int(round(self.volume * 100)) > 0:
            self._volume_before_mute = self.volume
            return True, self.set_volume(0, updated_by=updated_by)
        restore_percent = int(round(self._volume_before_mute * 100))
        if restore_percent <= 0:
            restore_percent = DEFAULT_VOLUME_PERCENT
        return False, self.set_volume(restore_percent, updated_by=updated_by)

    def build_current_embed(self) -> discord.Embed | None:
        if self.current is None:
            return None
        return build_now_playing_embed(
            self.current,
            loop_mode=self.loop_mode,
            volume=self.volume,
            queue_length=len(self.queue),
            volume_updated_by=self.volume_updated_by,
        )

    async def set_now_playing_message(
        self,
        message: discord.Message,
        view: PlayerControlView,
    ) -> None:
        old_msg = self.now_playing_message
        old_view = self.now_playing_view
        self.now_playing_message = message
        self.now_playing_view = view
        if old_view is not None and old_view is not view:
            old_view.stop()
        if old_msg is not None and old_msg.id != message.id:
            try:
                await old_msg.edit(view=None)
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                logger.warning(
                    "Could not clear controls on previous Now Playing message %s in guild %s: %s",
                    old_msg.id,
                    self.guild.id,
                    exc,
                )

    async def refresh_now_playing(self) -> None:
        msg = self.now_playing_message
        embed = self.build_current_embed()
        if msg is None or embed is None:
            return
        view = self.now_playing_view
        if view is not None:
            view._sync_labels()
        try:
            if view is not None:
                await msg.edit(embed=embed, view=view)
            else:
                await msg.edit(embed=embed)
        except discord.NotFound:
            pass
        except discord.HTTPException as exc:
            logger.warning(
                "Could not refresh Now Playing message %s in guild %s: %s",
                msg.id,
                self.guild.id,
                exc,
            )

    def set_loop_mode(self, mode: LoopMode) -> LoopMode:
        self.loop_mode = mode
        return self.loop_mode

    def cycle_loop_mode(self) -> LoopMode:
        order = [LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE]
        next_idx = (order.index(self.loop_mode) + 1) % len(order)
        self.loop_mode = order[next_idx]
        return self.loop_mode

    def skip(self) -> Track | None:
        vc = self.voice_client
        if not vc or not (vc.is_playing() or vc.is_paused()):
            return None
        skipped = self.current
        self._skip_requested = True
        vc.stop()
        return skipped

    async def stop(self, *, clear_queue: bool = True) -> None:
        self._cancel_idle_timer()
        async with self._lock:
            if clear_queue:
                self.queue.clear()
            self.current = None
            vc = self.voice_client
            if vc and (vc.is_playing() or vc.is_paused()):
                self._suppress_after = True
                vc.stop()
        await self._clear_now_playing_controls()
        if self.voice_client and self.voice_client.is_connected():
            self._start_idle_timer()

    async def disconnect(self, *, reason: str | None = None) -> None:
        self._cancel_idle_timer()
        async with self._lock:
            self.queue.clear()
            self.current = None
            vc = self.voice_client
            if vc:
                if vc.is_playing() or vc.is_paused():
                    self._suppress_after = True
                    vc.stop()
                if vc.is_connected():
                    await vc.disconnect(force=False)
        await self._clear_now_playing_controls()
        if reason:
            channel = self._get_text_channel()
            if channel is not None:
                try:
                    await channel.send(reason)
                except discord.HTTPException as exc:
                    logger.warning(
                        "Could not send disconnect message in guild %s (channel %s): %s",
                        self.guild.id,
                        self.text_channel_id,
                        exc,
                    )

    async def _clear_now_playing_controls(self) -> None:
        msg = self.now_playing_message
        view = self.now_playing_view
        self.now_playing_message = None
        self.now_playing_view = None
        if view is not None:
            view.stop()
        if msg is not None:
            try:
                await msg.edit(view=None)
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                logger.warning(
                    "Could not clear Now Playing controls on message %s in guild %s: %s",
                    msg.id,
                    self.guild.id,
                    exc,
                )

    def _after_playback(self, error: Exception | None) -> None:
        source = self._active_source
        frames = source.frames_read if source else -1
        elapsed = (time.monotonic() - source.started_at) if source else 0.0
        stderr_out = source.stderr_text() if source else ""
        if error:
            logger.error(
                "Playback error in guild %s (frames=%s, elapsed=%.2fs): %s | stderr=%s",
                self.guild.id,
                frames,
                elapsed,
                error,
                stderr_out or "<empty>",
            )
        elif frames == 0 and not self._suppress_after and not self._skip_requested:
            logger.warning(
                "Track ended with 0 PCM frames in guild %s (elapsed=%.2fs) | stderr=%s",
                self.guild.id,
                elapsed,
                stderr_out or "<empty>",
            )
        else:
            logger.info(
                "Track finished in guild %s (frames=%s, elapsed=%.1fs)",
                self.guild.id,
                frames,
                elapsed,
            )
        asyncio.run_coroutine_threadsafe(
            self._on_track_finished(error, frames=frames, stderr_out=stderr_out),
            self.bot.loop,
        )

    async def _on_track_finished(
        self,
        error: Exception | None,
        *,
        frames: int = -1,
        stderr_out: str = "",
    ) -> None:
        self._active_source = None
        if self._suppress_after:
            self._suppress_after = False
            return

        skip_requested = self._skip_requested
        self._skip_requested = False

        finished = self.current
        if finished is not None:
            # Retry once with a freshly extracted stream if FFmpeg exited with 0 audio frames.
            if (
                not skip_requested
                and (error is not None or frames == 0)
                and finished.webpage_url not in self._retried_urls
            ):
                self._retried_urls.add(finished.webpage_url)
                finished.stream_url = None
                self.queue.appendleft(finished)
                self.current = None
                logger.info(
                    "Retrying track %r with freshly extracted stream URL...",
                    finished.title,
                )
                await self.play_next()
                return

            self._retried_urls.discard(finished.webpage_url)
            # Force fresh stream extraction if this track plays again later.
            finished.stream_url = None
            if not skip_requested and self.loop_mode == LoopMode.TRACK:
                self.queue.appendleft(finished)
            elif self.loop_mode == LoopMode.QUEUE:
                self.queue.append(finished)

        self.current = None
        if error or (frames == 0 and not skip_requested):
            channel = self._get_text_channel()
            if channel is not None:
                detail = f"\n`{stderr_out[:250]}`" if stderr_out else ""
                try:
                    await channel.send(
                        f"⚠️ Không phát được âm thanh cho bài trước đó (FFmpeg dừng sớm).{detail}"
                    )
                except discord.HTTPException as exc:
                    logger.warning(
                        "Could not send playback error notice in guild %s (channel %s): %s",
                        self.guild.id,
                        self.text_channel_id,
                        exc,
                    )

        await self.play_next()

    async def play_next(self) -> None:
        async with self._lock:
            vc = self.voice_client
            if vc is None or not vc.is_connected():
                logger.warning(
                    "Skipping play_next in guild %s: voice client is not connected (queued=%d)",
                    self.guild.id,
                    len(self.queue),
                )
                self.current = None
                return

            if vc.is_playing() or vc.is_paused():
                return

            while self.queue:
                next_track = self.queue.popleft()
                try:
                    stream_url, headers = await self.youtube.get_stream_info(next_track)
                except YouTubeError as exc:
                    logger.warning("Failed to resolve stream for %s: %s", next_track.webpage_url, exc)
                    channel = self._get_text_channel()
                    if channel is not None:
                        try:
                            await channel.send(
                                f"⚠️ Không thể phát **{next_track.title}** ({next_track.webpage_url}): {exc}"
                            )
                        except discord.HTTPException as send_exc:
                            logger.warning(
                                "Could not send stream error notice in guild %s (channel %s): %s",
                                self.guild.id,
                                self.text_channel_id,
                                send_exc,
                            )
                    continue

                # Re-check connection after async yt-dlp call.
                vc = self.voice_client
                if vc is None or not vc.is_connected():
                    logger.warning(
                        "Aborting playback in guild %s for %r: voice client disconnected during stream lookup",
                        self.guild.id,
                        next_track.title,
                    )
                    self.current = None
                    return

                # Ensure Opus library is loaded before starting playback.
                if not discord.opus.is_loaded():
                    try:
                        discord.opus._load_default()
                    except Exception as exc:
                        logger.warning("Could not pre-load default Opus library: %s", exc)

                try:
                    stderr_buf = _StderrRingBuffer()
                    before_opts = build_ffmpeg_before_options(stream_url, headers)
                    raw_source = discord.FFmpegPCMAudio(
                        stream_url,
                        executable=self.ffmpeg_executable,
                        stderr=stderr_buf,
                        before_options=before_opts,
                        options=FFMPEG_OPTIONS,
                    )
                    audio_source = TrackedPCMVolumeTransformer(
                        raw_source,
                        volume=self.volume,
                        stderr_buffer=stderr_buf,
                    )
                    self.current = next_track
                    self._active_source = audio_source
                    self._cancel_idle_timer()
                    logger.info(
                        "Starting playback in guild %s: %s (%s)",
                        self.guild.id,
                        next_track.title,
                        next_track.webpage_url,
                    )
                    vc.play(audio_source, after=self._after_playback)
                except Exception as exc:
                    logger.exception("Failed starting FFmpeg playback for %s", next_track.title)
                    self.current = None
                    self._active_source = None
                    channel = self._get_text_channel()
                    if channel is not None:
                        try:
                            await channel.send(
                                f"⚠️ Lỗi trình phát FFmpeg khi phát **{next_track.title}**: `{exc}`"
                            )
                        except discord.HTTPException as send_exc:
                            logger.warning(
                                "Could not send FFmpeg error notice in guild %s (channel %s): %s",
                                self.guild.id,
                                self.text_channel_id,
                                send_exc,
                            )
                    continue

                await self._announce_now_playing(next_track)
                return

            # Queue exhausted.
            self.current = None
            await self._clear_now_playing_controls()
            self._start_idle_timer()

    async def _announce_now_playing(self, track: Track) -> None:
        await self._clear_now_playing_controls()
        self.last_announce_error = None
        channel = self._get_text_channel()
        if channel is None:
            self.last_announce_error = "Không tìm thấy kênh văn bản để gửi bảng điều khiển."
            logger.warning(
                "Could not announce Now Playing in guild %s: text channel %s not found",
                self.guild.id,
                self.text_channel_id,
            )
            return
        embed = build_now_playing_embed(
            track,
            loop_mode=self.loop_mode,
            volume=self.volume,
            queue_length=len(self.queue),
            volume_updated_by=self.volume_updated_by,
        )
        view = PlayerControlView(self)
        try:
            self.now_playing_message = await channel.send(embed=embed, view=view)
            self.now_playing_view = view
        except discord.Forbidden as exc:
            view.stop()
            self.last_announce_error = (
                "Bot thiếu quyền gửi embed/nút trong kênh này "
                "(cần `View Channel`, `Send Messages`, `Embed Links`, `Read Message History`)."
            )
            logger.warning(
                "Missing permissions sending Now Playing message in guild %s (channel %s): %s",
                self.guild.id,
                self.text_channel_id,
                exc,
            )
        except discord.HTTPException as exc:
            view.stop()
            self.last_announce_error = f"Không gửi được bảng điều khiển: {exc}"
            logger.warning(
                "Could not send Now Playing message in guild %s (channel %s): %s",
                self.guild.id,
                self.text_channel_id,
                exc,
            )
