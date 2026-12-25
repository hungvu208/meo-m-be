from __future__ import annotations

import logging
import os
import sys

import discord
from discord.ext import commands
from dotenv import load_dotenv

from music import MusicCog, YouTubeService, apply_dave_patch, resolve_ffmpeg_executable


def configure_logging() -> None:
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


class YouTubeMusicBot(commands.Bot):
    """Discord bot supporting YouTube link search and voice playback."""

    def __init__(
        self,
        *,
        command_prefix: str,
        sync_guild_id: int | None = None,
        cookies_file: str | None = None,
        cookies_from_browser: str | None = None,
        max_playlist_items: int = 50,
        idle_timeout: int = 180,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.voice_states = True

        super().__init__(
            command_prefix=command_prefix,
            intents=intents,
            help_command=commands.DefaultHelpCommand(no_category="Khác"),
        )
        self.sync_guild_id = sync_guild_id
        self.youtube = YouTubeService(
            cookies_file=cookies_file,
            cookies_from_browser=cookies_from_browser,
            max_playlist_items=max_playlist_items,
        )
        self.idle_timeout = idle_timeout
        self.ffmpeg_executable = resolve_ffmpeg_executable()

    async def setup_hook(self) -> None:
        await self.add_cog(
            MusicCog(
                self,
                youtube=self.youtube,
                ffmpeg_executable=self.ffmpeg_executable,
                idle_timeout=self.idle_timeout,
            )
        )

        if self.sync_guild_id:
            guild_obj = discord.Object(id=self.sync_guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            synced = await self.tree.sync(guild=guild_obj)
            logging.info(
                "Synced %d slash commands to test guild %s.",
                len(synced),
                self.sync_guild_id,
            )
        else:
            synced = await self.tree.sync()
            logging.info("Synced %d global slash commands.", len(synced))

    async def on_ready(self) -> None:
        assert self.user is not None
        logging.info("Bot logged in as %s (ID: %s)", self.user, self.user.id)
        logging.info("Using FFmpeg executable: %s", self.ffmpeg_executable)
        if self.youtube.deno_executable:
            logging.info("Using Deno JS runtime: %s", self.youtube.deno_executable)
        if self.youtube.cookies_file:
            logging.info("Using YouTube cookies file: %s", self.youtube.cookies_file)
        elif self.youtube.cookies_from_browser:
            logging.info(
                "Using YouTube cookies from browser: %s",
                self.youtube.cookies_from_browser,
            )
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.listening,
                name="/play hoặc /search",
            )
        )

    async def close(self) -> None:
        await self.youtube.close()
        await super().close()

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(
                f"❌ Thiếu tham số `{error.param.name}`. Ví dụ: `/play Sơn Tùng` hoặc `/search Lạc Trôi`."
            )
            return
        if isinstance(error, commands.BadArgument):
            await ctx.send(f"❌ Tham số không hợp lệ: {error}")
            return
        logging.exception("Command error in %s", ctx.command, exc_info=error)
        await ctx.send(f"❌ Đã xảy ra lỗi khi thực thi lệnh: `{error}`")


def _parse_int_env(name: str, default: int | None = None) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logging.warning("Invalid integer for %s=%r; using default %r", name, raw, default)
        return default


def main() -> None:
    load_dotenv()
    configure_logging()
    apply_dave_patch()

    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        logging.error(
            "Thiếu biến môi trường DISCORD_TOKEN! "
            "Hãy copy .env.example thành .env và điền token của bot vào."
        )
        sys.exit(1)

    prefix = os.getenv("COMMAND_PREFIX", "!").strip() or "!"
    sync_guild_id = _parse_int_env("GUILD_ID", None)
    max_playlist_items = _parse_int_env("MAX_PLAYLIST_ITEMS", 50) or 50
    idle_timeout = _parse_int_env("IDLE_TIMEOUT_SECONDS", 180) or 180
    cookies_file = os.getenv("YTDLP_COOKIES_FILE", "").strip() or None
    cookies_from_browser = os.getenv("YTDLP_COOKIES_FROM_BROWSER", "").strip() or None

    bot = YouTubeMusicBot(
        command_prefix=prefix,
        sync_guild_id=sync_guild_id,
        cookies_file=cookies_file,
        cookies_from_browser=cookies_from_browser,
        max_playlist_items=max_playlist_items,
        idle_timeout=idle_timeout,
    )
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
