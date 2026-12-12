import { BoardText } from "../../components/ui/board-text";
import { AgentName } from "../../components/ui/agent-name";
import type { ReactElement, ReactNode } from "react";
import { WordReveal } from "../../components/word-reveal";
import { Avatar } from "../../components/ui/avatar";
import { AttachmentList } from "./attachments";
import { formatClock } from "./format";
import { ReplyIcon } from "./icons";
import type { BoardEvent } from "./types";

export function Person({ name, size = "md" }: { name: string; size?: "sm" | "md" }): ReactElement {
  return <Avatar name={name} className={size === "sm" ? "task-av-sm" : "task-av"} />;
}

/** Plain text with `@name` mentions styled. Never parsed as HTML. */
export function RichText({ text }: { text: string }): ReactElement {
  return <BoardText text={text} />;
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
  verb?: string;
  live?: boolean;
  timeZone?: string;
  children?: ReactNode;
  reply?: boolean;
}

/** One person's post. A live post reveals word by word; history is plain text at once. */
export function Message({ event, verb, live = false, timeZone, children, reply = false }: MessageProps): ReactElement {
  return (
    <div className={reply ? "task-msg task-reply" : "task-msg"} data-event={event.id}>
      {reply && <ReplyIcon className="task-reply-icon" />}
      <Person name={event.author} />
      <div className="min-w-0">
        <p className="task-who">
          <AgentName name={event.author} header />
          {verb !== undefined && <span className="task-verb">{verb}</span>}
          {live && <span className="task-new">New</span>}
          <time dateTime={event.at}>{formatClock(event.at, timeZone)}</time>
        </p>
        <div className="task-body">{live ? <WordReveal text={event.text} names={event.namedAgents} live /> : <p><BoardText text={event.text} names={event.namedAgents} /></p>}</div>
        <AttachmentList files={event.attachments} />
        <TestLine event={event} />
        {children}
      </div>
    </div>
  );
}
