import type { ReactNode } from "react";
import { AgentName } from "./agent-name";
import { TaskLink } from "./task-link";

// Preserve literal URLs and code while decorating references in plain board prose.
const tokens =
  /`+[^`]*`+|https?:\/\/[^\s]+|(?<![\p{L}\p{M}\p{N}_@])@(team:[\w-]+|[a-z0-9][\w-]*)|(?<![\w/@-])([\w-]+)/giu;
export function BoardText({
  text,
  inline,
  mentionsOnly = false,
  limit = text.length,
  names = [],
}: {
  text: string;
  inline?: boolean;
  mentionsOnly?: boolean;
  limit?: number;
  names?: readonly (string | null)[];
}) {
  const parts: ReactNode[] = [];
  let start = 0;
  for (const m of text.matchAll(tokens)) {
    if (parts.length >= 2 * limit) break;
    const key = m.index;
    let part: ReactNode;
    if (m[1]) {
      const chip = m[1].toLowerCase() === "owner" ? "feed-mention feed-mention-owner" : "feed-mention";
      part = <AgentName key={key} name={m[1]} mention className={mentionsOnly ? chip : undefined} />;
    } else if (mentionsOnly) continue;
    else if (m[2] && /^T\d+$/.test(m[2]))
      part = <TaskLink key={key} id={m[2]} inline={inline} />;
    else if (m[2] && names.includes(m[2]))
      part = <AgentName key={key} name={m[2]} />;
    else continue;
    parts.push(text.slice(start, key), part);
    start = key + m[0].length;
  }
  return (
    <>
      {parts}
      {text.slice(start)}
    </>
  );
}
