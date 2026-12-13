import { BoardText } from "../../components/ui/board-text";
import { AgentName } from "../../components/ui/agent-name";
import type { ReactElement, ReactNode } from "react";
import { Avatar } from "../../components/ui/avatar";
import { AttachmentList } from "./attachments";
import { formatClock } from "./format";
import type { BoardEvent } from "./types";

export function Person({ name, size = "md" }: { name: string; size?: "sm" | "md" }): ReactElement {
  return <Avatar name={name} className={size === "sm" ? "task-av task-av-sm" : "task-av"} />;
}

export function TestLine({ event }: { event: BoardEvent }): ReactElement | null {
  const tests = event.tests;
  if (tests === undefined) return null;
  return (
    <p className="task-tests">
      {tests.red !== undefined && (
        <span className="task-status">
          <span className="task-dot task-dot-find" aria-hidden="true" />
          red {tests.red} failed
        </span>
      )}
      {tests.green !== undefined && (
        <span className="task-status">
          <span className="task-dot task-dot-pass" aria-hidden="true" />
          green {tests.green} passed
        </span>
      )}
      {tests.note !== undefined && <span><BoardText text={tests.note} /></span>}
    </p>
  );
}

export interface MessageProps {
  event: BoardEvent;
  /** The message's rendered text: the body slot. The caller picks the renderer (plain text or Markdown). */
  body: ReactNode;
  verb?: string;
  /** A status tag after the name, such as a verdict. */
  tag?: ReactNode;
  live?: boolean;
  timeZone?: string;
  children?: ReactNode;
  reply?: boolean;
}

/** One person's post: a name line, then the body block, files and replies. */
export function Message({ event, body, verb, tag, live = false, timeZone, children, reply = false }: MessageProps): ReactElement {
  return (
    <div className="task-msg" data-row="" data-reply={reply} data-event={event.id}>
      <p className="task-who">
        <Person name={event.author} />
        <AgentName name={event.author} header />
        {verb !== undefined && <span className="task-verb">{verb}</span>}
        {tag}
        {live && <span className="task-new">New</span>}
        <time dateTime={event.at}>{formatClock(event.at, timeZone)}</time>
      </p>
      <div className="task-body">{body}</div>
      <AttachmentList files={event.attachments} />
      <TestLine event={event} />
      {children}
    </div>
  );
}
