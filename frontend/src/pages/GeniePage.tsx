import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { streamChat, type ChatEvent } from "../sse";
import type { Cart, ChatCard, ChatContext, ChatMessage, ChatRequest, Meta, TraceEntry, Usage, User } from "../types";
import { allergensInWords, dietInWords } from "../words";
import CardView from "../components/Cards";
import ToolTrace from "../components/ToolTrace";
import CartPanel from "../components/CartPanel";
import ContextBar from "../components/ContextBar";
import { useRecorder, useSpeech } from "../hooks/useVoice";

const SAFE_SUGGESTIONS = ["Which restaurants are open?", "What can you do?"];
const RETRY_AFTER_SECONDS = [1, 4]; // a broken connection is usually back within seconds

// What Genie keeps to for this user. A non-vegetarian without allergies sees every dish.
function rulesInWords(profile: User["profile"]) {
  const diet = dietInWords(profile?.diet);
  const unlisted = profile?.unverifiable_allergens ?? []; // no menu lists fish or sesame, so nothing is promised about them
  const avoid = allergensInWords((profile?.allergens ?? []).filter((a) => !unlisted.includes(a)));
  const only = diet || avoid ? `I only suggest ${diet ? `${diet} ` : ""}dishes${avoid ? ` without ${avoid}` : ""}, and I` : "I";
  const names = unlisted.length ? ` The menus don't list ${allergensInWords(unlisted)}, so for that I can check only the names of dishes.` : "";
  return `${only} always ask before ordering.${names}`;
}

let idCounter = 0;
const newId = () => `m${Date.now()}_${idCounter++}`;
const newMessageId = () => `${newId()}_${Math.random().toString(36).slice(2)}`;

// "Yes" and "No" are sent as actions tied to the question; other choices are sent as text.
function QuickReplies({ replies, onSend }: { replies: string[]; onSend: (text: string, action?: "confirm" | "decline") => void }) {
  const actions: Record<string, "confirm" | "decline"> = { Yes: "confirm", No: "decline" };
  return (
    <div className="mt-3 flex flex-wrap gap-2">
      {replies.map((reply) => (
        <button
          key={reply}
          onClick={() => (actions[reply] ? onSend("", actions[reply]) : onSend(reply))}
          className={`rounded-lg px-4 py-1.5 text-sm font-semibold ${
            reply === "Yes" ? "bg-brand-600 text-white hover:bg-brand-700" : "border border-stone-300 bg-white text-stone-700 hover:bg-stone-50"
          }`}
        >
          {reply}
        </button>
      ))}
    </div>
  );
}

