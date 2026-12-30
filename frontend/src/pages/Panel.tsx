import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Bot,
  CalendarDays,
  ContactRound,
  Hand,
  Lock,
  LogOut,
  MessagesSquare,
  Send,
  ShieldCheck,
} from "lucide-react";
import { useState } from "react";
import Logo from "../components/Logo";
import MessageText from "../components/MessageText";
import { api, type AppointmentRow, type ConversationSummary, type PanelMessage } from "../lib/api";
import { clinicDayKey, formatDay, formatRelative, formatTime } from "../lib/format";
import { linkHandler } from "../lib/router";

type Tab = "conversations" | "handovers" | "appointments" | "contacts";
const POLL_MS = 4000;

export default function Panel() {
  const queryClient = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const conversations = useQuery({ queryKey: ["conversations"], queryFn: api.conversations, refetchInterval: POLL_MS });
  const [tab, setTab] = useState<Tab>("conversations");
  const [selected, setSelected] = useState<number | null>(null);
  const [loginOpen, setLoginOpen] = useState(false);

  const logout = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      setSelected(null);
      queryClient.invalidateQueries();
    },
  });

  const handovers = (conversations.data ?? []).filter((c) => c.status === "human");
  const tabs: { id: Tab; label: string; icon: typeof Bot; count?: number }[] = [
    { id: "conversations", label: "Conversations", icon: MessagesSquare },
    { id: "handovers", label: "Handovers", icon: Hand, count: handovers.length },
    { id: "appointments", label: "Appointments", icon: CalendarDays },
    { id: "contacts", label: "Contacts", icon: ContactRound },
  ];

  return (
    <div className="flex min-h-dvh flex-col">
      <header className="border-b border-stone-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-3">
          <a href="/" onClick={linkHandler("/")} className="flex min-w-0 flex-1 items-center gap-3">
            <Logo className="h-8 w-8 shrink-0 text-brand-800" />
            <div className="min-w-0">
              <p className="truncate font-semibold leading-tight text-stone-900">Staff panel</p>
              <p className="truncate text-xs text-stone-500">Quillwater Dental · fictional clinic</p>
            </div>
          </a>
          {me.data?.admin ? (
            <button
              type="button"
              onClick={() => logout.mutate()}
              className="flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-sm hover:bg-stone-50"
            >
              <LogOut className="h-4 w-4" aria-hidden="true" /> Log out
            </button>
          ) : (
            me.data?.login_available && (
              <button
                type="button"
                onClick={() => setLoginOpen(true)}
                className="flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-sm hover:bg-stone-50"
              >
                <Lock className="h-4 w-4" aria-hidden="true" /> Admin login
              </button>
            )
          )}
        </div>
      </header>

      <div className="mx-auto w-full max-w-6xl flex-1 px-4 py-4">
        <ViewerNotice admin={me.data?.admin ?? false} />

        <nav className="mt-4 flex gap-1 overflow-x-auto border-b border-stone-200" aria-label="Panel sections">
          {tabs.map(({ id, label, icon: Icon, count }) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setTab(id);
                setSelected(null);
              }}
              aria-current={tab === id ? "page" : undefined}
              className={`-mb-px flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-medium ${
                tab === id ? "border-brand-700 text-brand-800" : "border-transparent text-stone-500 hover:text-stone-800"
              }`}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              {label}
              {!!count && <span className="rounded-full bg-amber-100 px-1.5 text-xs text-amber-800">{count}</span>}
            </button>
          ))}
        </nav>

        <div className="mt-4">
          {(tab === "conversations" || tab === "handovers") && (
            <Conversations
              items={tab === "handovers" ? handovers : (conversations.data ?? [])}
              loading={conversations.isLoading}
              error={conversations.error?.message}
              selected={selected}
              onSelect={setSelected}
              emptyText={tab === "handovers" ? "No conversation is waiting for the team." : "No conversations yet."}
            />
          )}
          {tab === "appointments" && <Appointments />}
          {tab === "contacts" && <Contacts />}
        </div>
      </div>

      {loginOpen && <LoginDialog onClose={() => setLoginOpen(false)} />}
    </div>
  );
}

