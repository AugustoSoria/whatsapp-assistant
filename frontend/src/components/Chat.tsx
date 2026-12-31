import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUp, RotateCcw, UserRound } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type ChatMessage } from "../lib/api";
import { formatTime } from "../lib/format";
import { linkHandler } from "../lib/router";
import Logo from "./Logo";
import MessageText from "./MessageText";

const SUGGESTIONS = [
  "How much is a cleaning?",
  "Book a check-up next Tuesday morning",
  "¿Atienden los sábados?",
  "Do you take Delta Dental?",
  "Do you treat TMJ?",
  "I want to talk to a person",
];

const MAX_LENGTH = 1000;

interface Pending {
  key: number;
  text: string;
}

export default function Chat() {
  const queryClient = useQueryClient();
  const chat = useQuery({
    queryKey: ["chat"],
    queryFn: api.chat,
    // Faster while the assistant is writing, slower when idle (a person may still reply from the panel).
    refetchInterval: (query) => (query.state.data?.typing ? 800 : 3000),
  });
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<Pending[]>([]);
  const [error, setError] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const send = useMutation({
    mutationFn: (text: string) => api.send(text),
    onMutate: (text) => {
      const item = { key: Date.now(), text };
      setPending((current) => [...current, item]);
      setError(null);
      return item;
    },
    onSuccess: async (_, __, item) => {
      await queryClient.invalidateQueries({ queryKey: ["chat"] });
      setPending((current) => current.filter((p) => p.key !== item.key));
    },
    onError: (err, text, item) => {
      setPending((current) => current.filter((p) => p.key !== item?.key));
      setError(err.message);
      setDraft((current) => current || text);
    },
  });

  const reset = useMutation({
    mutationFn: api.resetChat,
    onSuccess: () => {
      queryClient.setQueryData(["chat"], { messages: [], typing: false, handed_off: false });
      setError(null);
      inputRef.current?.focus();
    },
  });

  const messages: ChatMessage[] = chat.data?.messages ?? [];
  const typing = (chat.data?.typing ?? false) || pending.length > 0;
  const empty = messages.length === 0 && pending.length === 0;

  useLayoutEffect(() => {
    const list = listRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [messages.length, pending.length, typing]);

  useEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 120)}px`;
  }, [draft]);

  function submit(text: string) {
    const clean = text.trim();
    if (!clean || send.isPending) return;
    setDraft("");
    send.mutate(clean.slice(0, MAX_LENGTH));
  }

  return (
    <section
      aria-label="Chat with the Quillwater Dental assistant"
      className="flex h-full min-h-0 flex-col overflow-hidden bg-[#f4f1ea] sm:rounded-3xl sm:border sm:border-stone-300 sm:shadow-xl"
    >
      <header className="flex items-center gap-3 bg-brand-800 px-4 py-3 text-white">
        <Logo className="h-9 w-9 text-brand-600" />
        <div className="min-w-0 flex-1">
          <p className="truncate font-semibold leading-tight">Quillwater Dental</p>
          <p className="truncate text-xs text-brand-100">
            {chat.data?.handed_off ? "Talking with the clinic's team" : "AI assistant · usually replies in seconds"}
          </p>
        </div>
        <button
          type="button"
          onClick={() => reset.mutate()}
          disabled={empty || reset.isPending}
          className="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm text-brand-50 hover:bg-white/10 disabled:opacity-40"
          title="Start a new conversation"
        >
          <RotateCcw className="h-4 w-4" aria-hidden="true" />
          <span>New chat</span>
        </button>
      </header>

      <div ref={listRef} className="min-h-0 flex-1 space-y-2 overflow-y-auto overscroll-contain px-3 py-4 sm:px-4" aria-live="polite">
        {empty && (
          <div className="mx-auto max-w-sm rounded-xl bg-white/80 px-4 py-3 text-center text-sm text-stone-600 shadow-sm">
            Ask about prices, hours or insurance, book an appointment, or ask for a person. English or Spanish.
          </div>
        )}
        {messages.map((m) => (
          <Bubble key={m.id} message={m} />
        ))}
        {pending.map((p) => (
          <Bubble key={`pending-${p.key}`} message={{ id: -1, role: "user", text: p.text, sent_at: "" }} sending />
        ))}
        {typing && !chat.data?.handed_off && <TypingIndicator />}
      </div>

      {chat.data?.handed_off && (
        <p className="border-t border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900">
          The assistant handed this chat to the clinic's team. In this demo, you can answer as the team from the{" "}
          <a href="/panel" onClick={linkHandler("/panel")} className="font-semibold underline">
            staff panel
          </a>
          .
        </p>
      )}

      <div className="border-t border-stone-200 bg-white px-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-2">
        <div className="-mx-3 mb-2 flex gap-2 overflow-x-auto px-3 pb-1" role="list" aria-label="Suggested messages">
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              type="button"
              role="listitem"
              onClick={() => submit(s)}
              disabled={send.isPending}
              className="shrink-0 rounded-full border border-brand-200 bg-brand-50 px-3 py-1.5 text-sm text-brand-800 hover:bg-brand-100 disabled:opacity-50"
            >
              {s}
            </button>
          ))}
        </div>
        {error && (
          <p role="alert" className="mb-2 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-800">
            {error}
          </p>
        )}
        <form
          onSubmit={(event) => {
            event.preventDefault();
            submit(draft);
          }}
          className="flex items-end gap-2"
        >
          <label htmlFor="chat-input" className="sr-only">
            Message
          </label>
          <textarea
            id="chat-input"
            ref={inputRef}
            rows={1}
            value={draft}
            maxLength={MAX_LENGTH}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                submit(draft);
              }
            }}
            placeholder="Type a message"
            className="min-h-11 flex-1 resize-none rounded-2xl border border-stone-300 bg-stone-50 px-4 py-2.5 text-[16px] leading-6 outline-none focus:border-brand-600 focus:bg-white"
          />
          <button
            type="submit"
            disabled={!draft.trim() || send.isPending}
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-brand-700 text-white hover:bg-brand-800 disabled:bg-stone-300"
            aria-label="Send"
          >
            <ArrowUp className="h-5 w-5" aria-hidden="true" />
          </button>
        </form>
      </div>
    </section>
  );
}

function Bubble({ message, sending = false }: { message: ChatMessage; sending?: boolean }) {
  const mine = message.role === "user";
  const staff = message.role === "staff";
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div
        className={`max-w-[85%] rounded-2xl px-3.5 py-2 text-[15px] leading-snug shadow-sm ${
          mine ? "rounded-br-md bg-brand-100 text-stone-900" : "rounded-bl-md bg-white text-stone-900"
        } ${sending ? "opacity-70" : ""}`}
      >
        {staff && (
          <p className="mb-0.5 flex items-center gap-1 text-xs font-semibold text-amber-700">
            <UserRound className="h-3.5 w-3.5" aria-hidden="true" /> Clinic team
          </p>
        )}
        <MessageText text={message.text} />
        <p className="mt-1 text-right text-[11px] text-stone-400">
          {sending ? "Sending…" : message.sent_at ? formatTime(message.sent_at) : ""}
        </p>
      </div>
    </div>
  );
}

function TypingIndicator() {
  return (
    <div className="flex justify-start" aria-label="The assistant is typing">
      <div className="flex gap-1 rounded-2xl rounded-bl-md bg-white px-4 py-3 shadow-sm">
        {[0, 1, 2].map((i) => (
          <span key={i} className="typing-dot h-2 w-2 rounded-full bg-stone-500" />
        ))}
      </div>
    </div>
  );
}
