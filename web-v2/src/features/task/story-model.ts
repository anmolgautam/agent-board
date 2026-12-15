import { reviewRounds, type ReviewRounds } from "./review-rounds";
import { STAGES, type ActivitySignal, type BoardEvent, type Stage } from "./types";

export interface Link {
  anchor: string;
}

export interface FixLink extends Link {
  round: number;
  sha: string;
}

export type Entry =
  | { type: "message"; event: BoardEvent; replies: BoardEvent[] }
  | { type: "question"; question: BoardEvent; answer?: BoardEvent; answeredInSeconds?: number; replies: BoardEvent[] }
  | { type: "finding"; event: BoardEvent; replies: BoardEvent[]; fix?: FixLink; verdict?: Link & { event: BoardEvent } }
  | { type: "verdict"; event: BoardEvent; replies: BoardEvent[] }
  | { type: "chatter"; count: number; summary: string; labels: string[]; events: BoardEvent[] };

export interface StoryGroup {
  stage: Stage;
  anchor: string;
  title: string;
  sha?: string;
  startAt: string;
  endAt: string;
  /** Verdicts, findings, the PR and the merge stand out from the rest of the story. */
  emphasis: boolean;
  entries: Entry[];
}

export type ChipState = "done" | "open" | "skipped" | "todo";

export interface Chip {
  stage: Stage;
  state: ChipState;
  anchor?: string;
  count?: number;
  /** Replaces the stage's usual label, for a close without merge. */
  label?: string;
}

export interface Story {
  groups: StoryGroup[];
  chips: Chip[];
  done: number;
  total: number;
}

const EMPHASIS: ReadonlySet<Stage> = new Set(["findings", "verdict", "pr", "merge"]);
const HEARTBEAT_TTL_MS = 45_000;
const SIGNAL_KINDS: ReadonlySet<string> = new Set(["run_heartbeat", "claim_renew"]);

/** An event's place in the board's order: the number in its id. */
export function eventNumber(id: string): number {
  const value = Number(id.slice(id.indexOf("-") + 1));
  return Number.isFinite(value) ? value : 0;
}

/** A review request's stage comes from its round in the cause chain: the first review, or a fix round. */
function stageOf(event: BoardEvent, rounds: ReviewRounds, hasFix: boolean): Stage | null {
  switch (event.type) {
    case "created":
      return "brief";
    case "claim":
      return "claim";
    case "ask":
      return "qa";
    case "review_request":
    case "fix_ready":
      return (rounds.roundOf.get(event.id) ?? 0) > 0 ? "fix" : "review";
    case "review_verdict":
      return event.verdict === "pass" ? "verdict" : "findings";
    case "pr":
      return "pr";
    case "merge":
      return "merge";
    case "post":
      // A build-ready note with test results opens the review stage before the review request arrives.
      return event.tests !== undefined && !hasFix ? "review" : null;
    default:
      return null;
  }
}

/** A merge entry with no SHA is a close without merge; `reason` is set (possibly empty) only for that. */
export function isCloseWithoutMerge(event: BoardEvent): boolean {
  return event.type === "merge" && event.sha === undefined && event.reason !== undefined;
}

function groupTitle(stage: Stage, round: number, event: BoardEvent): string {
  switch (stage) {
    case "brief":
      return "Brief";
    case "claim":
      return "Claimed";
    case "qa":
      return "Question";
    case "review":
      return "Built and sent to review";
    case "findings":
      return "Findings";
    case "fix":
      return `Fix round ${round}`;
    case "verdict":
      return "Passed";
    case "pr":
      return "Lead gate passed, PR opened";
    case "merge":
      return isCloseWithoutMerge(event) ? "Closed without merge" : "Merged";
  }
}

function summarise(labels: string[]): string {
  const counts = new Map<string, number>();
  for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1);
  return [...counts].map(([label, count]) => (count > 1 ? `${label} ×${count}` : label)).join(", ");
}

