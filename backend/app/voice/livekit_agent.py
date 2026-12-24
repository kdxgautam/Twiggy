"""LiveKit Agents voice worker bridging STT/TTS to the Twiggy Genie backend.

All ordering mutations, safety checks, allergen enforcement, and confirmation gates
execute inside the shared GenieWorkflow / MCP domain layer via the authenticated
`/api/voice/threads/{thread_id}/utterance` endpoint.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterable
from typing import Any

import httpx
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    ModelSettings,
    cli,
    inference,
    llm,
)

from app.config import Settings, get_settings
from app.voice.guards import assess_voice_transcript


def _build_speech_pipeline(cfg: Settings) -> tuple[Any, Any, str]:
    """Select Gnani Indian-language STT/TTS when GNANI_API_KEY is set, else LiveKit Inference."""
    gnani_key = (
        cfg.gnani_api_key.get_secret_value().strip()
        if cfg.gnani_api_key is not None
        else os.environ.get("GNANI_API_KEY", "").strip()
    )
    if gnani_key:
        from livekit.plugins import gnani

        g_stt = gnani.STT(
            language=cfg.gnani_stt_language,
            sample_rate=16000,
            format="transcribe",
            api_key=gnani_key,
        )
        g_tts = gnani.TTS(
            voice=cfg.gnani_tts_voice,
            model=cfg.gnani_tts_model,
            language=cfg.gnani_tts_language,
            sample_rate=16000,
            api_key=gnani_key,
        )
        return g_stt, g_tts, "gnani"

    inf_stt = inference.STT(model=cfg.livekit_stt_model, language="multi")
    inf_tts = inference.TTS(model=cfg.livekit_tts_model)
    return inf_stt, inf_tts, "livekit_inference"


def _extract_latest_user_text(chat_ctx: llm.ChatContext) -> str:
    for item in reversed(chat_ctx.items):
        if getattr(item, "role", None) == "user":
            text_content = getattr(item, "text_content", None)
            if callable(text_content):
                val = text_content()
                if val:
                    return str(val)
            elif isinstance(text_content, str) and text_content:
                return text_content
    return ""


class TwiggyVoiceAgent(Agent):
    """Voice front-end delegating every turn through guarded Twiggy Genie backend API."""

    def __init__(
        self,
        *,
        backend_base_url: str,
        thread_id: str,
        bearer_token: str | None = None,
        min_confidence: float = 0.75,
    ) -> None:
        super().__init__(
            instructions=(
                "You are Twiggy Genie, a concise, safety-first voice food ordering assistant. "
                "Always read back allergens, quantities, and totals before asking for confirmation."
            )
        )
        self._backend_base_url = backend_base_url.rstrip("/")
        self._thread_id = thread_id
        self._bearer_token = bearer_token
        self._min_confidence = min_confidence

    async def llm_node(
        self,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncIterable[str]:
        _ = (tools, model_settings)
        utterance = _extract_latest_user_text(chat_ctx)
        assessment = assess_voice_transcript(
            utterance,
            is_final=True,
            min_confidence=self._min_confidence,
        )
        if not assessment.safe_to_commit:
            yield (
                "I didn't catch that clearly. Please repeat your request or check the items "
                "and total in your visible cart."
            )
            return

        if not self._bearer_token:
            yield (
                "Voice session is missing backend authorization. Please reconnect from the "
                "Twiggy Genie web app."
            )
            return

        url = f"{self._backend_base_url}/api/voice/threads/{self._thread_id}/utterance"
        headers = {"Authorization": f"Bearer {self._bearer_token}"}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers=headers,
                json={"transcript": assessment.sanitized_text, "is_final": True},
            )
            if resp.status_code != 200:
                yield "I could not reach the ordering service right now. Nothing was changed."
                return
            data: dict[str, Any] = resp.json()
            yield str(data.get("spoken_reply") or "Could you please repeat that?")


server = AgentServer()


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    cfg = get_settings()
    backend_url = os.environ.get("TWIGGY_BACKEND_URL", "http://127.0.0.1:8000")
    thread_id = ""
    await ctx.connect()
    for participant in ctx.room.remote_participants.values():
        if participant.metadata:
            try:
                meta = json.loads(participant.metadata)
                if isinstance(meta, dict) and meta.get("thread_id"):
                    thread_id = str(meta["thread_id"])
                    break
            except json.JSONDecodeError:
                continue

    stt, tts, _provider = _build_speech_pipeline(cfg)
    session: AgentSession[Any] = AgentSession(
        stt=stt,
        tts=tts,
    )
    await session.start(
        room=ctx.room,
        agent=TwiggyVoiceAgent(
            backend_base_url=backend_url,
            thread_id=thread_id,
            bearer_token=os.environ.get("TWIGGY_VOICE_SERVICE_TOKEN"),
            min_confidence=cfg.voice_min_confidence,
        ),
    )
    await session.generate_reply(
        instructions="Greet the user briefly in English or Hinglish and ask what they want to eat."
    )


if __name__ == "__main__":
    cli.run_app(server)
