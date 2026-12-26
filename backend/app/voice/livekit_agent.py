"""LiveKit Agents voice worker bridging STT/TTS to the Twiggy Genie backend.

All ordering mutations, safety checks, allergen enforcement, and confirmation gates
execute inside the shared GenieWorkflow / MCP domain layer via the authenticated
`/api/voice/threads/{thread_id}/utterance` endpoint.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import socket
from collections.abc import AsyncIterable
from typing import Any

import httpx
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    AutoSubscribe,
    JobContext,
    ModelSettings,
    cli,
    inference,
    llm,
)

from app.config import Settings, get_settings
from app.voice.guards import assess_voice_transcript

_IPV4_PATCHED = False


def _prefer_ipv4() -> None:
    """Prefer IPv4 addresses on Python sockets when available to avoid IPv6 stalls."""
    global _IPV4_PATCHED
    if _IPV4_PATCHED:
        return
    orig_getaddrinfo = socket.getaddrinfo

    def _ipv4_getaddrinfo(
        host: Any,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        results = orig_getaddrinfo(host, port, family, type, proto, flags)
        ipv4_results = [r for r in results if r[0] == socket.AF_INET]
        return ipv4_results or results

    socket.getaddrinfo = _ipv4_getaddrinfo  # type: ignore[assignment]
    _IPV4_PATCHED = True


def _prewarm_process(proc: Any) -> None:
    _ = proc
    _prefer_ipv4()


_prefer_ipv4()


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


class _TwiggyBackendLLM(llm.LLM):
    """Sentinel LLM marker; TwiggyVoiceAgent.llm_node delegates all turns to the backend."""

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool] | None = None,
        conn_options: Any = None,
        parallel_tool_calls: Any = None,
        tool_choice: Any = None,
        extra_kwargs: Any = None,
    ) -> llm.LLMStream:
        _ = (chat_ctx, tools, conn_options, parallel_tool_calls, tool_choice, extra_kwargs)
        raise NotImplementedError(
            "TwiggyVoiceAgent.llm_node handles turns via the Twiggy Genie backend API."
        )


class TwiggyVoiceAgent(Agent):
    """Voice front-end delegating every turn through guarded Twiggy Genie backend API."""

    def __init__(
        self,
        *,
        backend_base_url: str,
        thread_id: str,
        room_name: str = "",
        bearer_token: str | None = None,
        worker_secret: str | None = None,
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
        self._room_name = room_name
        self._bearer_token = bearer_token
        self._worker_secret = worker_secret
        self._min_confidence = min_confidence
        self._http_client: httpx.AsyncClient | None = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=30.0)
        return self._http_client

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

        if self._bearer_token:
            url = f"{self._backend_base_url}/api/voice/threads/{self._thread_id}/utterance"
            headers = {"Authorization": f"Bearer {self._bearer_token}"}
        elif self._room_name and self._worker_secret:
            sig = hmac.new(
                self._worker_secret.encode("utf-8"),
                self._room_name.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            url = f"{self._backend_base_url}/api/voice/rooms/{self._room_name}/utterance"
            headers = {"X-Voice-Worker-Auth": sig}
        else:
            yield (
                "Voice session is missing backend authorization. Please reconnect from the "
                "Twiggy Genie web app."
            )
            return
        async def _post_utterance() -> httpx.Response:
            client = self._get_http_client()
            return await client.post(
                url,
                headers=headers,
                json={"transcript": assessment.sanitized_text, "is_final": True},
            )

        req_task = asyncio.create_task(_post_utterance())
        try:
            resp = await asyncio.wait_for(asyncio.shield(req_task), timeout=0.9)
        except TimeoutError:
            # Speak filler only when the backend genuinely takes >900ms.
            yield "One moment, let me check that for you. "
            resp = await req_task

        if resp.status_code != 200:
            yield "I could not reach the ordering service right now. Nothing was changed."
            return
        data: dict[str, Any] = resp.json()
        yield str(data.get("spoken_reply") or "Could you please repeat that?")


server = AgentServer(num_idle_processes=1, setup_fnc=_prewarm_process)


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    cfg = get_settings()
    backend_url = os.environ.get("TWIGGY_BACKEND_URL", "http://127.0.0.1:8000")
    thread_id = ""
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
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
        llm=_TwiggyBackendLLM(),
        tts=tts,
        turn_handling={
            "turn_detection": "stt",
            "endpointing": {"mode": "fixed", "min_delay": 0.35, "max_delay": 1.2},
            "interruption": {"enabled": True, "mode": "vad", "min_words": 2},
        },
        aec_warmup_duration=0.0,
    )
    worker_secret = os.environ.get("TWIGGY_VOICE_WORKER_SECRET", "").strip() or (
        cfg.livekit_api_secret.get_secret_value().strip() if cfg.livekit_api_secret else None
    )
    await session.start(
        room=ctx.room,
        agent=TwiggyVoiceAgent(
            backend_base_url=backend_url,
            thread_id=thread_id,
            room_name=ctx.room.name or "",
            bearer_token=os.environ.get("TWIGGY_VOICE_SERVICE_TOKEN"),
            worker_secret=worker_secret,
            min_confidence=cfg.voice_min_confidence,
        ),
    )
    # Deterministic greeting plays client-side immediately on click while WebRTC connects.


if __name__ == "__main__":
    cli.run_app(server)