function ViewerNotice({ admin }: { admin: boolean }) {
  if (admin) {
    return (
      <p className="flex items-start gap-2 rounded-xl border border-brand-200 bg-brand-50 px-4 py-3 text-sm text-brand-900">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        Admin view: every conversation, including real WhatsApp ones.
      </p>
    );
  }
  return (
    <p className="rounded-xl border border-stone-200 bg-white px-4 py-3 text-sm text-stone-600">
      <strong className="text-stone-800">Demo view.</strong> You see fictional data plus your own chat from this
      browser, marked <em>You</em>. Try it: ask the assistant for a person, then reply here as the clinic's team. Real
      WhatsApp conversations are only visible after the admin login.
    </p>
  );
}

// --- Conversations ----------------------------------------------------------------------------

function Conversations(props: {
  items: ConversationSummary[];
  loading: boolean;
  error?: string;
  selected: number | null;
  onSelect: (id: number | null) => void;
  emptyText: string;
}) {
  const current = props.items.find((c) => c.id === props.selected) ?? null;
  if (props.error) return <ErrorBox text={props.error} />;
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-[320px_minmax(0,1fr)]">
      <ul
        className={`space-y-2 ${current ? "hidden md:block" : ""}`}
        aria-label="Conversations"
        aria-busy={props.loading}
      >
        {props.loading && <li className="text-sm text-stone-500">Loading…</li>}
        {!props.loading && props.items.length === 0 && <li className="text-sm text-stone-500">{props.emptyText}</li>}
        {props.items.map((c) => (
          <li key={c.id}>
            <button
              type="button"
              onClick={() => props.onSelect(c.id)}
              aria-current={c.id === props.selected ? "true" : undefined}
              className={`w-full rounded-xl border px-3 py-2.5 text-left ${
                c.id === props.selected ? "border-brand-600 bg-brand-50" : "border-stone-200 bg-white hover:border-stone-300"
              }`}
            >
              <div className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate font-medium text-stone-900">{c.name}</span>
                <span className="shrink-0 text-xs text-stone-400">{formatRelative(c.last_activity_at)}</span>
              </div>
              <p className="mt-0.5 truncate text-sm text-stone-500">{c.last_message ?? "—"}</p>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                <ChannelBadge channel={c.channel} />
                {c.status === "human" && <Badge tone="amber">Waiting for the team</Badge>}
              </div>
            </button>
          </li>
        ))}
      </ul>
      {current ? (
        <ConversationDetail conversation={current} onBack={() => props.onSelect(null)} />
      ) : (
        <div className="hidden items-center justify-center rounded-xl border border-dashed border-stone-300 p-10 text-sm text-stone-500 md:flex">
          Select a conversation
        </div>
      )}
    </div>
  );
}