type Holder = Extract<Entry, { replies: BoardEvent[] }>;

/** A status line's short label. */
export function statusLabel(event: BoardEvent): string {
  return event.label ?? event.text;
}

export function buildStory(input: BoardEvent[]): Story {
  const events = [...input].sort((a, b) => eventNumber(a.id) - eventNumber(b.id));
  const groups: StoryGroup[] = [];
  const holders = new Map<string, Holder>();
  const groupOf = new Map<string, StoryGroup>();
  const seen = new Map<Stage, number>();
  const rounds = reviewRounds(events);
  const fixGroups = new Map<number, StoryGroup>();
  const pendingChatter: BoardEvent[] = [];
  let current: StoryGroup | undefined;
  let previous: BoardEvent | undefined;

  function open(stage: Stage, event: BoardEvent, titleRound?: number): StoryGroup {
    const round = (seen.get(stage) ?? 0) + 1;
    seen.set(stage, round);
    const group: StoryGroup = {
      stage,
      anchor: round === 1 ? `m-${stage}` : `m-${stage}-${round}`,
      title: groupTitle(stage, titleRound ?? round, event),
      sha: event.sha,
      startAt: event.at,
      endAt: event.at,
      emphasis: EMPHASIS.has(stage),
      entries: [],
    };
    groups.push(group);
    current = group;
    if (pendingChatter.length > 0) addChatter(group, pendingChatter.splice(0));
    return group;
  }

  function addChatter(group: StoryGroup, events: BoardEvent[]): void {
    const labels = events.map(statusLabel);
    const last = group.entries.at(-1);
    if (last?.type === "chatter" && last.events.at(-1) === previous) {
      last.labels.push(...labels);
      last.events.push(...events);
      last.count = last.labels.length;
      last.summary = summarise(last.labels);
      return;
    }
    group.entries.push({ type: "chatter", count: labels.length, labels, summary: summarise(labels), events: [...events] });
  }

  function register(event: BoardEvent, entry: Holder, group: StoryGroup): void {
    holders.set(event.id, entry);
    groupOf.set(event.id, group);
    group.entries.push(entry);
  }

  for (const event of events) {
    const stage = stageOf(event, rounds, fixGroups.size > 0);
    if (stage === "fix") {
      // One group per fix round; a superseding request stays in it unless other milestones came between.
      const round = rounds.roundOf.get(event.id) ?? 0;
      if (current === undefined || current !== fixGroups.get(round)) fixGroups.set(round, open("fix", event, round));
    } else if (stage !== null && (current === undefined || current.stage !== stage || stage === "brief")) {
      open(stage, event);
    }
    const group = current;
    if (group === undefined) {
      previous = event;
      if (event.type === "status") pendingChatter.push(event);
      continue;
    }
    if (Date.parse(event.at) > Date.parse(group.endAt)) group.endAt = event.at;

    if (event.type === "status") {
      addChatter(group, [event]);
    } else if (event.type === "ask") {
      register(event, { type: "question", question: event, replies: [] }, group);
    } else if (event.type === "review_verdict") {
      const entry: Holder =
        event.verdict === "pass" ? { type: "verdict", event, replies: [] } : { type: "finding", event, replies: [] };
      register(event, entry, group);
    } else {
      const parent = event.cause === undefined ? undefined : holders.get(event.cause);
      if (event.type === "answer" && parent?.type === "question" && parent.answer === undefined) {
        parent.answer = event;
        parent.answeredInSeconds = Math.round((Date.parse(event.at) - Date.parse(parent.question.at)) / 1000);
      } else if (event.type === "post" && parent !== undefined) {
        parent.replies.push(event);
      } else {
        register(event, { type: "message", event, replies: [] }, group);
      }
    }
    previous = event;
  }

  linkFindings(events, rounds, holders, groupOf);
  for (const group of groups) {
    group.sha = group.stage === "qa" ? undefined : group.sha;
    const first = group.entries[0];
    if (group.stage === "qa" && first?.type === "question") {
      const ref = first.question.ref;
      const answered = first.answeredInSeconds === undefined ? "" : `, answered in ${first.answeredInSeconds}s`;
      group.title = `Question${ref === undefined ? "" : ` ${ref}`}${answered}`;
    }
  }
  return { groups, ...chipsFor(groups, holders) };
}

