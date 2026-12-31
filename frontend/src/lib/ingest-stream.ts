import type { IngestResponse } from "./types";

const API_BASE = "/api/recall";

export type IngestStage = "fetching" | "extracting" | "embedding" | "judging";

export interface IngestStreamPayload {
  githubUrl?: string;
  rawText?: string;
  kind?: "call_note" | "slack" | "email";
  title?: string;
  author?: string;
  date?: string;
}

export interface IngestStreamOptions {
  onStage?: (stage: IngestStage, message: string) => void;
  signal?: AbortSignal;
}

const INGEST_STAGES = new Set<string>([
  "fetching",
  "extracting",
  "embedding",
  "judging",
]);

function parseSseFrame(rawFrame: string): { event: string; data: string } | null {
  let event = "message";
  const dataLines: string[] = [];

  for (const line of rawFrame.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    const colonIndex = line.indexOf(":");
    const field = colonIndex === -1 ? line : line.slice(0, colonIndex);
    let value = colonIndex === -1 ? "" : line.slice(colonIndex + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") {
      event = value;
    } else if (field === "data") {
      dataLines.push(value);
    }
  }

  if (dataLines.length === 0) return null;
  return { event, data: dataLines.join("\n") };
}

function handleSseFrame(
  rawFrame: string,
  onStage?: (stage: IngestStage, message: string) => void
): IngestResponse | null {
  const frame = parseSseFrame(rawFrame);
  if (!frame) return null;

  if (INGEST_STAGES.has(frame.event)) {
    const parsed = JSON.parse(frame.data) as { stage?: string; message?: string };
    const message = typeof parsed.message === "string" ? parsed.message : "";
    onStage?.(frame.event as IngestStage, message);
    return null;
  }

  if (frame.event === "done") {
    return JSON.parse(frame.data) as IngestResponse;
  }

  if (frame.event === "error") {
    const parsed = JSON.parse(frame.data) as { status?: number; detail?: string };
    const detail =
      typeof parsed.detail === "string" && parsed.detail.trim()
        ? parsed.detail
        : "could not extract facts";
    throw new Error(detail);
  }

  return null;
}

export async function ingestSourceStream(
  cardId: string,
  payload: IngestStreamPayload,
  options: IngestStreamOptions = {}
): Promise<IngestResponse> {
  const response = await fetch(
    `${API_BASE}/cards/${encodeURIComponent(cardId)}/ingest/stream`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      body: JSON.stringify(payload),
      signal: options.signal,
    }
  );

  if (!response.ok) {
    let message = `request failed (${response.status})`;
    try {
      const errorPayload = (await response.json()) as { detail?: string };
      if (typeof errorPayload.detail === "string" && errorPayload.detail.trim()) {
        message = errorPayload.detail;
      }
    } catch {
      // Keep status fallback message when body is not JSON.
    }
    throw new Error(message);
  }

  if (!response.body) {
    throw new Error("stream ended before ingest finished");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const holdCR = buffer.endsWith("\r");
      const ready = holdCR ? buffer.slice(0, -1) : buffer;
      const normalized = ready.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
      const frames = normalized.split("\n\n");
      buffer = (frames.pop() ?? "") + (holdCR ? "\r" : "");

      for (const rawFrame of frames) {
        const result = handleSseFrame(rawFrame, options.onStage);
        if (result !== null) {
          return result;
        }
      }
    }

    buffer += decoder.decode();
    if (buffer.trim()) {
      const normalized = buffer.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
      for (const rawFrame of normalized.split("\n\n")) {
        if (!rawFrame.trim()) continue;
        const result = handleSseFrame(rawFrame, options.onStage);
        if (result !== null) {
          return result;
        }
      }
    }
  } finally {
    reader.releaseLock();
  }

  throw new Error("stream ended before ingest finished");
}
