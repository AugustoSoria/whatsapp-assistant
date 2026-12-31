import {
  BookOpenCheck,
  CalendarCheck,
  Info,
  Languages,
  LayoutDashboard,
  MessageCircleQuestion,
  UserRoundCheck,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import Chat from "../components/Chat";
import Logo from "../components/Logo";
import { linkHandler } from "../lib/router";

const FEATURES = [
  {
    icon: BookOpenCheck,
    title: "Answers from the clinic's own documents",
    text: "Prices, hours, insurance and policies. When the answer isn't there, it says so and offers a person instead of making something up.",
  },
  {
    icon: CalendarCheck,
    title: "Books and cancels appointments",
    text: "Checks real availability, asks for confirmation first, and the database itself makes double bookings impossible.",
  },
  {
    icon: UserRoundCheck,
    title: "Hands over to a person",
    text: "Patients can ask for the team at any time. The assistant steps back until staff reactivate it from the panel.",
  },
  {
    icon: Languages,
    title: "Replies in the patient's language",
    text: "English or Spanish, detected from each message. Voice notes and images get a polite text-only notice.",
  },
];

/**
 * The page itself never scrolls, so the chat stays put: it fills the screen below the header. On wide screens
 * the explanation beside it scrolls on its own; on phones it opens from the "About" button.
 */
export default function Home() {
  const [aboutOpen, setAboutOpen] = useState(false);

  useEffect(() => {
    if (!aboutOpen) return;
    const close = (event: KeyboardEvent) => event.key === "Escape" && setAboutOpen(false);
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [aboutOpen]);

  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <header className="shrink-0 border-b border-stone-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center gap-2 px-4 py-3 sm:gap-3">
          <Logo className="h-8 w-8 shrink-0 text-brand-800" />
          <div className="min-w-0 flex-1">
            <p className="truncate font-semibold leading-tight text-stone-900">Quillwater Dental</p>
            <p className="truncate text-xs text-stone-500">AI assistant demo · fictional clinic</p>
          </div>
          <button
            type="button"
            onClick={() => setAboutOpen(true)}
            className="flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-sm font-medium text-stone-700 hover:bg-stone-50 lg:hidden"
          >
            <Info className="h-4 w-4" aria-hidden="true" />
            About
          </button>
          <a
            href="/panel"
            onClick={linkHandler("/panel")}
            className="flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-sm font-medium text-stone-700 hover:bg-stone-50"
          >
            <LayoutDashboard className="h-4 w-4" aria-hidden="true" />
            <span className="hidden sm:inline">Staff panel</span>
            <span className="sm:hidden">Panel</span>
          </a>
        </div>
      </header>

      {/* minmax(0, ...): grid columns may shrink below their content (the row of suggestions is wider than a phone). */}
      <main className="mx-auto grid min-h-0 w-full max-w-6xl flex-1 grid-cols-[minmax(0,1fr)] gap-8 sm:px-4 sm:py-6 lg:grid-cols-[minmax(0,1fr)_440px]">
        <div className="hidden min-h-0 overflow-y-auto overscroll-contain pr-2 lg:block">
          <About />
        </div>
        <div className="min-h-0 min-w-0">
          <Chat />
        </div>
      </main>

      {aboutOpen && (
        <div className="fixed inset-0 z-20 flex flex-col bg-stone-100 lg:hidden" role="dialog" aria-modal="true" aria-label="About this demo">
          <div className="flex shrink-0 justify-end border-b border-stone-200 bg-white px-4 py-3">
            <button
              type="button"
              onClick={() => setAboutOpen(false)}
              autoFocus
              className="flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-sm font-medium"
            >
              <X className="h-4 w-4" aria-hidden="true" /> Back to the chat
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-6">
            <About />
          </div>
        </div>
      )}
    </div>
  );
}

function About() {
  return (
    <div className="pb-6 lg:pt-2">
      <p className="text-sm font-semibold uppercase tracking-wide text-brand-700">Try it in a minute</p>
      <h1 className="mt-2 text-3xl font-bold leading-tight text-stone-900 sm:text-4xl">
        An AI receptionist that answers patients on WhatsApp
      </h1>
      <p className="mt-4 max-w-xl text-lg text-stone-600">
        This is the same assistant that answers on WhatsApp, in a chat you can use right here without signing up. Ask
        it anything a patient would, then open the staff panel to see the conversation from the clinic's side.
      </p>

      <ul className="mt-8 grid gap-5 sm:grid-cols-2">
        {FEATURES.map(({ icon: Icon, title, text }) => (
          <li key={title} className="rounded-xl border border-stone-200 bg-white p-4">
            <Icon className="h-5 w-5 text-brand-700" aria-hidden="true" />
            <p className="mt-2 font-semibold text-stone-900">{title}</p>
            <p className="mt-1 text-sm text-stone-600">{text}</p>
          </li>
        ))}
      </ul>

      <div className="mt-8 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
        <p className="flex items-center gap-2 font-semibold">
          <MessageCircleQuestion className="h-4 w-4" aria-hidden="true" />
          This is a demo
        </p>
        <p className="mt-1">
          Quillwater Dental is a fictional clinic, and its prices, people and phone numbers are made up. Please don't
          share real personal or health information. Chats from this page are deleted 24 hours after their last
          message.
        </p>
      </div>
    </div>
  );
}
