import { AppApiError, getStoredToken } from "./client";
import type { ApiErrorPayload } from "../types/api";

export interface SseFrame {
  id?: string;
  event: string;
  data: unknown;
}

/**
 * Incrementally parse Server-Sent Events frames from a streaming text buffer.
 * Returns parsed complete frames and any trailing incomplete chunk.
 */
export function parseSseFrames(buffer: string): { frames: SseFrame[]; remainder: string } {
  const normalized = buffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const remainder = blocks.pop() ?? "";
  const frames: SseFrame[] = [];

  for (const block of blocks) {
    if (!block.trim()) continue;
    let id: string | undefined;
    let event = "message";
    const dataLines: string[] = [];

    for (const line of block.split("\n")) {
      if (line.startsWith(":")) continue;
      if (line.startsWith("id:")) {
        id = line.slice(3).trim();
      } else if (line.startsWith("event:")) {
        event = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) continue;
    const rawData = dataLines.join("\n");
    let parsed: unknown = rawData;
    try {
      parsed = JSON.parse(rawData);
    } catch {
      parsed = rawData;
    }
    frames.push({ id, event, data: parsed });
  }

  return { frames, remainder };
}

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

export async function streamThreadTurn(
  threadId: string,
  body: { message: string; turn_id?: string },
  options: {
    onFrame: (frame: SseFrame) => void;
    signal?: AbortSignal;
  },
): Promise<void> {
  const token = getStoredToken();
  const headers = new Headers({
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  });
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(
    `${API_BASE}/api/chat/threads/${encodeURIComponent(threadId)}/turns`,
    {
      method: "POST",
      headers,
      body: JSON.stringify({ ...body, stream: true }),
      signal: options.signal,
    },
  );

  if (!res.ok) {
    let payload: ApiErrorPayload | null = null;
    try {
      payload = (await res.json()) as ApiErrorPayload;
    } catch {
      payload = null;
    }
    const err = payload?.error;
    throw new AppApiError(
      err?.code ?? "STREAM_FAILED",
      err?.message ?? `Stream request failed (${res.status}).`,
      res.status,
      Boolean(err?.retryable),
      err?.details ?? {},
    );
  }

  if (!res.body) {
    throw new AppApiError("STREAM_UNSUPPORTED", "Streaming response body missing.", 500);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const { frames, remainder } = parseSseFrames(buffer);
      buffer = remainder;
      for (const frame of frames) {
        options.onFrame(frame);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      const { frames } = parseSseFrames(`${buffer}\n\n`);
      for (const frame of frames) {
        options.onFrame(frame);
      }
    }
  } finally {
    reader.releaseLock();
  }
}

export async function streamOrderEvents(
  orderId: string,
  options: {
    afterSequence?: number;
    pollIntervalMs?: number;
    once?: boolean;
    onFrame: (frame: SseFrame) => void;
    signal?: AbortSignal;
  },
): Promise<void> {
  const token = getStoredToken();
  const headers = new Headers({
    Accept: "text/event-stream",
  });
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (options.afterSequence && options.afterSequence > 0) {
    headers.set("Last-Event-ID", String(options.afterSequence));
  }

  const params = new URLSearchParams();
  if (options.pollIntervalMs && options.pollIntervalMs > 0) {
    params.set("poll_interval_ms", String(options.pollIntervalMs));
  }
  if (options.once) {
    params.set("once", "true");
  }
  const qs = params.toString();
  const url = `${API_BASE}/api/orders/${encodeURIComponent(orderId)}/events${qs ? `?${qs}` : ""}`;

  const res = await fetch(url, {
    method: "GET",
    headers,
    signal: options.signal,
  });

  if (!res.ok) {
    let payload: ApiErrorPayload | null = null;
    try {
      payload = (await res.json()) as ApiErrorPayload;
    } catch {
      payload = null;
    }
    const err = payload?.error;
    throw new AppApiError(
      err?.code ?? "ORDER_STREAM_FAILED",
      err?.message ?? `Order stream request failed (${res.status}).`,
      res.status,
      Boolean(err?.retryable),
      err?.details ?? {},
    );
  }

  if (!res.body) {
    throw new AppApiError("STREAM_UNSUPPORTED", "Streaming response body missing.", 500);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const { frames, remainder } = parseSseFrames(buffer);
      buffer = remainder;
      for (const frame of frames) {
        options.onFrame(frame);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      const { frames } = parseSseFrames(`${buffer}\n\n`);
      for (const frame of frames) {
        options.onFrame(frame);
      }
    }
  } finally {
    reader.releaseLock();
  }
}
