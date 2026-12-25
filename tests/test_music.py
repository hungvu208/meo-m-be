from __future__ import annotations

import asyncio
import subprocess
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from bot import YouTubeMusicBot
from music.dave_patch import apply_dave_patch
from music.player import (
    GuildMusicPlayer,
    LoopMode,
    TrackedPCMVolumeTransformer,
    _StderrRingBuffer,
    build_ffmpeg_before_options,
    build_now_playing_embed,
    format_volume_bar,
    resolve_ffmpeg_executable,
    volume_emoji,
)
from music.views import PlayerControlView, VolumeModal
from music.youtube import (
    Track,
    YouTubeError,
    YouTubeService,
    _entry_to_track,
    _parse_youtubei_search_response,
    is_playlist_url,
    is_url,
)


class TestYouTubeHelpers(unittest.TestCase):
    def test_is_url(self) -> None:
        self.assertTrue(is_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_url("https://youtu.be/dQw4w9WgXcQ"))
        self.assertFalse(is_url("Sơn Tùng MTP Lạc Trôi"))
        self.assertFalse(is_url(""))

    def test_is_playlist_url(self) -> None:
        self.assertTrue(is_playlist_url("https://www.youtube.com/playlist?list=PL123456"))
        self.assertFalse(
            is_playlist_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ")
        )
        self.assertFalse(is_playlist_url("https://youtu.be/dQw4w9WgXcQ"))

    def test_track_formatted_duration(self) -> None:
        self.assertEqual(Track("A", "https://youtu.be/1", duration=65).formatted_duration, "01:05")
        self.assertEqual(Track("B", "https://youtu.be/2", duration=3661).formatted_duration, "1:01:01")
        self.assertEqual(Track("C", "https://youtu.be/3", is_live=True).formatted_duration, "LIVE")
        self.assertEqual(Track("D", "https://youtu.be/4", duration=None).formatted_duration, "Không rõ")

    def test_entry_to_track_builds_youtube_url_from_id(self) -> None:
        track = _entry_to_track(
            {
                "id": "dQw4w9WgXcQ",
                "title": "Test Song",
                "duration": 213,
                "channel": "Test Channel",
            },
            requester_id=123,
            requester_name="Tester",
        )
        self.assertIsNotNone(track)
        assert track is not None
        self.assertEqual(track.webpage_url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(track.thumbnail, "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg")
        self.assertEqual(track.uploader, "Test Channel")


class TestYouTubeServiceMocked(unittest.IsolatedAsyncioTestCase):
    async def test_search_returns_tracks_with_links(self) -> None:
        service = YouTubeService()
        fake_response = {
            "entries": [
                {
                    "id": "abc12345678",
                    "title": "Bài hát 1",
                    "duration": 180,
                    "uploader": "Ca sĩ A",
                },
                {
                    "id": "xyz98765432",
                    "title": "Bài hát 2",
                    "duration": 240,
                    "uploader": "Ca sĩ B",
                },
            ]
        }
        with (
            patch.object(service, "_fast_youtubei_search", AsyncMock(return_value=[])),
            patch.object(service, "_extract_sync", return_value=fake_response) as mock_extract,
        ):
            results = await service.search("nhạc chill", limit=5)

        mock_extract.assert_called_once()
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].webpage_url, "https://www.youtube.com/watch?v=abc12345678")
        self.assertEqual(results[1].title, "Bài hát 2")

    def test_parse_youtubei_search_response(self) -> None:
        sample = {
            "contents": {
                "twoColumnSearchResultsRenderer": {
                    "primaryContents": {
                        "sectionListRenderer": {
                            "contents": [
                                {
                                    "itemSectionRenderer": {
                                        "contents": [
                                            {
                                                "videoRenderer": {
                                                    "videoId": "Llw9Q6akRo4",
                                                    "title": {"runs": [{"text": "LẠC TRÔI"}]},
                                                    "ownerText": {"runs": [{"text": "Sơn Tùng M-TP"}]},
                                                    "lengthText": {"simpleText": "4:32"},
                                                    "thumbnail": {
                                                        "thumbnails": [{"url": "https://img.example/1.jpg"}]
                                                    },
                                                }
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    }
                }
            }
        }
        tracks = _parse_youtubei_search_response(sample, limit=5)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].title, "LẠC TRÔI")
        self.assertEqual(tracks[0].webpage_url, "https://www.youtube.com/watch?v=Llw9Q6akRo4")
        self.assertEqual(tracks[0].formatted_duration, "04:32")
        self.assertEqual(tracks[0].uploader, "Sơn Tùng M-TP")

    async def test_search_skips_channel_entries(self) -> None:
        service = YouTubeService()
        fake_response = {
            "entries": [
                {
                    "id": "UC123456",
                    "title": "Sơn Tùng M-TP Official",
                    "url": "https://www.youtube.com/@SonTungMTP",
                    "ie_key": "YoutubeTab",
                },
                {
                    "id": "Llw9Q6akRo4",
                    "title": "LẠC TRÔI",
                    "duration": 272,
                    "ie_key": "Youtube",
                },
            ]
        }
        with (
            patch.object(service, "_fast_youtubei_search", AsyncMock(return_value=[])),
            patch.object(service, "_extract_sync", return_value=fake_response),
        ):
            results = await service.search("Sơn Tùng", limit=5)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "LẠC TRÔI")

    async def test_resolve_query_keyword_plays_top_result(self) -> None:
        service = YouTubeService()
        top_track = Track(
            title="LẠC TRÔI",
            webpage_url="https://www.youtube.com/watch?v=Llw9Q6akRo4",
            duration=272,
        )
        with patch.object(service, "search", AsyncMock(return_value=[top_track])) as mock_search:
            tracks = await service.resolve_query("Lạc Trôi Sơn Tùng")

        mock_search.assert_awaited_once_with(
            "Lạc Trôi Sơn Tùng",
            limit=1,
            requester_id=None,
            requester_name=None,
        )
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].title, "LẠC TRÔI")

    async def test_get_stream_info_falls_back_when_fast_client_fails(self) -> None:
        service = YouTubeService()
        track = Track("Test Song", "https://www.youtube.com/watch?v=Llw9Q6akRo4")
        fallback_data = {
            "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/ok",
            "http_headers": {"User-Agent": "TestUA"},
            "duration": 272,
        }
        with patch.object(
            service,
            "_extract_sync",
            side_effect=[YouTubeError("fast client failed"), fallback_data],
        ) as mock_extract:
            stream_url, headers = await service.get_stream_info(track)

        self.assertEqual(mock_extract.call_count, 2)
        self.assertTrue(stream_url.startswith("https://manifest.googlevideo.com/"))
        self.assertEqual(headers.get("User-Agent"), "TestUA")

    async def test_empty_query_raises(self) -> None:
        service = YouTubeService()
        with self.assertRaises(YouTubeError):
            await service.search("   ")

    def test_deno_and_cookies_options(self) -> None:
        service = YouTubeService(cookies_from_browser="firefox:default-release")
        opts = service._base_options()
        self.assertIn("js_runtimes", opts)
        self.assertIn("deno", opts["js_runtimes"])
        self.assertEqual(opts.get("cookiesfrombrowser"), ("firefox", "default-release"))


class TestPlayerAndFfmpeg(unittest.IsolatedAsyncioTestCase):
    def test_ffmpeg_executable_resolves_and_runs(self) -> None:
        ffmpeg_path = resolve_ffmpeg_executable()
        self.assertTrue(len(ffmpeg_path) > 0)
        result = subprocess.run(
            [ffmpeg_path, "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("ffmpeg version", result.stdout.lower())

    async def test_bot_registers_all_music_commands(self) -> None:
        bot = YouTubeMusicBot(command_prefix="!")
        from music import MusicCog

        await bot.add_cog(
            MusicCog(bot, youtube=bot.youtube, ffmpeg_executable=bot.ffmpeg_executable)
        )
        command_names = {cmd.name for cmd in bot.commands}
        expected = {
            "play",
            "search",
            "pause",
            "resume",
            "skip",
            "stop",
            "queue",
            "nowplaying",
            "loop",
            "volume",
            "remove",
            "clear",
            "leave",
        }
        self.assertTrue(expected.issubset(command_names))
        await bot.close()

    def test_build_ffmpeg_before_options(self) -> None:
        direct = build_ffmpeg_before_options(
            "https://rr1.googlevideo.com/videoplayback?id=1",
            {"User-Agent": "Mozilla/5.0 Test"},
        )
        self.assertIn("-reconnect 1", direct)
        self.assertIn("-user_agent", direct)

        hls = build_ffmpeg_before_options(
            "https://manifest.googlevideo.com/api/manifest/hls_playlist/foo.m3u8",
            {"User-Agent": "Mozilla/5.0 Test"},
        )
        self.assertNotIn("-reconnect 1", hls)
        self.assertIn("-nostdin", hls)

    def test_tracked_pcm_volume_transformer_reads_and_captures_stderr(self) -> None:
        ff = resolve_ffmpeg_executable()
        buf = _StderrRingBuffer()
        raw = discord.FFmpegPCMAudio(
            "sine=frequency=440:duration=1",
            executable=ff,
            stderr=buf,
            before_options="-f lavfi",
        )
        src = TrackedPCMVolumeTransformer(raw, volume=0.5, stderr_buffer=buf)
        try:
            frame = src.read()
            self.assertEqual(len(frame), 3840)
            self.assertEqual(src.frames_read, 1)
            self.assertIsNone(src._current_error)
        finally:
            src.cleanup()

    def test_loop_mode_and_volume(self) -> None:
        fake_bot = MagicMock()
        fake_guild = MagicMock()
        fake_guild.id = 999
        fake_guild.voice_client = None

        player = GuildMusicPlayer(
            fake_bot,
            fake_guild,
            YouTubeService(),
            ffmpeg_executable="ffmpeg",
        )
        self.assertEqual(player.loop_mode, LoopMode.OFF)
        self.assertEqual(player.cycle_loop_mode(), LoopMode.TRACK)
        self.assertEqual(player.cycle_loop_mode(), LoopMode.QUEUE)
        self.assertEqual(player.cycle_loop_mode(), LoopMode.OFF)

        self.assertAlmostEqual(player.set_volume(150), 1.5)
        self.assertAlmostEqual(player.set_volume(999), 2.0)
        self.assertAlmostEqual(player.set_volume(-10), 0.0)

        # adjust_volume and toggle_mute remember last non-zero volume
        player.set_volume(60, updated_by="An")
        self.assertEqual(player.volume_updated_by, "An")
        self.assertAlmostEqual(player.adjust_volume(10, updated_by="Bình"), 0.7)
        self.assertEqual(player.volume_updated_by, "Bình")
        muted, vol = player.toggle_mute(updated_by="Chi")
        self.assertTrue(muted)
        self.assertAlmostEqual(vol, 0.0)
        muted, vol = player.toggle_mute(updated_by="Chi")
        self.assertFalse(muted)
        self.assertAlmostEqual(vol, 0.7)

    def test_volume_bar_and_emoji_formatting(self) -> None:
        self.assertEqual(volume_emoji(0.0), "🔇")
        self.assertEqual(volume_emoji(0.25), "🔈")
        self.assertEqual(volume_emoji(0.5), "🔉")
        self.assertEqual(volume_emoji(1.0), "🔊")
        self.assertEqual(format_volume_bar(0.0), "🔘▬▬▬▬▬▬▬▬▬▬")
        self.assertEqual(format_volume_bar(1.0), "▬▬▬▬▬🔘▬▬▬▬▬")
        self.assertEqual(format_volume_bar(2.0), "▬▬▬▬▬▬▬▬▬▬🔘")

    def test_build_now_playing_embed(self) -> None:
        track = Track(
            title="Lạc Trôi",
            webpage_url="https://www.youtube.com/watch?v=Llw9Q6akRo4",
            duration=233,
            uploader="Sơn Tùng M-TP Official",
            requester_name="Minh",
        )
        embed = build_now_playing_embed(
            track,
            loop_mode=LoopMode.TRACK,
            volume=0.8,
            queue_length=3,
            volume_updated_by="Lan",
        )
        self.assertIn("Lạc Trôi", embed.description or "")
        field_values = [f.value for f in embed.fields]
        self.assertIn("https://www.youtube.com/watch?v=Llw9Q6akRo4", field_values)
        self.assertTrue(any("80%" in (v or "") and "🔘" in (v or "") for v in field_values))
        self.assertIn("Lan", embed.footer.text or "")

    async def test_player_control_view_volume_bar_shared_controls(self) -> None:
        fake_bot = MagicMock()
        fake_bot.loop = asyncio.get_running_loop()
        fake_channel = MagicMock()
        fake_source = MagicMock(spec=discord.PCMVolumeTransformer)
        fake_source.volume = 0.5

        fake_vc = MagicMock(spec=discord.VoiceClient)
        fake_vc.is_playing.return_value = True
        fake_vc.is_paused.return_value = False
        fake_vc.is_connected.return_value = True
        fake_vc.channel = fake_channel
        fake_vc.source = fake_source

        fake_guild = MagicMock()
        fake_guild.id = 77
        fake_guild.voice_client = fake_vc

        player = GuildMusicPlayer(
            fake_bot,
            fake_guild,
            YouTubeService(),
            ffmpeg_executable="ffmpeg",
        )
        player.current = Track("Lạc Trôi", "https://www.youtube.com/watch?v=Llw9Q6akRo4")

        view = PlayerControlView(player)

        # Verify pure in-Discord 2-row layout: row 0 = playback, row 1 = volume bar (no dropdown, no web link)
        self.assertEqual(view.pause_resume_button.row, 0)
        self.assertEqual(view.skip_button.row, 0)
        self.assertEqual(view.loop_button.row, 0)
        self.assertEqual(view.stop_button.row, 0)
        self.assertEqual(view.mute_button.row, 1)
        self.assertEqual(view.vol_down_button.row, 1)
        self.assertEqual(view.vol_level_button.row, 1)
        self.assertEqual(view.vol_up_button.row, 1)
        self.assertFalse(any(isinstance(c, discord.ui.Select) for c in view.children))
        self.assertFalse(
            any(isinstance(c, discord.ui.Button) and c.style == discord.ButtonStyle.link for c in view.children)
        )
        self.assertIn("50%", view.vol_level_button.label or "")

        def _make_interaction(member_name: str, channel: object) -> MagicMock:
            member = MagicMock(spec=discord.Member)
            member.display_name = member_name
            member.mention = f"@{member_name}"
            member.voice = MagicMock(channel=channel) if channel is not None else None
            inter = MagicMock(spec=discord.Interaction)
            inter.user = member
            inter.message = MagicMock()
            inter.response = MagicMock()
            inter.response.edit_message = AsyncMock()
            inter.response.send_message = AsyncMock()
            inter.response.send_modal = AsyncMock()
            inter.followup = MagicMock()
            inter.followup.send = AsyncMock()
            return inter

        # User A in same voice channel raises volume by +10%
        inter_a = _make_interaction("Minh", fake_channel)
        await view.vol_up_button.callback(inter_a)
        self.assertAlmostEqual(player.volume, 0.6)
        self.assertAlmostEqual(fake_source.volume, 0.6)
        self.assertEqual(view.vol_level_button.label, "60%")
        inter_a.response.edit_message.assert_awaited_once()

        # User C submits exact volume via modal
        inter_c = _make_interaction("Trang", fake_channel)
        modal = VolumeModal(view)
        modal.volume_input._value = "125%"
        await modal.on_submit(inter_c)
        self.assertAlmostEqual(player.volume, 1.25)
        self.assertAlmostEqual(fake_source.volume, 1.25)
        self.assertEqual(view.vol_level_button.label, "125%")

        # Mute disables vol_down_button and restores on second click
        inter_mute = _make_interaction("Trang", fake_channel)
        await view.mute_button.callback(inter_mute)
        self.assertAlmostEqual(player.volume, 0.0)
        self.assertTrue(view.vol_down_button.disabled)
        self.assertEqual(view.mute_button.style, discord.ButtonStyle.danger)

        inter_unmute = _make_interaction("Trang", fake_channel)
        await view.mute_button.callback(inter_unmute)
        self.assertAlmostEqual(player.volume, 1.25)
        self.assertFalse(view.vol_down_button.disabled)

        # User outside the voice channel cannot adjust volume
        inter_outsider = _make_interaction("Khách", MagicMock())
        await view.vol_down_button.callback(inter_outsider)
        self.assertAlmostEqual(player.volume, 1.25)
        inter_outsider.response.send_message.assert_awaited_once()

        # Stop disables all buttons
        inter_stop = _make_interaction("Minh", fake_channel)
        await view.stop_button.callback(inter_stop)
        self.assertTrue(view.vol_up_button.disabled)
        player._cancel_idle_timer()

    async def test_skip_and_stop(self) -> None:
        fake_bot = MagicMock()
        fake_bot.loop = asyncio.get_running_loop()
        fake_vc = MagicMock(spec=discord.VoiceClient)
        fake_vc.is_playing.return_value = True
        fake_vc.is_paused.return_value = False
        fake_vc.is_connected.return_value = True
        fake_vc.disconnect = AsyncMock()

        fake_guild = MagicMock()
        fake_guild.id = 42
        fake_guild.voice_client = fake_vc

        player = GuildMusicPlayer(
            fake_bot,
            fake_guild,
            YouTubeService(),
            ffmpeg_executable="ffmpeg",
        )
        player.current = Track("Song 1", "https://www.youtube.com/watch?v=1")
        skipped = player.skip()
        self.assertIsNotNone(skipped)
        fake_vc.stop.assert_called_once()

        await player.stop(clear_queue=True)
        self.assertIsNone(player.current)
        self.assertEqual(len(player.queue), 0)
        player._cancel_idle_timer()


class TestDavePatch(unittest.IsolatedAsyncioTestCase):
    async def test_dave_patch_prepares_and_executes_transitions(self) -> None:
        import struct
        from discord.gateway import DiscordVoiceWebSocket
        from discord.voice_state import VoiceConnectionState

        self.assertTrue(apply_dave_patch())

        fake_session = MagicMock()
        fake_session.ready = True
        fake_session.can_encrypt = True
        fake_session.epoch = 1
        fake_session.process_commit.return_value = True
        fake_session.execute_transition.return_value = True

        state = VoiceConnectionState.__new__(VoiceConnectionState)
        state.dave_session = fake_session
        state.dave_protocol_version = 1
        state.dave_pending_transitions = {}
        state.dave_downgraded = False

        ws = DiscordVoiceWebSocket.__new__(DiscordVoiceWebSocket)
        ws._connection = state
        ws.seq_ack = 0
        ws.send_transition_ready = AsyncMock()
        ws._hook = AsyncMock()

        # 1. Initial MLS_WELCOME with transition_id=0 must prepare AND immediately execute.
        welcome_msg = struct.pack(">HBH", 1, DiscordVoiceWebSocket.MLS_WELCOME, 0) + b"welcome_bytes"
        await ws.received_binary_message(welcome_msg)
        fake_session.process_welcome.assert_called_once_with(b"welcome_bytes")
        fake_session.prepare_transition.assert_called_with(0, 1)
        fake_session.execute_transition.assert_called_with(0)
        ws.send_transition_ready.assert_not_called()

        # 2. MLS_ANNOUNCE_COMMIT_TRANSITION with transition_id=7 must prepare & ack, then execute on op 22.
        commit_msg = (
            struct.pack(">HBH", 2, DiscordVoiceWebSocket.MLS_ANNOUNCE_COMMIT_TRANSITION, 7)
            + b"commit_bytes"
        )
        await ws.received_binary_message(commit_msg)
        fake_session.process_commit.assert_called_once_with(b"commit_bytes")
        fake_session.prepare_transition.assert_called_with(7, 1)
        ws.send_transition_ready.assert_awaited_once_with(7)

        await state._execute_transition(7)
        fake_session.execute_transition.assert_called_with(7)


if __name__ == "__main__":
    unittest.main()
