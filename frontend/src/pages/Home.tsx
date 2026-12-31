import { BookOpenCheck, CalendarCheck, Languages, LayoutDashboard, MessageCircleQuestion, UserRoundCheck } from "lucide-react";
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

export default function Home() {
  return (
    <div className="flex min-h-dvh flex-col">
      <header className="border-b border-stone-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-3">
          <Logo className="h-8 w-8 text-brand-800" />
          <div className="min-w-0 flex-1">
            <p className="font-semibold leading-tight text-stone-900">Quillwater Dental</p>
            <p className="text-xs text-stone-500">AI assistant demo · fictional clinic</p>
          </div>
          <a
            href="/panel"
            onClick={linkHandler("/panel")}
            className="flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-sm font-medium text-stone-700 hover:bg-stone-50"
          >
            <LayoutDashboard className="h-4 w-4" aria-hidden="true" />
            Staff panel
          </a>
        </div>
      </header>

      {/* minmax(0, ...): grid columns may shrink below their content (the row of suggestions is wider than a phone). */}
      <main className="mx-auto grid w-full max-w-6xl flex-1 grid-cols-[minmax(0,1fr)] gap-8 px-0 sm:px-4 sm:py-8 lg:grid-cols-[minmax(0,1fr)_440px] lg:items-start">
        <div className="order-2 min-w-0 px-4 pb-10 sm:px-0 lg:order-1 lg:pt-6">
          <p className="text-sm font-semibold uppercase tracking-wide text-brand-700">Try it in a minute</p>
          <h1 className="mt-2 text-3xl font-bold leading-tight text-stone-900 sm:text-4xl">
            An AI receptionist that answers patients on WhatsApp
          </h1>
          <p className="mt-4 max-w-xl text-lg text-stone-600">
            This is the same assistant that answers on WhatsApp, in a chat you can use right here without signing up.
            Ask it anything a patient would, then open the staff panel to see the conversation from the clinic's side.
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
              Quillwater Dental is a fictional clinic, and its prices, people and phone numbers are made up. Please
              don't share real personal or health information. Chats from this page are deleted 24 hours after
              their last message.
            </p>
          </div>
        </div>

        <div className="order-1 h-[calc(100dvh-57px)] min-w-0 sm:h-[680px] lg:sticky lg:top-8 lg:order-2">
          <Chat />
        </div>
      </main>
    </div>
  );
}
