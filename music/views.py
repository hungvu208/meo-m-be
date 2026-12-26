from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Awaitable, Callable

import discord

from .youtube import Track

if TYPE_CHECKING:
    from .player import GuildMusicPlayer

logger = logging.getLogger(__name__)

MAX_VOLUME_PERCENT = 200
DEFAULT_VOLUME_PERCENT = 50
VOLUME_STEP_PERCENT = 10


def volume_emoji(volume: float) -> str:
    """Return a speaker emoji matching the current volume ratio (0.0 - 2.0)."""
    percent = int(round(max(0.0, volume) * 100))
    if percent <= 0:
        return "🔇"
    if percent <= 35:
        return "🔈"
    if percent <= 75:
        return "🔉"
    return "🔊"


def format_volume_bar(
    volume: float,
    *,
    segments: int = 10,
    max_percent: int = MAX_VOLUME_PERCENT,
) -> str:
    """Render a visual slider bar representing the shared bot volume."""
    percent = max(0, min(int(round(volume * 100)), max_percent))
    pos = int((percent / max_percent) * segments + 0.5) if max_percent > 0 else 0
    pos = max(0, min(pos, segments))
    return f"{'▬' * pos}🔘{'▬' * (segments - pos)}"


class SearchSelect(discord.ui.Select):
    """Dropdown allowing the user to pick one YouTube search result to play."""

    def __init__(
        self,
        tracks: list[Track],
        on_select: Callable[[discord.Interaction, Track], Awaitable[None]],
    ) -> None:
        self.tracks = tracks
        self._on_select = on_select

        options: list[discord.SelectOption] = []
        for idx, track in enumerate(tracks[:10]):
            label = f"{idx + 1}. {track.title}"
            if len(label) > 100:
                label = label[:97] + "..."
            uploader = track.uploader or "YouTube"
            desc = f"{uploader} • {track.formatted_duration}"
            if len(desc) > 100:
                desc = desc[:97] + "..."
            options.append(
                discord.SelectOption(
                    label=label,
                    description=desc,
                    value=str(idx),
                )
            )

        super().__init__(
            placeholder="Chọn một bài hát để phát ngay...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected_index = int(self.values[0])
        track = self.tracks[selected_index]
        await self._on_select(interaction, track)


class SearchSelectView(discord.ui.View):
    """Interactive view attached to /search results."""

    def __init__(
        self,
        *,
        author_id: int,
        tracks: list[Track],
        on_select: Callable[[discord.Interaction, Track], Awaitable[None]],
        timeout: float = 60.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self._select_callback = on_select
        self.message: discord.Message | None = None
        self.add_item(SearchSelect(tracks, self._handle_select))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Chỉ người gọi lệnh tìm kiếm mới có thể chọn bài trong danh sách này.",
                ephemeral=True,
            )
            return False
        return True

    async def _handle_select(self, interaction: discord.Interaction, track: Track) -> None:
        self._disable_all()
        self.stop()
        await self._select_callback(interaction, track)

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, (discord.ui.Button, discord.ui.Select)):
                child.disabled = True

    @discord.ui.button(label="Huỷ", style=discord.ButtonStyle.secondary)
    async def cancel_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self._disable_all()
        self.stop()
        await interaction.response.edit_message(view=self)

    async def on_timeout(self) -> None:
        self._disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                logger.warning(
                    "Could not disable timed-out search view on message %s: %s",
                    self.message.id,
                    exc,
                )


class VolumeModal(discord.ui.Modal, title="🎚️ Chỉnh âm lượng bot"):
    """Modal letting any listener enter an exact shared volume (0 - 200%)."""

    volume_input: discord.ui.TextInput[VolumeModal] = discord.ui.TextInput(
        label="Âm lượng chung cho cả phòng (0 - 200%)",
        placeholder="Nhập số từ 0 đến 200 (ví dụ: 50, 80, 100)",
        required=True,
        min_length=1,
        max_length=4,
    )

    def __init__(self, control_view: PlayerControlView) -> None:
        super().__init__()
        self.control_view = control_view
        current_percent = int(round(control_view.player.volume * 100))
        self.volume_input.default = str(current_percent)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.control_view._ensure_same_voice(interaction):
            return
        raw = self.volume_input.value.strip().rstrip("%").strip()
        try:
            level = int(raw)
        except ValueError:
            await interaction.response.send_message(
                "❌ Vui lòng nhập một số nguyên hợp lệ từ `0` đến `200` (%).",
                ephemeral=True,
            )
            return

        if level < 0 or level > MAX_VOLUME_PERCENT:
            await interaction.response.send_message(
                f"❌ Âm lượng phải nằm trong khoảng `0` đến `{MAX_VOLUME_PERCENT}` (%).",
                ephemeral=True,
            )
            return

        self.control_view.player.set_volume(
            level,
            updated_by=interaction.user.display_name,
        )
        await self.control_view._apply_update(interaction)


