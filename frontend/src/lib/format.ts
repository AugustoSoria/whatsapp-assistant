/** Dates are shown in the clinic's time zone, wherever the visitor is, because appointments happen there. */
export const CLINIC_TIME_ZONE = "America/Chicago";

const time = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: CLINIC_TIME_ZONE });
const day = new Intl.DateTimeFormat("en-US", {
  weekday: "short",
  month: "short",
  day: "numeric",
  timeZone: CLINIC_TIME_ZONE,
});
const dayKey = new Intl.DateTimeFormat("en-CA", { timeZone: CLINIC_TIME_ZONE }); // YYYY-MM-DD

export const formatTime = (iso: string) => time.format(new Date(iso));
export const formatDay = (iso: string) => day.format(new Date(iso));
export const clinicDayKey = (iso: string) => dayKey.format(new Date(iso));

export function formatRelative(iso: string, now: Date = new Date()): string {
  const minutes = Math.round((now.getTime() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return formatDay(iso);
}

export type Segment = { text: string; bold: boolean };

/** Messaging apps use *single asterisks* for bold. Splits a message into plain and bold parts, as text only. */
export function parseBold(text: string): Segment[] {
  const segments: Segment[] = [];
  const pattern = /\*([^*\n]+)\*/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) segments.push({ text: text.slice(last, match.index), bold: false });
    segments.push({ text: match[1], bold: true });
    last = match.index + match[0].length;
  }
  if (last < text.length) segments.push({ text: text.slice(last), bold: false });
  return segments;
}
