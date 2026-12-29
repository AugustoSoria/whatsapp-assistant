import { parseBold } from "../lib/format";

/** A chat message: *bold* and line breaks, rendered as text nodes (a message can never inject HTML). */
export default function MessageText({ text }: { text: string }) {
  return (
    <span className="whitespace-pre-wrap [overflow-wrap:anywhere]">
      {parseBold(text).map((segment, i) =>
        segment.bold ? <strong key={i}>{segment.text}</strong> : <span key={i}>{segment.text}</span>,
      )}
    </span>
  );
}
