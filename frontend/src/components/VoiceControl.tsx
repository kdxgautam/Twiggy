import { useEffect, useRef, useState } from "react";
import { Room, RoomEvent, Track } from "livekit-client";
import { Loader2, Mic, MicOff, PhoneOff, Volume2, VolumeX } from "lucide-react";
import { api, AppApiError } from "../api/client";

type AgentVoiceState = "joining" | "listening" | "thinking" | "speaking";

interface VoiceControlProps {
  threadId: string | null;
  onSessionEnded?: () => void;
}

export function VoiceControl({ threadId, onSessionEnded }: VoiceControlProps) {
  const [connected, setConnected] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [micMuted, setMicMuted] = useState(false);
  const [speakerMuted, setSpeakerMuted] = useState(false);
  const [agentState, setAgentState] = useState<AgentVoiceState>("joining");
  const [roomName, setRoomName] = useState<string | null>(null);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const roomRef = useRef<Room | null>(null);
  const audioContainerRef = useRef<HTMLDivElement>(null);
  const greetingAudioRef = useRef<HTMLAudioElement | null>(null);
  const greetingTimerRef = useRef<number | null>(null);

  function syncAgentStateFromRoom(room: Room) {
    const remotes = room.remoteParticipants;
    if (!remotes || typeof remotes.values !== "function") {
      setAgentState("joining");
      return;
    }
    const participants = Array.from(remotes.values());
    if (participants.length === 0) {
      setAgentState("joining");
      return;
    }
    const rawState = participants
      .map((p) => p.attributes?.["lk.agent.state"])
      .find((v): v is string => typeof v === "string" && v.length > 0);
    if (rawState === "speaking") {
      setAgentState("speaking");
    } else if (rawState === "thinking") {
      setAgentState("thinking");
    } else if (rawState === "initializing") {
      setAgentState("joining");
    } else {
      setAgentState("listening");
    }
  }

  function stopGreetingAudio() {
    if (greetingTimerRef.current !== null) {
      window.clearTimeout(greetingTimerRef.current);
      greetingTimerRef.current = null;
    }
    if (greetingAudioRef.current) {
      try {
        greetingAudioRef.current.pause();
        greetingAudioRef.current.currentTime = 0;
      } catch {
        // ignore audio teardown errors in test/headless environments
      }
      greetingAudioRef.current = null;
    }
  }

  useEffect(() => {
    return () => {
      stopGreetingAudio();
      if (roomRef.current) {
        void roomRef.current.disconnect();
        roomRef.current = null;
      }
    };
  }, []);

  // Keep chat messages and live cart synced while a voice call is active.
  useEffect(() => {
    if (!connected || !onSessionEnded) return;
    const timer = window.setInterval(() => {
      onSessionEnded();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [connected, onSessionEnded]);

  function applySpeakerMute(muted: boolean) {
    if (greetingAudioRef.current) {
      greetingAudioRef.current.muted = muted;
    }
    const container = audioContainerRef.current;
    if (!container) return;
    for (const el of container.querySelectorAll("audio")) {
      el.muted = muted;
    }
  }

  async function handleToggleVoice() {
    if (connected || roomRef.current) {
      stopGreetingAudio();
      await roomRef.current?.disconnect();
      roomRef.current = null;
      setConnected(false);
      setMicMuted(false);
      setSpeakerMuted(false);
      setAgentState("joining");
      setRoomName(null);
      setStatusText("Voice session ended.");
      onSessionEnded?.();
      return;
    }

    setError(null);
    setConnecting(true);
    setStatusText("Connecting voice…");
    // Play pre-synthesized deterministic Gnani greeting after 2s
    // so LiveKit gets extra time to connect in parallel behind it.
    stopGreetingAudio();
    if (typeof Audio !== "undefined") {
      greetingTimerRef.current = window.setTimeout(() => {
        greetingTimerRef.current = null;
        try {
          const greeting = new Audio("/genie-greeting.wav");
          greeting.muted = speakerMuted;
          greetingAudioRef.current = greeting;
          const playResult = greeting.play();
          if (playResult && typeof playResult.catch === "function") {
            playResult.catch(() => {
              // ignore autoplay blocks or jsdom stub errors
            });
          }
        } catch {
          // ignore environments without Audio playback support
        }
      }, 2000);
    }
    try {
      const tokenRes = await api.getVoiceToken(threadId);
      const room = new Room();
      roomRef.current = room;

      room.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio && audioContainerRef.current) {
          const el = track.attach();
          el.muted = speakerMuted;
          audioContainerRef.current.appendChild(el);
        }
      });

      room.on(RoomEvent.TrackUnsubscribed, (track) => {
        if (track.kind === Track.Kind.Audio) {
          for (const el of track.detach()) {
            el.remove();
          }
        }
      });

      if (RoomEvent.ParticipantConnected) {
        room.on(RoomEvent.ParticipantConnected, () => syncAgentStateFromRoom(room));
      }
      if (RoomEvent.ParticipantDisconnected) {
        room.on(RoomEvent.ParticipantDisconnected, () => syncAgentStateFromRoom(room));
      }
      if (RoomEvent.ParticipantAttributesChanged) {
        room.on(RoomEvent.ParticipantAttributesChanged, () => syncAgentStateFromRoom(room));
      }

      room.on(RoomEvent.Disconnected, () => {
        roomRef.current = null;
        setConnected(false);
        setMicMuted(false);
        setSpeakerMuted(false);
        setAgentState("joining");
        setRoomName(null);
        setStatusText("Voice disconnected.");
        onSessionEnded?.();
      });

      await room.connect(tokenRes.url, tokenRes.token);
      syncAgentStateFromRoom(room);
      await room.localParticipant.setMicrophoneEnabled(true);
      setConnected(true);
      setMicMuted(false);
      setRoomName(tokenRes.room_name);
      setStatusText(`Voice active (${tokenRes.room_name})`);
    } catch (err) {
      roomRef.current = null;
      setConnected(false);
      setMicMuted(false);
      setAgentState("joining");
      setRoomName(null);
      setStatusText(null);
      setError(
        err instanceof AppApiError
          ? err.message
          : "Could not start LiveKit voice session.",
      );
    } finally {
      setConnecting(false);
    }
  }

  async function handleToggleMic() {
    if (!roomRef.current || !connected) return;
    const nextMuted = !micMuted;
    try {
      await roomRef.current.localParticipant.setMicrophoneEnabled(!nextMuted);
      setMicMuted(nextMuted);
      setStatusText(nextMuted ? "Microphone muted." : "Listening…");
    } catch {
      setError("Could not toggle microphone.");
    }
  }

  function handleToggleSpeaker() {
    const nextMuted = !speakerMuted;
    setSpeakerMuted(nextMuted);
    applySpeakerMute(nextMuted);
  }

  return (
    <div
      className={`voice-bar ${connected ? "voice-bar-active" : ""}`}
      role="region"
      aria-label="Voice ordering controls"
    >
      <div className="voice-bar-info">
        {connected ? (
          <>
            {micMuted ? (
              <>
                <MicOff aria-hidden="true" size={14} color="var(--text-muted)" />
                <strong className="voice-bar-title">Mic muted</strong>
              </>
            ) : agentState === "joining" ? (
              <>
                <Loader2 aria-hidden="true" size={14} className="spin" />
                <strong className="voice-bar-title">Genie joining…</strong>
                <span className="hint" style={{ fontSize: "0.75rem" }}>
                  Wait a moment before speaking
                </span>
              </>
            ) : agentState === "thinking" ? (
              <>
                <Loader2 aria-hidden="true" size={14} className="spin" />
                <strong className="voice-bar-title">Genie is thinking…</strong>
              </>
            ) : agentState === "speaking" ? (
              <>
                <span className="live-dot" aria-hidden="true" />
                <strong className="voice-bar-title">Genie is speaking…</strong>
              </>
            ) : (
              <>
                <span className="live-dot" aria-hidden="true" />
                <strong className="voice-bar-title">Listening — speak now</strong>
              </>
            )}
            {roomName && (
              <span className="badge" style={{ fontFamily: "var(--font-mono)", fontSize: "0.68rem" }}>
                {roomName}
              </span>
            )}
          </>
        ) : (
          <>
            <Mic aria-hidden="true" size={14} color="var(--brand)" />
            <strong className="voice-bar-title">Voice ordering</strong>
            <span className="hint" style={{ fontSize: "0.76rem" }}>
              {statusText ?? "LiveKit + Gnani (English & Hinglish)"}
            </span>
          </>
        )}
      </div>

      <div className="voice-controls-group">
        {connected && (
          <>
            <button
              type="button"
              className={`btn btn-sm ${micMuted ? "btn-accent" : ""}`}
              aria-pressed={micMuted}
              aria-label={micMuted ? "Unmute microphone" : "Mute microphone"}
              onClick={() => void handleToggleMic()}
            >
              {micMuted ? (
                <MicOff aria-hidden="true" size={14} />
              ) : (
                <Mic aria-hidden="true" size={14} />
              )}
              <span>{micMuted ? "Unmute mic" : "Mute mic"}</span>
            </button>
            <button
              type="button"
              className={`btn btn-sm ${speakerMuted ? "btn-accent" : ""}`}
              aria-pressed={speakerMuted}
              aria-label={speakerMuted ? "Unmute speaker" : "Mute speaker"}
              onClick={handleToggleSpeaker}
            >
              {speakerMuted ? (
                <VolumeX aria-hidden="true" size={14} />
              ) : (
                <Volume2 aria-hidden="true" size={14} />
              )}
              <span>{speakerMuted ? "Unmute audio" : "Mute audio"}</span>
            </button>
          </>
        )}

        <button
          type="button"
          className={`btn btn-sm ${connected ? "btn-danger" : "btn-primary"}`}
          aria-pressed={connected}
          disabled={connecting}
          onClick={() => void handleToggleVoice()}
        >
          {connected ? (
            <PhoneOff aria-hidden="true" size={14} />
          ) : (
            <Mic aria-hidden="true" size={14} />
          )}
          <span>{connecting ? "Connecting…" : connected ? "End voice" : "Start voice"}</span>
        </button>
      </div>

      {statusText && connected && (
        <span className="visually-hidden" aria-live="polite">
          {statusText}
        </span>
      )}
      {error && (
        <span className="badge badge-danger" role="alert" style={{ flexBasis: "100%" }}>
          {error}
        </span>
      )}
      <div ref={audioContainerRef} hidden />
    </div>
  );
}