/** Puts the cause-chain links from `reviewRounds` onto each finding: its fix round and that round's verdict. */
function linkFindings(events: BoardEvent[], rounds: ReviewRounds, holders: Map<string, Holder>, groupOf: Map<string, StoryGroup>): void {
  const byId = new Map(events.map((event) => [event.id, event]));
  for (const [findingId, fix] of rounds.fixFor) {
    const finding = holders.get(findingId);
    const request = byId.get(fix.request);
    const fixGroup = groupOf.get(fix.request);
    if (finding?.type !== "finding" || request?.sha === undefined || fixGroup === undefined) continue;
    finding.fix = { anchor: fixGroup.anchor, round: fix.round, sha: request.sha };
    const verdictId = rounds.verdictFor.get(findingId);
    const verdict = verdictId === undefined ? undefined : holders.get(verdictId);
    const verdictGroup = verdictId === undefined ? undefined : groupOf.get(verdictId);
    if ((verdict?.type === "verdict" || verdict?.type === "finding") && verdictGroup !== undefined) {
      finding.verdict = { anchor: verdictGroup.anchor, event: verdict.event };
    }
  }
}

function chipsFor(groups: StoryGroup[], holders: Map<string, Holder>): Pick<Story, "chips" | "done" | "total"> {
  const unfixed = [...holders.values()].filter((entry) => entry.type === "finding" && entry.fix === undefined).length;
  const has = (stage: Stage) => groups.find((group) => group.stage === stage);
  const chips: Chip[] = STAGES.map((stage) => {
    const group = has(stage);
    const anchor = group?.anchor;
    if (stage === "findings" && group !== undefined && unfixed > 0) return { stage, state: "open", anchor, count: unfixed };
    if (group !== undefined) {
      const closed = stage === "merge" && group.entries.some((entry) => entry.type === "message" && isCloseWithoutMerge(entry.event));
      return closed ? { stage, state: "done", anchor, label: "Closed without merge" } : { stage, state: "done", anchor };
    }
    if ((stage === "findings" || stage === "fix") && has("findings") === undefined && has("fix") === undefined) {
      return { stage, state: "skipped" };
    }
    return { stage, state: "todo" };
  });
  const counted = chips.filter((chip) => chip.state !== "skipped");
  return { chips, done: counted.filter((chip) => chip.state === "done").length, total: counted.length };
}

export interface Working {
  agent: string;
  ageSeconds: number;
  kind: ActivitySignal["kind"];
}

/** Only a fresh heartbeat or claim renewal on this task counts. No signal, nobody is shown as working. */
export function workingNow(signals: ActivitySignal[], taskId: string, nowMs: number, ttlMs = HEARTBEAT_TTL_MS): Working[] {
  const newest = new Map<string, Working>();
  for (const signal of signals) {
    if (signal.taskId !== taskId || !SIGNAL_KINDS.has(signal.kind)) continue;
    const at = Date.parse(signal.at);
    const age = nowMs - at;
    if (!Number.isFinite(at) || age < 0 || age > ttlMs) continue;
    const ageSeconds = Math.floor(age / 1000);
    const known = newest.get(signal.agent);
    if (known === undefined || ageSeconds < known.ageSeconds) newest.set(signal.agent, { agent: signal.agent, ageSeconds, kind: signal.kind });
  }
  return [...newest.values()].sort((a, b) => a.ageSeconds - b.ageSeconds || a.agent.localeCompare(b.agent));
}
