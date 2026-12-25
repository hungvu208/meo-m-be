from __future__ import annotations

import inspect
import logging
import struct
from typing import Any

logger = logging.getLogger(__name__)

_PATCH_APPLIED = False


def apply_dave_patch() -> bool:
    """Patch discord.py 2.7.x DAVE transition handling for davey >= 0.2.0.

    In davey 0.2.x, ``process_welcome`` and ``process_commit`` no longer switch
    encryption keys automatically; callers must invoke ``prepare_transition``
    and ``execute_transition``. Without this patch, discord.py 2.7.1 leaves the
    DAVE session unready and sends unencrypted Opus packets into E2EE voice
    channels, which Discord clients silently drop (green speaking ring, no sound).
    """
    global _PATCH_APPLIED
    if _PATCH_APPLIED:
        return True

    try:
        import davey
        from discord.gateway import DiscordVoiceWebSocket
        from discord.voice_state import VoiceConnectionState
    except ImportError:
        return False

    if not (
        hasattr(davey.DaveSession, "prepare_transition")
        and hasattr(davey.DaveSession, "execute_transition")
    ):
        return False

    # Skip automatically if a newer discord.py version already handles execute_transition.
    try:
        src = inspect.getsource(VoiceConnectionState._execute_transition)
        if "dave_session.execute_transition(" in src:
            logger.debug("discord.py already invokes dave_session.execute_transition; skipping patch.")
            return False
    except OSError:
        pass

    # 1. Patch VoiceConnectionState.can_encrypt to also check dave_session.can_encrypt.
    @property
    def _patched_can_encrypt(self: Any) -> bool:
        session = self.dave_session
        if self.dave_protocol_version == 0 or session is None:
            return False
        if not session.ready:
            return False
        return bool(getattr(session, "can_encrypt", True))

    VoiceConnectionState.can_encrypt = _patched_can_encrypt  # type: ignore[assignment]

    # 2. Patch VoiceConnectionState._execute_transition to call dave_session.execute_transition.
    async def _patched_execute_transition(self: Any, transition_id: int) -> None:
        logger.debug("Executing DAVE transition id %d", transition_id)
        if transition_id not in self.dave_pending_transitions:
            logger.warning(
                "Received execute transition, but no pending transition for id %d",
                transition_id,
            )
            return

        old_version = self.dave_protocol_version
        self.dave_protocol_version = self.dave_pending_transitions.pop(transition_id)

        if self.dave_session is not None:
            if self.dave_protocol_version == 0:
                self.dave_session.reset()
            else:
                executed = self.dave_session.execute_transition(transition_id)
                logger.info(
                    "DAVE transition %d applied (executed=%s, protocol=%d, ready=%s, can_encrypt=%s, epoch=%s)",
                    transition_id,
                    executed,
                    self.dave_protocol_version,
                    self.dave_session.ready,
                    getattr(self.dave_session, "can_encrypt", None),
                    self.dave_session.epoch,
                )

        if old_version != self.dave_protocol_version and self.dave_protocol_version == 0:
            self.dave_downgraded = True
            logger.debug("DAVE session downgraded to protocol 0")
        elif transition_id > 0 and self.dave_downgraded:
            self.dave_downgraded = False
            if self.dave_session is not None:
                self.dave_session.set_passthrough_mode(True, 10)
            logger.debug("DAVE session upgraded")

    VoiceConnectionState._execute_transition = _patched_execute_transition  # type: ignore[method-assign]

    # 3. Patch DiscordVoiceWebSocket.received_message for DAVE_PREPARE_TRANSITION (op 21).
    orig_received_message = DiscordVoiceWebSocket.received_message

    async def _patched_received_message(self: Any, msg: dict[str, Any]) -> None:
        op = msg.get("op")
        if op == self.DAVE_PREPARE_TRANSITION and self._connection.dave_session is not None:
            data = msg.get("d") or {}
            state = self._connection
            transition_id = int(data["transition_id"])
            protocol_version = int(data["protocol_version"])
            logger.debug(
                "Preparing DAVE transition id %d for protocol version %d",
                transition_id,
                protocol_version,
            )
            state.dave_pending_transitions[transition_id] = protocol_version
            state.dave_session.prepare_transition(transition_id, protocol_version)
            if transition_id == 0:
                await state._execute_transition(0)
            else:
                if protocol_version == 0:
                    state.dave_session.set_passthrough_mode(True, 120)
                await self.send_transition_ready(transition_id)
            await self._hook(self, msg)
            return

        await orig_received_message(self, msg)

    DiscordVoiceWebSocket.received_message = _patched_received_message  # type: ignore[method-assign]

    # 4. Patch DiscordVoiceWebSocket.received_binary_message for MLS commit (29) & welcome (30).
    orig_received_binary = DiscordVoiceWebSocket.received_binary_message

    async def _patched_received_binary_message(self: Any, msg: bytes) -> None:
        if len(msg) < 3:
            await orig_received_binary(self, msg)
            return

        op = msg[2]
        state = self._connection
        if state.dave_session is None or op not in (
            self.MLS_ANNOUNCE_COMMIT_TRANSITION,
            self.MLS_WELCOME,
        ):
            await orig_received_binary(self, msg)
            return

        self.seq_ack = struct.unpack_from(">H", msg, 0)[0]
        transition_id = struct.unpack_from(">H", msg, 3)[0]

        if op == self.MLS_ANNOUNCE_COMMIT_TRANSITION:
            try:
                should_prepare = state.dave_session.process_commit(msg[5:])
                if should_prepare is not False:
                    state.dave_session.prepare_transition(
                        transition_id, state.dave_protocol_version
                    )
                    state.dave_pending_transitions[transition_id] = state.dave_protocol_version
                    if transition_id == 0:
                        await state._execute_transition(0)
                    else:
                        await self.send_transition_ready(transition_id)
                logger.debug(
                    "MLS commit processed for transition id %d (prepare=%s)",
                    transition_id,
                    should_prepare,
                )
            except Exception:
                logger.warning(
                    "Failed processing MLS commit for transition %d; recovering",
                    transition_id,
                    exc_info=True,
                )
                await state._recover_from_invalid_commit(transition_id)
        elif op == self.MLS_WELCOME:
            try:
                state.dave_session.process_welcome(msg[5:])
                state.dave_session.prepare_transition(
                    transition_id, state.dave_protocol_version
                )
                state.dave_pending_transitions[transition_id] = state.dave_protocol_version
                if transition_id == 0:
                    await state._execute_transition(0)
                else:
                    await self.send_transition_ready(transition_id)
                logger.debug("MLS welcome processed for transition id %d", transition_id)
            except Exception:
                logger.warning(
                    "Failed processing MLS welcome for transition %d; recovering",
                    transition_id,
                    exc_info=True,
                )
                await state._recover_from_invalid_commit(transition_id)

    DiscordVoiceWebSocket.received_binary_message = _patched_received_binary_message  # type: ignore[method-assign]

    _PATCH_APPLIED = True
    logger.info("Applied DAVE 0.2.x transition compatibility patch for discord.py.")
    return True