function ConversationDetail({ conversation, onBack }: { conversation: ConversationSummary; onBack: () => void }) {
  const queryClient = useQueryClient();
  const messages = useQuery({
    queryKey: ["messages", conversation.id],
    queryFn: () => api.messages(conversation.id),
    refetchInterval: POLL_MS,
  });
  const [draft, setDraft] = useState("");
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["messages", conversation.id] });
    queryClient.invalidateQueries({ queryKey: ["conversations"] });
  };
  const reply = useMutation({
    mutationFn: (text: string) => api.reply(conversation.id, text),
    onSuccess: () => {
      setDraft("");
      refresh();
    },
  });
  const reactivate = useMutation({ mutationFn: () => api.reactivate(conversation.id), onSuccess: refresh });

  return (
    <section className="flex min-h-[60vh] flex-col rounded-xl border border-stone-200 bg-white" aria-label={conversation.name}>
      <header className="flex flex-wrap items-center gap-2 border-b border-stone-200 px-4 py-3">
        <button type="button" onClick={onBack} className="rounded-lg p-1 hover:bg-stone-100 md:hidden" aria-label="Back">
          <ArrowLeft className="h-5 w-5" />
        </button>
        <div className="min-w-0 flex-1">
          <p className="truncate font-semibold text-stone-900">{conversation.name}</p>
          <p className="truncate text-xs text-stone-500">
            {conversation.phone ?? (conversation.channel === "web" ? "Web demo" : "")}
            {conversation.handoff_reason && ` · ${conversation.handoff_reason}`}
          </p>
        </div>
        {conversation.status === "human" ? (
          conversation.can_act && (
            <button
              type="button"
              onClick={() => reactivate.mutate()}
              disabled={reactivate.isPending}
              className="flex items-center gap-1.5 rounded-lg bg-brand-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-800 disabled:opacity-50"
            >
              <Bot className="h-4 w-4" aria-hidden="true" /> Resume assistant
            </button>
          )
        ) : (
          <Badge tone="brand">Assistant answering</Badge>
        )}
      </header>

      <ol className="flex-1 space-y-2 overflow-y-auto bg-stone-50 px-4 py-4">
        {messages.isLoading && <li className="text-sm text-stone-500">Loading…</li>}
        {messages.error && <ErrorBox text={messages.error.message} />}
        {messages.data?.map((m) => <PanelBubble key={m.id} message={m} />)}
      </ol>

      {(reply.error || reactivate.error) && (
        <p role="alert" className="mx-4 mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-800">
          {(reply.error ?? reactivate.error)?.message}
        </p>
      )}

      {conversation.can_act ? (
        <form
          className="flex items-end gap-2 border-t border-stone-200 p-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (draft.trim()) reply.mutate(draft.trim());
          }}
        >
          <label htmlFor="staff-reply" className="sr-only">
            Reply as the clinic's team
          </label>
          <textarea
            id="staff-reply"
            rows={2}
            maxLength={2000}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder={
              conversation.status === "human"
                ? "Reply as the clinic's team"
                : "Reply as the clinic's team (the assistant will stop answering)"
            }
            className="flex-1 resize-none rounded-xl border border-stone-300 px-3 py-2 text-[16px] outline-none focus:border-brand-600"
          />
          <button
            type="submit"
            disabled={!draft.trim() || reply.isPending}
            className="flex h-10 items-center gap-1.5 rounded-xl bg-brand-700 px-4 text-sm font-medium text-white hover:bg-brand-800 disabled:bg-stone-300"
          >
            <Send className="h-4 w-4" aria-hidden="true" /> Send
          </button>
        </form>
      ) : (
        <p className="border-t border-stone-200 px-4 py-3 text-sm text-stone-500">
          Fictional conversation: read-only, so it stays the same for every visitor.
        </p>
      )}
    </section>
  );
}

function PanelBubble({ message }: { message: PanelMessage }) {
  const patient = message.role === "user";
  const label = { user: "Patient", assistant: "Assistant", staff: "Clinic team" }[message.role];
  const failed = message.status === "failed";
  return (
    <li className={`flex ${patient ? "justify-start" : "justify-end"}`}>
      <div
        className={`max-w-[85%] rounded-2xl px-3.5 py-2 text-[15px] leading-snug shadow-sm ${
          patient ? "bg-white" : message.role === "staff" ? "bg-amber-50" : "bg-brand-50"
        }`}
      >
        <p className="mb-0.5 text-xs font-semibold text-stone-500">{label}</p>
        <MessageText text={message.text} />
        <p className={`mt-1 text-right text-[11px] ${failed ? "text-red-700" : "text-stone-400"}`}>
          {formatTime(message.sent_at)}
          {!patient && message.status !== "done" && ` · ${failed ? `not delivered: ${message.error ?? "error"}` : message.status}`}
        </p>
      </div>
    </li>
  );
}

// --- Appointments and contacts -------------------------------------------------------------------