class PlayerControlView(discord.ui.View):
    """Interactive playback controls and shared volume bar attached to the Now Playing embed."""

    def __init__(self, player: GuildMusicPlayer, *, timeout: float = 3600.0) -> None:
        super().__init__(timeout=timeout)
        self.player = player
        self._sync_labels()

    def _sync_labels(self) -> None:
        vc = self.player.voice_client
        is_paused = bool(vc and vc.is_paused())
        self.pause_resume_button.label = "Tiếp tục" if is_paused else "Tạm dừng"
        self.loop_button.label = f"Lặp: {self.player.loop_mode.label_vi}"

        vol_percent = int(round(max(0.0, min(self.player.volume, MAX_VOLUME_PERCENT / 100.0)) * 100))
        is_muted = vol_percent <= 0
        self.mute_button.emoji = "🔊" if is_muted else "🔇"
        self.mute_button.style = (
            discord.ButtonStyle.danger if is_muted else discord.ButtonStyle.secondary
        )
        self.vol_level_button.emoji = volume_emoji(self.player.volume)
        self.vol_level_button.label = f"{vol_percent}%"
        self.vol_down_button.disabled = vol_percent <= 0
        self.vol_up_button.disabled = vol_percent >= MAX_VOLUME_PERCENT

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, (discord.ui.Button, discord.ui.Select)):
                child.disabled = True

    async def _apply_update(self, interaction: discord.Interaction) -> None:
        self._sync_labels()
        embed = self.player.build_current_embed()
        if interaction.message is not None:
            if embed is not None:
                await interaction.response.edit_message(embed=embed, view=self)
            else:
                await interaction.response.edit_message(view=self)
        else:
            await self.player.refresh_now_playing()
            vol_percent = int(round(self.player.volume * 100))
            await interaction.response.send_message(
                f"{volume_emoji(self.player.volume)} Đã chỉnh âm lượng chung thành **{vol_percent}%**.",
                ephemeral=True,
            )

    async def _ensure_same_voice(self, interaction: discord.Interaction) -> bool:
        vc = self.player.voice_client
        if vc is None or not vc.is_connected():
            await interaction.response.send_message(
                "Bot hiện không còn ở trong kênh thoại.", ephemeral=True
            )
            return False
        member = interaction.user
        if not isinstance(member, discord.Member) or not member.voice or member.voice.channel != vc.channel:
            await interaction.response.send_message(
                "Bạn cần vào cùng kênh thoại với bot để điều khiển nhạc.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Tạm dừng", emoji="⏯️", style=discord.ButtonStyle.primary, row=0)
    async def pause_resume_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        vc = self.player.voice_client
        assert vc is not None
        if vc.is_paused():
            vc.resume()
            status_msg = "▶️ Đã tiếp tục phát nhạc."
        elif vc.is_playing():
            vc.pause()
            status_msg = "⏸️ Đã tạm dừng nhạc."
        else:
            status_msg = "Hiện không có bài nào đang phát."
        await self._apply_update(interaction)
        await interaction.followup.send(status_msg, ephemeral=True)

    @discord.ui.button(label="Bỏ qua", emoji="⏭️", style=discord.ButtonStyle.secondary, row=0)
    async def skip_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        skipped = self.player.skip()
        if skipped:
            await interaction.response.send_message(
                f"⏭️ {interaction.user.mention} đã bỏ qua bài **{skipped.title}**."
            )
        else:
            await interaction.response.send_message(
                "Hiện không có bài nào để bỏ qua.", ephemeral=True
            )

    @discord.ui.button(label="Lặp: Tắt", emoji="🔁", style=discord.ButtonStyle.secondary, row=0)
    async def loop_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        mode = self.player.cycle_loop_mode()
        await self._apply_update(interaction)
        await interaction.followup.send(
            f"🔁 Chế độ lặp: **{mode.label_vi}**", ephemeral=True
        )

    @discord.ui.button(label="Dừng", emoji="⏹️", style=discord.ButtonStyle.danger, row=0)
    async def stop_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        await self.player.stop(clear_queue=True)
        self._disable_all()
        self.stop()
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            f"⏹️ {interaction.user.mention} đã dừng phát và xóa hàng đợi."
        )

    @discord.ui.button(emoji="🔇", style=discord.ButtonStyle.secondary, row=1)
    async def mute_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        self.player.toggle_mute(updated_by=interaction.user.display_name)
        await self._apply_update(interaction)

    @discord.ui.button(label="-10%", emoji="◀️", style=discord.ButtonStyle.secondary, row=1)
    async def vol_down_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        self.player.adjust_volume(
            -VOLUME_STEP_PERCENT,
            updated_by=interaction.user.display_name,
        )
        await self._apply_update(interaction)

    @discord.ui.button(label="50%", emoji="🔉", style=discord.ButtonStyle.secondary, row=1)
    async def vol_level_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        await interaction.response.send_modal(VolumeModal(self))

    @discord.ui.button(label="+10%", emoji="▶️", style=discord.ButtonStyle.secondary, row=1)
    async def vol_up_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self._ensure_same_voice(interaction):
            return
        self.player.adjust_volume(
            VOLUME_STEP_PERCENT,
            updated_by=interaction.user.display_name,
        )
        await self._apply_update(interaction)

    async def on_timeout(self) -> None:
        self._disable_all()
        msg = self.player.now_playing_message
        if msg is not None and self.player.now_playing_view is self:
            try:
                await msg.edit(view=self)
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                logger.warning(
                    "Could not disable timed-out control view on message %s in guild %s: %s",
                    msg.id,
                    self.player.guild.id,
                    exc,
                )
