// Reads a Server-Sent Events stream from a POST request (EventSource only supports GET).
import type { ChatRequest } from "./types";

export type ChatEvent = { type: string; [key: string]: unknown };

// False: the connection ended before the answer was complete, so nobody knows yet what became of the message.
export async function streamChat(body: ChatRequest, onEvent: (event: ChatEvent) => void): Promise<boolean> {
  const response = await fetch("/api/chat/stream", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  if (response.status >= 500 || !response.body) return false;
  if (!response.ok) {
    const err = await response.json().catch(() => ({}));
    onEvent({ type: "error", message: err?.error?.message ?? `Request failed (${response.status})` });
    return true;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let complete = false;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return complete;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const raw = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const data = raw
        .split("\n")
        .filter((line) => line.startsWith("data: "))
        .map((line) => line.slice(6))
        .join("\n");
      if (data) {
        try {
          const event: ChatEvent = JSON.parse(data);
          complete ||= event.type === "done" || event.type === "error";
          onEvent(event);
        } catch {
          /* ignore malformed event */
        }
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
}
