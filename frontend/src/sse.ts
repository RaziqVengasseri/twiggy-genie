// Reads a Server-Sent Events stream from a POST request (EventSource only supports GET).
export type ChatEvent = { type: string; [key: string]: unknown };

export async function streamChat(
  body: { message: string; conversation_id?: string | null; action?: "confirm" | "decline" | null; pending_id?: string | null },
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch("/api/chat/stream", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) {
    const err = await response.json().catch(() => ({}));
    onEvent({ type: "error", message: err?.error?.message ?? `Request failed (${response.status})` });
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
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
          onEvent(JSON.parse(data));
        } catch {
          /* ignore malformed event */
        }
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
}
