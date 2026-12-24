import { useEffect, useRef, useState } from "react";
import { Room, RoomEvent, Track } from "livekit-client";
import { Mic, MicOff } from "lucide-react";
import { api, AppApiError } from "../api/client";

interface VoiceControlProps {
  threadId: string | null;
  onSessionEnded?: () => void;
}

export function VoiceControl({ threadId, onSessionEnded }: VoiceControlProps) {
  const [connected, setConnected] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const roomRef = useRef<Room | null>(null);
  const audioContainerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    return () => {
      if (roomRef.current) {
        void roomRef.current.disconnect();
        roomRef.current = null;
      }
    };
  }, []);

  async function handleToggleVoice() {
    if (connected || roomRef.current) {
      await roomRef.current?.disconnect();
      roomRef.current = null;
      setConnected(false);
      setStatusText("Voice session ended.");
      onSessionEnded?.();
      return;
    }

    setError(null);
    setConnecting(true);
    setStatusText("Connecting voice…");
    try {
      const tokenRes = await api.getVoiceToken(threadId);
      const room = new Room();
      roomRef.current = room;

      room.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio && audioContainerRef.current) {
          const el = track.attach();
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

      room.on(RoomEvent.Disconnected, () => {
        roomRef.current = null;
        setConnected(false);
        setStatusText("Voice disconnected.");
        onSessionEnded?.();
      });

      await room.connect(tokenRes.url, tokenRes.token);
      await room.localParticipant.setMicrophoneEnabled(true);
      setConnected(true);
      setStatusText(`Voice active (${tokenRes.room_name})`);
    } catch (err) {
      roomRef.current = null;
      setConnected(false);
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

  return (
    <div style={{ display: "inline-flex", alignItems: "center", gap: "0.45rem" }}>
      <button
        type="button"
        className={`btn btn-sm ${connected ? "btn-danger" : ""}`}
        aria-pressed={connected}
        disabled={connecting}
        onClick={() => void handleToggleVoice()}
      >
        {connected ? (
          <MicOff aria-hidden="true" size={14} />
        ) : (
          <Mic aria-hidden="true" size={14} />
        )}
        <span>
          {connecting ? "Connecting…" : connected ? "End voice" : "Start voice"}
        </span>
      </button>
      {statusText && (
        <span className="hint" aria-live="polite">
          {statusText}
        </span>
      )}
      {error && (
        <span className="hint" role="alert" style={{ color: "var(--danger)" }}>
          {error}
        </span>
      )}
      <div ref={audioContainerRef} hidden />
    </div>
  );
}