export default function GeniePage({ user, meta }: { user: User; meta: Meta | null }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [questionId, setQuestionId] = useState(""); // the question on the screen that waits for an answer
  const [conversations, setConversations] = useState<{ id: string; title: string }[]>([]);
  const [cart, setCart] = useState<Cart | null>(null);
  const [context, setContext] = useState<ChatContext | null>(null);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [cartOpen, setCartOpen] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const speech = useSpeech();
  const recorder = useRecorder(useCallback((text: string) => setInput(text), []));

  const refreshConversations = () => api.conversations().then(setConversations).catch(() => undefined);

  useEffect(() => {
    api.cart().then(setCart).catch(() => undefined);
    refreshConversations();
  }, []);

  // The server checks each sentence first, so a vegetarian is not offered "Chicken biryani for two".
  useEffect(() => {
    api.suggestions().then(setSuggestions).catch(() => setSuggestions(SAFE_SUGGESTIONS));
  }, [user]);

  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  }, [messages]);

  const patchLast = (fn: (m: ChatMessage) => ChatMessage) =>
    setMessages((prev) => (prev.length ? [...prev.slice(0, -1), fn(prev[prev.length - 1])] : prev));

  const send = (text: string, action?: "confirm" | "decline") => {
    const message = text.trim();
    if (busy || (!message && !action)) return;
    setInput("");
    const shown = message || (action === "confirm" ? "Yes, go ahead." : "No.");
    setMessages((prev) => [
      ...prev.map((m) => ({ ...m, pending: null, unsent: undefined })),
      { id: newId(), role: "user", text: shown, cards: [], trace: [] },
      { id: newId(), role: "assistant", text: "", cards: [], trace: [], streaming: true, status: "Thinking" },
    ]);
    deliver({ message, action: action ?? null, conversation_id: conversationId, pending_id: questionId, client_message_id: newMessageId() });
  };

  // If the connection breaks, the same message goes out again with the same id. The server does it only once, so a second "yes" can't buy twice.
  const deliver = async (request: ChatRequest) => {
    setBusy(true);
    let finalText = "";
    const onEvent = (event: ChatEvent) => {
      switch (event.type) {
        case "status":
          patchLast((m) => ({ ...m, status: String(event.text) }));
          break;
        case "tool_call":
          patchLast((m) => ({ ...m, status: `Calling ${String(event.tool)}` }));
          break;
        case "tool_result":
          patchLast((m) => ({ ...m, trace: [...m.trace, event as unknown as TraceEntry] }));
          break;
        case "cart":
          setCart(event.cart as Cart);
          break;
        case "cart_cleared":
          api.cart().then(setCart).catch(() => undefined);
          break;
        case "delta":
          patchLast((m) => ({ ...m, status: undefined, text: m.text + String(event.text) }));
          break;
        case "message":
          finalText = String(event.text);
          patchLast((m) => ({ ...m, text: finalText, cards: (event.cards as ChatCard[]) ?? [] }));
          break;
        case "done":
          setConversationId(String(event.conversation_id));
          setQuestionId((event.pending_id as string) ?? "");
          setContext(event.context as ChatContext);
          patchLast((m) => ({
            ...m,
            streaming: false,
            status: undefined,
            usage: event.usage as Usage,
            pending: (event.pending as string) ?? null,
            quickReplies: (event.quick_replies as string[]) ?? [],
          }));
          break;
        case "error":
          patchLast((m) => ({ ...m, streaming: false, status: undefined, text: `⚠ ${String(event.message)}` }));
          break;
      }
    };
    let answered = false;
    for (const wait of [0, ...RETRY_AFTER_SECONDS]) {
      if (wait) {
        patchLast((m) => ({ ...m, text: "", cards: [], trace: [], status: "The connection broke. Asking again" }));
        await new Promise((resolve) => setTimeout(resolve, wait * 1000));
      }
      answered = await streamChat(request, onEvent).catch(() => false);
      if (answered) break;
    }
    if (!answered) {
      const lost = "⚠ I can't reach the server, so I don't know yet whether your message arrived. Try again: it is never done twice.";
      patchLast((m) => ({ ...m, text: lost, cards: [], trace: [], unsent: request }));
      finalText = "";
    }
    setBusy(false);
    patchLast((m) => ({ ...m, streaming: false, status: undefined }));
    speech.speak(finalText);
    refreshConversations();
    api.cart().then(setCart).catch(() => undefined);
  };

  const tryAgain = (request: ChatRequest) => {
    patchLast((m) => ({ ...m, text: "", unsent: undefined, streaming: true, status: "Trying again" }));
    deliver(request);
  };

  const openConversation = async (id: string) => {
    const data = await api.conversation(id);
    setConversationId(id);
    setQuestionId(data.pending_id ?? "");
    setContext(data.context);
    setMessages(
      data.messages.map((m, i) => {
        const last = i === data.messages.length - 1;
        return {
          id: newId(),
          role: m.role,
          text: m.text,
          cards: (m.cards as ChatCard[]) ?? [],
          trace: (m.trace as TraceEntry[]) ?? [],
          usage: m.usage as Usage | null,
          pending: last ? data.pending : null,
          quickReplies: last ? data.quick_replies : [],
        };
      }),
    );
  };

  const newChat = () => {
    setConversationId(null);
    setQuestionId("");
    setContext(null);
    setMessages([]);
  };

  const lastAssistant = [...messages].reverse().find((m) => m.role === "assistant");

  return (
    <div className="mx-auto grid h-full max-w-7xl grid-cols-1 lg:grid-cols-[220px_1fr_320px]">
      {/* Conversations */}
      <aside className="hidden border-r border-stone-200 lg:flex lg:flex-col">
        <div className="p-3">
          <button onClick={newChat} disabled={busy} className="w-full rounded-lg border border-stone-300 bg-white py-2 text-sm font-medium hover:bg-stone-50 disabled:opacity-40">
            + New chat
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3 scrollbar-thin">
          {conversations.map((c) => (
            <button
              key={c.id}
              onClick={() => openConversation(c.id)}
              disabled={busy}
              className={`mb-1 block w-full truncate rounded-lg px-3 py-2 text-left text-sm ${
                c.id === conversationId ? "bg-brand-50 text-brand-700" : "text-stone-600 hover:bg-stone-100"
              }`}
            >
              {c.title}
            </button>
          ))}
        </div>
      </aside>

      {/* Chat */}
      <section className="flex min-h-0 flex-col">
        <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto px-4 py-6 scrollbar-thin">
          {messages.length === 0 && (
            <div className="mx-auto max-w-xl pt-6 text-center">
              <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-brand-100 text-3xl">🧞</div>
              <h1 className="text-2xl font-semibold">Hi {user.display_name || "there"}, what are you craving?</h1>
              <p className="mt-2 text-sm text-stone-500">
                Ordering in {user.profile?.city}. {rulesInWords(user.profile)}
              </p>
              <div className="mt-6 flex flex-wrap justify-center gap-2">
                {suggestions.map((s) => (
                  <button key={s} onClick={() => send(s)} className="rounded-full border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-700 hover:border-brand-300 hover:bg-brand-50">
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          <div className="mx-auto max-w-3xl space-y-5">
            {messages.map((m) => (
              <div key={m.id} className={m.role === "user" ? "flex justify-end" : "flex justify-start"}>
                {m.role === "user" ? (
                  <div className="max-w-[85%] rounded-2xl rounded-br-md bg-brand-600 px-4 py-2.5 text-sm text-white">{m.text}</div>
                ) : (
                  <div className="w-full max-w-[95%]">
                    <div className="flex items-start gap-2">
                      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-brand-100 text-sm">🧞</div>
                      <div className="min-w-0 flex-1">
                        {m.status && !m.text && (
                          <div className="flex items-center gap-2 py-1 text-sm text-stone-500">
                            <span className="flex gap-0.5">
                              <span className="typing-dot h-1.5 w-1.5 rounded-full bg-stone-400" />
                              <span className="typing-dot h-1.5 w-1.5 rounded-full bg-stone-400" />
                              <span className="typing-dot h-1.5 w-1.5 rounded-full bg-stone-400" />
                            </span>
                            {m.status}…
                          </div>
                        )}
                        {m.text && <div className="whitespace-pre-wrap text-[15px] leading-relaxed text-stone-800">{m.text}</div>}
                        {m.cards.length > 0 && (
                          <div className="mt-3 space-y-3">
                            {m.cards.map((card, i) => (
                              <CardView key={i} card={card} active={m === lastAssistant && !busy && !!m.pending} onSend={send} />
                            ))}
                          </div>
                        )}
                        {m === lastAssistant && !busy && !!m.quickReplies?.length && (
                          <QuickReplies replies={m.quickReplies} onSend={send} />
                        )}
                        {m.unsent && !busy && (
                          <button
                            onClick={() => m.unsent && tryAgain(m.unsent)}
                            className="mt-3 rounded-lg bg-brand-600 px-4 py-1.5 text-sm font-semibold text-white hover:bg-brand-700"
                          >
                            Try again
                          </button>
                        )}
                        <ToolTrace trace={m.trace} usage={m.usage} live={m.streaming && m.trace.length > 0} />
                      </div>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>

        {/* Composer */}
        <div className="border-t border-stone-200 bg-white px-4 py-3">
          <div className="mx-auto max-w-3xl">
            <ContextBar context={context} user={user} cart={cart} />
            {(recorder.error || recorder.transcribing) && (
              <div className={`mb-2 text-xs ${recorder.error ? "text-red-600" : "text-stone-500"}`}>
                {recorder.error ?? "Transcribing… you can edit the text before sending."}
              </div>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                send(input);
              }}
              className="flex items-end gap-2"
            >
              {recorder.supported && (
                <button
                  type="button"
                  aria-label={recorder.recording ? "Stop recording" : "Hold to talk"}
                  title={meta?.voice_enabled === false ? "Voice needs GROQ_API_KEY on the server" : "Hold to talk (or click to start/stop)"}
                  onPointerDown={() => !recorder.recording && recorder.start()}
                  onPointerUp={() => recorder.recording && recorder.stop()}
                  onKeyDown={(e) => e.key === " " && (recorder.recording ? recorder.stop() : recorder.start())}
                  className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border text-lg transition ${
                    recorder.recording ? "border-red-400 bg-red-50 text-red-600" : "border-stone-300 bg-white hover:bg-stone-50"
                  }`}
                >
                  {recorder.recording ? "●" : "🎤"}
                </button>
              )}
              <textarea
                rows={1}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    send(input);
                  }
                }}
                aria-label="Message to Genie"
                placeholder={recorder.recording ? "Listening…" : "What would you like to eat?"}
                className="field-sizing-content max-h-36 min-h-11 min-w-0 flex-1 resize-none rounded-xl border border-stone-300 px-3 py-2.5 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-100"
              />
              <button
                disabled={busy || !input.trim()}
                className="h-11 shrink-0 rounded-xl bg-brand-600 px-4 text-sm font-semibold text-white hover:bg-brand-700 disabled:opacity-40"
              >
                Send
              </button>
            </form>
            <div className="mt-2 flex items-center justify-between text-xs text-stone-500">
              <label className="flex items-center gap-1.5">
                {speech.supported && (
                  <>
                    <input type="checkbox" checked={speech.enabled} onChange={(e) => speech.setEnabled(e.target.checked)} />
                    Read replies aloud
                  </>
                )}
              </label>
              <div className="flex gap-4 font-medium text-brand-700 lg:hidden">
                {messages.length > 0 && (
                  <button onClick={newChat} disabled={busy} className="disabled:opacity-40">
                    New chat
                  </button>
                )}
                <button onClick={() => setCartOpen(true)}>Cart ({cart?.item_count ?? 0})</button>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Cart */}
      <div className="hidden border-l border-stone-200 bg-stone-50 lg:block">
        <CartPanel cart={cart} onCart={setCart} busy={busy} onCheckout={() => send("checkout")} />
      </div>
      {cartOpen && (
        <div className="fixed inset-0 z-30 flex justify-end bg-black/30 lg:hidden" onClick={() => setCartOpen(false)}>
          <div className="h-full w-80 max-w-full bg-stone-50" onClick={(e) => e.stopPropagation()}>
            <CartPanel
              cart={cart}
              onCart={setCart}
              busy={busy}
              onCheckout={() => {
                setCartOpen(false);
                send("checkout");
              }}
            />
          </div>
        </div>
      )}
    </div>
  );
}