function Appointments() {
  const appointments = useQuery({ queryKey: ["appointments"], queryFn: api.appointments, refetchInterval: POLL_MS * 2 });
  if (appointments.error) return <ErrorBox text={appointments.error.message} />;
  if (appointments.isLoading) return <p className="text-sm text-stone-500">Loading…</p>;
  const days = new Map<string, AppointmentRow[]>();
  for (const a of appointments.data ?? []) {
    const key = clinicDayKey(a.starts_at);
    days.set(key, [...(days.get(key) ?? []), a]);
  }
  if (days.size === 0) return <p className="text-sm text-stone-500">No upcoming appointments.</p>;
  return (
    <div className="space-y-5">
      <p className="text-sm text-stone-500">Next 7 days, in clinic time (Austin, US Central).</p>
      {[...days.entries()].map(([key, rows]) => (
        <section key={key} aria-label={formatDay(rows[0].starts_at)}>
          <h2 className="mb-2 text-sm font-semibold text-stone-700">{formatDay(rows[0].starts_at)}</h2>
          <ul className="divide-y divide-stone-100 overflow-hidden rounded-xl border border-stone-200 bg-white">
            {rows.map((a) => (
              <li key={`${a.source}-${a.id ?? a.starts_at}-${a.dentist}`} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2.5 text-sm">
                <span className="w-24 shrink-0 font-medium text-stone-900">{formatTime(a.starts_at)}</span>
                <span className="min-w-0 flex-1">
                  <span className="font-medium text-stone-900">{a.patient_name}</span>
                  <span className="text-stone-500"> · {a.service}</span>
                </span>
                <span className="text-stone-500">{a.dentist}</span>
                {a.is_own ? <Badge tone="brand">Yours</Badge> : <SourceBadge source={a.source} />}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function Contacts() {
  const contacts = useQuery({ queryKey: ["contacts"], queryFn: api.contacts, refetchInterval: POLL_MS * 2 });
  if (contacts.error) return <ErrorBox text={contacts.error.message} />;
  if (contacts.isLoading) return <p className="text-sm text-stone-500">Loading…</p>;
  if (!contacts.data?.length) return <p className="text-sm text-stone-500">No contacts saved yet.</p>;
  return (
    <ul className="grid gap-3 sm:grid-cols-2">
      {contacts.data.map((c) => (
        <li key={c.conversation_id} className="rounded-xl border border-stone-200 bg-white p-4 text-sm">
          <div className="flex items-center gap-2">
            <p className="min-w-0 flex-1 truncate font-semibold text-stone-900">{c.name ?? "No name"}</p>
            {c.is_own && <Badge tone="brand">Yours</Badge>}
          </div>
          <p className="text-stone-600">{c.phone ?? "No phone"}</p>
          {c.reason && <p className="mt-2 text-stone-700">{c.reason}</p>}
          <p className="mt-2 text-xs text-stone-400">Saved {formatRelative(c.updated_at)}</p>
        </li>
      ))}
    </ul>
  );
}

// --- Small pieces --------------------------------------------------------------------------------------

function LoginDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api.login(password),
    onSuccess: () => {
      queryClient.invalidateQueries();
      onClose();
    },
  });
  return (
    <div className="fixed inset-0 z-10 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true" aria-labelledby="login-title">
      <form
        className="w-full max-w-sm rounded-2xl bg-white p-5 shadow-xl"
        onSubmit={(event) => {
          event.preventDefault();
          login.mutate();
        }}
      >
        <h2 id="login-title" className="text-lg font-semibold text-stone-900">
          Admin login
        </h2>
        <p className="mt-1 text-sm text-stone-500">For the clinic's staff: shows the real WhatsApp conversations.</p>
        <label htmlFor="password" className="mt-4 block text-sm font-medium text-stone-700">
          Password
        </label>
        <input
          id="password"
          type="password"
          autoFocus
          autoComplete="current-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          className="mt-1 w-full rounded-lg border border-stone-300 px-3 py-2 text-[16px] outline-none focus:border-brand-600"
        />
        {login.error && (
          <p role="alert" className="mt-2 text-sm text-red-700">
            {login.error.message}
          </p>
        )}
        <div className="mt-5 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="rounded-lg px-3 py-2 text-sm hover:bg-stone-100">
            Cancel
          </button>
          <button
            type="submit"
            disabled={!password || login.isPending}
            className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-medium text-white hover:bg-brand-800 disabled:bg-stone-300"
          >
            Log in
          </button>
        </div>
      </form>
    </div>
  );
}

function Badge({ tone, children }: { tone: "brand" | "amber" | "stone" | "green"; children: React.ReactNode }) {
  const tones = {
    brand: "bg-brand-100 text-brand-800",
    amber: "bg-amber-100 text-amber-800",
    stone: "bg-stone-100 text-stone-600",
    green: "bg-green-100 text-green-800",
  };
  return <span className={`inline-flex shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>{children}</span>;
}

function ChannelBadge({ channel }: { channel: ConversationSummary["channel"] }) {
  if (channel === "whatsapp") return <Badge tone="green">WhatsApp</Badge>;
  if (channel === "twilio") return <Badge tone="green">WhatsApp · Twilio</Badge>;
  if (channel === "web") return <Badge tone="brand">Web demo</Badge>;
  return <Badge tone="stone">Fictional</Badge>;
}

function SourceBadge({ source }: { source: AppointmentRow["source"] }) {
  if (source === "whatsapp") return <Badge tone="green">WhatsApp</Badge>;
  if (source === "web") return <Badge tone="brand">Web demo</Badge>;
  return <Badge tone="stone">Fictional</Badge>;
}

function ErrorBox({ text }: { text: string }) {
  return (
    <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-800">
      {text}
    </p>
  );
}
