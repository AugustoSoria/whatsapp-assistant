/** Calls to the FastAPI backend. Cookies carry the session, so there are no tokens in JavaScript. */

export type ChatRole = "user" | "assistant" | "staff";

export interface ChatMessage {
  id: number;
  role: ChatRole;
  text: string;
  sent_at: string;
}

export interface ChatState {
  messages: ChatMessage[];
  typing: boolean;
  handed_off: boolean;
}

export interface ConversationSummary {
  id: number;
  channel: "whatsapp" | "twilio" | "web" | "demo";
  name: string;
  phone: string | null;
  status: "bot" | "human";
  handoff_reason: string | null;
  last_message: string | null;
  last_activity_at: string;
  is_own: boolean;
  can_act: boolean;
}

export interface PanelMessage {
  id: number;
  role: ChatRole;
  text: string;
  status: string;
  error: string | null;
  sent_at: string;
}

export interface AppointmentRow {
  id: number | null;
  starts_at: string;
  ends_at: string;
  service: string;
  dentist: string;
  patient_name: string;
  source: "whatsapp" | "web" | "fictional";
  is_own: boolean;
}

export interface ContactRow {
  conversation_id: number;
  name: string | null;
  phone: string | null;
  reason: string | null;
  updated_at: string;
  is_own: boolean;
}

export interface Me {
  admin: boolean;
  login_available: boolean;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: init?.body ? { "Content-Type": "application/json" } : undefined,
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError("Could not reach the server. Check your connection and try again.", 0);
  }
  if (!response.ok) {
    let detail = `Something went wrong (${response.status}). Please try again.`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (response.status === 422) detail = "That message is not valid. Check its length and try again.";
    } catch {
      // not JSON: keep the generic message
    }
    throw new ApiError(detail, response.status);
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  chat: () => request<ChatState>("/api/chat/messages"),
  send: (text: string) => post<{ id: number }>("/api/chat/messages", { text }),
  resetChat: () => post<void>("/api/chat/reset"),

  me: () => request<Me>("/api/auth/me"),
  login: (password: string) => post<void>("/api/auth/login", { password }),
  logout: () => post<void>("/api/auth/logout"),

  conversations: () => request<ConversationSummary[]>("/api/panel/conversations"),
  messages: (id: number) => request<PanelMessage[]>(`/api/panel/conversations/${id}/messages`),
  reply: (id: number, text: string) => post<{ id: number }>(`/api/panel/conversations/${id}/reply`, { text }),
  reactivate: (id: number) => post<void>(`/api/panel/conversations/${id}/reactivate`),
  appointments: () => request<AppointmentRow[]>("/api/panel/appointments"),
  contacts: () => request<ContactRow[]>("/api/panel/contacts"),
};
