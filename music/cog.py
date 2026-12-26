from __future__ import annotations

import asyncio
import logging
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from .player import GuildMusicPlayer, LoopMode, resolve_ffmpeg_executable
from .views import PlayerControlView, SearchSelectView, format_volume_bar, volume_emoji
from .youtube import Track, YouTubeError, YouTubeService

logger = logging.getLogger(__name__)


class MusicCog(commands.Cog, name="Music"):
    """Commands for searching YouTube links and playing audio in Discord voice channels."""

    def __init__(
        self,
        bot: commands.Bot,
        *,
        youtube: YouTubeService,
        ffmpeg_executable: str | None = None,
        idle_timeout: int = 180,
    ) -> None:
        self.bot = bot
        self.youtube = youtube
        self.ffmpeg_executable = ffmpeg_executable or resolve_ffmpeg_executable()
        self.idle_timeout = idle_timeout
        self.players: dict[int, GuildMusicPlayer] = {}

    def get_player(self, guild: discord.Guild) -> GuildMusicPlayer:
        player = self.players.get(guild.id)
        if player is None:
            player = GuildMusicPlayer(
                self.bot,
                guild,
                self.youtube,
                ffmpeg_executable=self.ffmpeg_executable,
                idle_timeout=self.idle_timeout,
            )
            self.players[guild.id] = player
        return player

    async def _ensure_voice_connection(
        self,
        *,
        guild: discord.Guild,
        member: discord.Member,
    ) -> tuple[discord.VoiceClient | None, str | None]:
        if member.voice is None or member.voice.channel is None:
            return None, "❌ Bạn cần vào một kênh thoại (Voice Channel) trước khi phát nhạc."

        target_channel = member.voice.channel
        perms = target_channel.permissions_for(guild.me)
        if not perms.connect:
            return None, f"❌ Bot không có quyền **Connect** vào kênh thoại **{target_channel.name}**."
        if not perms.speak:
            return None, f"❌ Bot không có quyền **Speak (Nói)** trong kênh thoại **{target_channel.name}**."

        vc = guild.voice_client
        if isinstance(vc, discord.VoiceClient) and vc.is_connected():
            if vc.channel != target_channel:
                # Move if nobody else is listening or bot is idle; otherwise warn.
                human_listeners = [m for m in vc.channel.members if not m.bot]
                if not human_listeners or (not vc.is_playing() and not vc.is_paused()):
                    await vc.move_to(target_channel)
                else:
                    return (
                        None,
                        f"❌ Bot đang phát nhạc ở kênh **{vc.channel.name}**. "
                        "Hãy vào kênh đó hoặc chờ phát xong.",
                    )
            return vc, None

        try:
            vc = await target_channel.connect(self_deaf=True)
            if isinstance(target_channel, discord.StageChannel):
                try:
                    await guild.me.edit(suppress=False)
                except discord.HTTPException:
                    pass
            return vc, None
        except discord.ClientException as exc:
            return None, f"❌ Không thể kết nối kênh thoại: {exc}"
        except discord.Forbidden:
            return None, "❌ Bot không có quyền kết nối hoặc nói trong kênh thoại này."

    def _check_same_voice(self, ctx: commands.Context) -> str | None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return "❌ Lệnh này chỉ dùng được trong server."
        vc = ctx.guild.voice_client
        if not isinstance(vc, discord.VoiceClient) or not vc.is_connected():
            return "❌ Bot hiện chưa vào kênh thoại nào."
        if not ctx.author.voice or ctx.author.voice.channel != vc.channel:
            return f"❌ Bạn cần ở cùng kênh thoại **{vc.channel.name}** với bot."
        return None

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.guild is None:
            return
        player = self.players.get(member.guild.id)
        if player is None:
            return

        # If the bot itself was disconnected manually, clean up state.
        if self.bot.user and member.id == self.bot.user.id and after.channel is None:
            await player.stop(clear_queue=True)
            return

        vc = player.voice_client
        if vc and vc.is_connected() and vc.channel is not None:
            human_members = [m for m in vc.channel.members if not m.bot]
            if not human_members:
                await player.disconnect(
                    reason="👋 Kênh thoại không còn ai, bot đã tự rời phòng và xóa hàng đợi."
                )

    @commands.hybrid_command(
        name="play",
        aliases=["p", "phat"],
        description="Tìm theo từ khóa và phát bài trên cùng trên YouTube, hoặc phát từ link/playlist.",
    )
    @app_commands.describe(query="Từ khóa tên bài hát (tự phát kết quả đầu tiên) hoặc link YouTube")
    async def play(self, ctx: commands.Context, *, query: str) -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("❌ Lệnh này chỉ hoạt động trong server.")
            return

        await ctx.defer()

        # Run voice connection and YouTube lookup concurrently to minimize latency.
        voice_task = asyncio.create_task(
            self._ensure_voice_connection(guild=ctx.guild, member=ctx.author)
        )
        resolve_task = asyncio.create_task(
            self.youtube.resolve_query(
                query,
                requester_id=ctx.author.id,
                requester_name=ctx.author.display_name,
            )
        )

        vc, error = await voice_task
        if error or vc is None:
            resolve_task.cancel()
            await ctx.send(error or "❌ Không thể vào kênh thoại.")
            return

        try:
            tracks = await resolve_task
        except YouTubeError as exc:
            await ctx.send(f"❌ {exc}")
            return

        player = self.get_player(ctx.guild)
        was_active = player.current is not None or player.is_playing_or_paused

        if len(tracks) == 1:
            track = tracks[0]
            if was_active:
                await player.enqueue(tracks, text_channel_id=ctx.channel.id)
                await player.refresh_now_playing()
                embed = discord.Embed(
                    title="➕ Đã thêm vào hàng đợi",
                    description=f"**[{track.title}]({track.webpage_url})**",
                    color=discord.Color.green(),
                )
                embed.add_field(name="🔗 Link YouTube", value=track.webpage_url, inline=False)
                embed.add_field(name="⏱️ Thời lượng", value=track.formatted_duration, inline=True)
                embed.add_field(name="📍 Vị trí", value=f"#{len(player.queue)}", inline=True)
                if track.thumbnail:
                    embed.set_thumbnail(url=track.thumbnail)
                await ctx.send(embed=embed)
            else:
                # Acknowledge immediately (~0.5s) while stream extraction & playback start right away.
                await ctx.send(
                    f"🔎 Tìm thấy: **[{track.title}]({track.webpage_url})**\n🔗 {track.webpage_url}"
                )
                await player.enqueue(tracks, text_channel_id=ctx.channel.id)
                if player.last_announce_error:
                    await ctx.send(f"⚠️ {player.last_announce_error}", ephemeral=True)
        else:
            await player.enqueue(tracks, text_channel_id=ctx.channel.id)
            if was_active:
                await player.refresh_now_playing()
            first = tracks[0]
            embed = discord.Embed(
                title="📑 Đã thêm Playlist vào hàng đợi",
                description=(
                    f"Đã thêm **{len(tracks)} bài hát** từ YouTube.\n"
                    f"Bài đầu tiên: **[{first.title}]({first.webpage_url})**"
                ),
                color=discord.Color.blurple(),
            )
            if first.thumbnail:
                embed.set_thumbnail(url=first.thumbnail)
            await ctx.send(embed=embed)
            if not was_active and player.last_announce_error:
                await ctx.send(f"⚠️ {player.last_announce_error}", ephemeral=True)

    @commands.hybrid_command(
        name="search",
        aliases=["s", "find", "tim"],
        description="Tìm kiếm 5 kết quả kèm link trên YouTube và chọn bài để phát.",
    )
    @app_commands.describe(query="Từ khóa bài hát cần tìm trên YouTube")
    async def search(self, ctx: commands.Context, *, query: str) -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("❌ Lệnh này chỉ hoạt động trong server.")
            return

        await ctx.defer()

        try:
            tracks = await self.youtube.search(
                query,
                limit=5,
                requester_id=ctx.author.id,
                requester_name=ctx.author.display_name,
            )
        except YouTubeError as exc:
            await ctx.send(f"❌ {exc}")
            return

        lines: list[str] = []
        for idx, track in enumerate(tracks, start=1):
            uploader = f" • {track.uploader}" if track.uploader else ""
            lines.append(
                f"**{idx}. [{track.title}]({track.webpage_url})** (`{track.formatted_duration}`{uploader})\n"
                f"🔗 {track.webpage_url}"
            )

        embed = discord.Embed(
            title=f"🔎 Kết quả tìm kiếm YouTube: {query}",
            description="\n\n".join(lines),
            color=discord.Color.red(),
        )
        embed.set_footer(text="Chọn bài hát ở menu bên dưới để phát (hết hạn sau 60 giây).")

        async def _on_track_selected(interaction: discord.Interaction, selected: Track) -> None:
            await interaction.response.defer()
            assert ctx.guild is not None
            member = interaction.user
            if not isinstance(member, discord.Member):
                await interaction.followup.send("❌ Không xác định được thành viên.")
                return

            if interaction.message is not None:
                try:
                    await interaction.message.edit(view=view)
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    logger.warning(
                        "Could not disable search view on message %s in guild %s: %s",
                        interaction.message.id,
                        ctx.guild.id,
                        exc,
                    )

            player = self.get_player(ctx.guild)
            was_active = player.current is not None or player.is_playing_or_paused

            # Join voice and pre-resolve audio stream concurrently when starting fresh.
            voice_task = asyncio.create_task(
                self._ensure_voice_connection(guild=ctx.guild, member=member)
            )
            stream_task = (
                None
                if was_active
                else asyncio.create_task(self.youtube.get_stream_info(selected))
            )

            vc, err = await voice_task
            if err or vc is None:
                if stream_task is not None:
                    stream_task.cancel()
                await interaction.followup.send(err or "❌ Không thể vào kênh thoại.", ephemeral=True)
                return

            if was_active:
                await player.enqueue([selected], text_channel_id=ctx.channel.id)
                await player.refresh_now_playing()
                await interaction.followup.send(
                    f"➕ Đã thêm **[{selected.title}]({selected.webpage_url})** vào hàng đợi (#{len(player.queue)})."
                )
            else:
                await interaction.followup.send(
                    f"▶️ Đang chuẩn bị phát: **[{selected.title}]({selected.webpage_url})**"
                )
                if stream_task is not None:
                    try:
                        await stream_task
                    except YouTubeError as exc:
                        logger.debug(
                            "Pre-resolve stream failed for %s; play_next will retry: %s",
                            selected.webpage_url,
                            exc,
                        )
                await player.enqueue([selected], text_channel_id=ctx.channel.id)
                if player.last_announce_error:
                    await interaction.followup.send(
                        f"⚠️ {player.last_announce_error}",
                        ephemeral=True,
                    )

        view = SearchSelectView(
            author_id=ctx.author.id,
            tracks=tracks,
            on_select=_on_track_selected,
        )
        sent = await ctx.send(embed=embed, view=view)
        view.message = sent

    @commands.hybrid_command(name="pause", description="Tạm dừng bài hát đang phát.")
    async def pause(self, ctx: commands.Context) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        assert isinstance(vc, discord.VoiceClient)
        if vc.is_playing():
            vc.pause()
            await self.get_player(ctx.guild).refresh_now_playing()
            await ctx.send("⏸️ Đã tạm dừng nhạc.")
        elif vc.is_paused():
            await ctx.send("ℹ️ Nhạc đang tạm dừng rồi. Dùng `/resume` để phát tiếp.")
        else:
            await ctx.send("ℹ️ Hiện không có bài hát nào đang phát.")

    @commands.hybrid_command(name="resume", description="Tiếp tục phát bài hát đang tạm dừng.")
    async def resume(self, ctx: commands.Context) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        assert isinstance(vc, discord.VoiceClient)
        if vc.is_paused():
            vc.resume()
            await self.get_player(ctx.guild).refresh_now_playing()
            await ctx.send("▶️ Đã tiếp tục phát nhạc.")
        elif vc.is_playing():
            await ctx.send("ℹ️ Nhạc vẫn đang phát.")
        else:
            await ctx.send("ℹ️ Hiện không có bài hát nào đang tạm dừng.")

    @commands.hybrid_command(
        name="skip",
        aliases=["sk", "next"],
        description="Bỏ qua bài hát đang phát hiện tại.",
    )
    async def skip(self, ctx: commands.Context) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        skipped = player.skip()
        if skipped:
            await ctx.send(f"⏭️ Đã bỏ qua bài **{skipped.title}**.")
        else:
            await ctx.send("ℹ️ Hiện không có bài hát nào đang phát để bỏ qua.")

    @commands.hybrid_command(
        name="stop",
        description="Dừng phát nhạc và xóa toàn bộ hàng đợi.",
    )
    async def stop(self, ctx: commands.Context) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        await player.stop(clear_queue=True)
        await ctx.send("⏹️ Đã dừng nhạc và xóa toàn bộ hàng đợi.")

    @commands.hybrid_command(
        name="queue",
        aliases=["q"],
        description="Xem danh sách các bài hát đang chờ phát.",
    )
    async def queue(self, ctx: commands.Context) -> None:
        if ctx.guild is None:
            await ctx.send("❌ Lệnh này chỉ hoạt động trong server.")
            return

        player = self.get_player(ctx.guild)
        if player.current is None and not player.queue:
            await ctx.send("📭 Hàng đợi hiện đang trống. Dùng `/play` hoặc `/search` để thêm nhạc!")
            return

        embed = discord.Embed(
            title="📜 Hàng đợi phát nhạc",
            color=discord.Color.blurple(),
        )
        if player.current:
            embed.add_field(
                name="🎵 Đang phát",
                value=(
                    f"**[{player.current.title}]({player.current.webpage_url})** "
                    f"(`{player.current.formatted_duration}`)"
                ),
                inline=False,
            )

        if player.queue:
            upcoming_lines: list[str] = []
            max_show = 10
            for idx, track in enumerate(list(player.queue)[:max_show], start=1):
                upcoming_lines.append(
                    f"`{idx}.` **[{track.title}]({track.webpage_url})** (`{track.formatted_duration}`)"
                )
            if len(player.queue) > max_show:
                upcoming_lines.append(f"... và còn **{len(player.queue) - max_show}** bài nữa.")
            embed.add_field(
                name=f"⏭️ Tiếp theo ({len(player.queue)} bài)",
                value="\n".join(upcoming_lines),
                inline=False,
            )
        else:
            embed.add_field(name="⏭️ Tiếp theo", value="Không còn bài nào trong hàng đợi.", inline=False)

        embed.set_footer(
            text=f"Lặp lại: {player.loop_mode.label_vi} • Âm lượng: {int(round(player.volume * 100))}%"
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="nowplaying",
        aliases=["np"],
        description="Hiển thị bài hát đang phát cùng link YouTube.",
    )
    async def nowplaying(self, ctx: commands.Context) -> None:
        if ctx.guild is None:
            await ctx.send("❌ Lệnh này chỉ hoạt động trong server.")
            return
        player = self.get_player(ctx.guild)
        embed = player.build_current_embed()
        if embed is None:
            await ctx.send("ℹ️ Hiện không có bài hát nào đang phát.")
            return
        view = PlayerControlView(player)
        sent = await ctx.send(embed=embed, view=view)
        await player.set_now_playing_message(sent, view)

    @commands.hybrid_command(
        name="loop",
        description="Bật/tắt chế độ lặp lại (off, track, queue).",
    )
    @app_commands.describe(mode="Chọn chế độ lặp: off (tắt), track (1 bài), queue (cả hàng đợi)")
    async def loop(
        self,
        ctx: commands.Context,
        mode: Literal["off", "track", "queue"] | None = None,
    ) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        if mode is None:
            new_mode = player.cycle_loop_mode()
        else:
            new_mode = player.set_loop_mode(LoopMode(mode))
        await player.refresh_now_playing()
        await ctx.send(f"🔁 Chế độ lặp hiện tại: **{new_mode.label_vi}**")

    @commands.hybrid_command(
        name="volume",
        aliases=["vol"],
        description="Chỉnh âm lượng phát nhạc (0 - 200%).",
    )
    @app_commands.describe(level="Mức âm lượng từ 0 đến 200 (%)")
    async def volume(self, ctx: commands.Context, level: int) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        if level < 0 or level > 200:
            await ctx.send("❌ Âm lượng phải nằm trong khoảng `0` đến `200` (%).")
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        new_vol = player.set_volume(level, updated_by=ctx.author.display_name)
        await player.refresh_now_playing()
        await ctx.send(
            f"{volume_emoji(new_vol)} Đã chỉnh âm lượng chung thành "
            f"**{int(round(new_vol * 100))}%** (`{format_volume_bar(new_vol)}`)."
        )

    @commands.hybrid_command(
        name="remove",
        aliases=["rm"],
        description="Xóa một bài hát khỏi hàng đợi theo số thứ tự.",
    )
    @app_commands.describe(index="Số thứ tự bài hát trong lệnh /queue (bắt đầu từ 1)")
    async def remove(self, ctx: commands.Context, index: int) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        if index < 1 or index > len(player.queue):
            await ctx.send(
                f"❌ Số thứ tự không hợp lệ. Hàng đợi hiện có `{len(player.queue)}` bài."
            )
            return
        queue_list = list(player.queue)
        removed = queue_list.pop(index - 1)
        player.queue.clear()
        player.queue.extend(queue_list)
        await player.refresh_now_playing()
        await ctx.send(f"🗑️ Đã xóa bài **{removed.title}** khỏi hàng đợi.")

    @commands.hybrid_command(
        name="clear",
        description="Xóa toàn bộ bài chờ trong hàng đợi (giữ nguyên bài đang phát).",
    )
    async def clear(self, ctx: commands.Context) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        count = len(player.queue)
        player.queue.clear()
        await player.refresh_now_playing()
        await ctx.send(f"🧹 Đã xóa **{count}** bài hát khỏi hàng đợi.")

    @commands.hybrid_command(
        name="leave",
        aliases=["dc", "disconnect"],
        description="Cho bot rời khỏi kênh thoại.",
    )
    async def leave(self, ctx: commands.Context) -> None:
        err = self._check_same_voice(ctx)
        if err:
            await ctx.send(err)
            return
        assert ctx.guild is not None
        player = self.get_player(ctx.guild)
        await player.disconnect()
        await ctx.send("👋 Bot đã rời khỏi kênh thoại.")
