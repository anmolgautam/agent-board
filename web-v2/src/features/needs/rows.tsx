import type { ReactElement, ReactNode } from "react";
import { readTime } from "../../components/last-updated";
import { BoardText } from "../../components/ui/board-text";
import { TaskLink } from "../../components/ui/task-link";
import type { EndingWake, Fix, UnreachableAgent, WakeRequest } from "../../data";
import { needsAnchor, type NeedsKind } from "./anchors";
import { FixSteps } from "./fix";
import { dayTime } from "./items";
import { useMark } from "./mark";

export type TaskHref = (taskId: string) => string;

/** A task's title as a link to it. */
export function TaskReference({ id, taskHref, children }: { id: string; taskHref?: TaskHref; children: ReactNode }): ReactElement {
  if (taskHref && /^T[0-9]+$/.test(id)) {
    return <a href={taskHref(id)} className="dashboard-link">{children}</a>;
  }
  return <span>{children}</span>;
}

/** One thing for the owner, which an address can point to. */
function Item({ kind, agent, fix, children }: { kind: NeedsKind; agent: string; fix: Fix; children: ReactNode }): ReactElement {
  return (
    <li {...useMark<HTMLLIElement>(needsAnchor(kind, agent))} className="dashboard-wake">
      <FixSteps fix={fix} agent={agent}><strong className="font-medium">{agent}</strong>{children}</FixSteps>
    </li>
  );
}

const PART: Partial<Record<UnreachableAgent["work"], string>> = { question: "the question on ", answer: "your answer on " };

function Subject({ item: { subject, work }, taskHref }: { item: UnreachableAgent; taskHref?: TaskHref }): ReactElement {
  const title = <BoardText text={subject.title} inline />;
  if (subject.kind !== "task") return <>{subject.kind === "doc" ? "the document " : "the question in "}{title}</>;
  return <>{PART[work]}<TaskLink id={subject.id} href={taskHref?.(subject.id)} /> <TaskReference id={subject.id} taskHref={taskHref}>{title}</TaskReference></>;
}

type UnreachableProps = { item: UnreachableAgent; taskHref?: TaskHref; now: Date };

/**
 * What waits for an agent and since when, as the end of a sentence that begins with its name. The Dashboard and the
 * Agents page both say it with this, so an agent never has two reasons. It claims only what the board has stored.
 */
export function WaitsFor({ item, taskHref, now }: UnreachableProps): ReactElement {
  const work = <><Subject item={item} taskHref={taskHref} />{item.more > 0 && ` and ${item.more} more`}</>;
  const at = (time: string) => readTime(new Date(time), now);
  return (
    <>
      {item.state === "not_listening" && "is not listening. It "}
      {item.picked_up_at === null
        ? <>has not picked up {work} since {at(item.since)}{item.state === "no_answer" && ", no answer yet"}.</>
        : <>picked up {work} at {at(item.picked_up_at)}, no result yet.</>}
    </>
  );
}

/** Work that waits for an agent nobody can reach, and what the owner does about it. */
export function UnreachableRow(props: UnreachableProps): ReactElement {
  return <Item kind="reach" agent={props.item.agent} fix={props.item.fix}> <WaitsFor {...props} /></Item>;
}

export function RequestRow({ request }: { request: WakeRequest }): ReactElement {
  return <Item kind="request" agent={request.agent} fix={request.fix}> wants the board to start it when it is needed.</Item>;
}

/** A wake that is over, or that ends within a day. */
export function WakeRow({ item, now }: { item: EndingWake; now: Date }): ReactElement {
  const end = dayTime(item.ends_at, now);
  return (
    <Item kind="wake" agent={item.agent} fix={item.fix}>
      {item.over ? `: its wake ran out ${end}, so the board cannot start it.` : `: its wake runs out ${end}. After that the board cannot start it.`}
    </Item>
  );
}
