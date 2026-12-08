import { describe, expect, it } from "vitest";
import fixture from "./fixture/t71.json";
import { verbOf } from "./entries";
import { buildStory, workingNow } from "./story-model";
import type { ActivitySignal, BoardEvent, TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;
const events = snapshot.events;

function group(stage: string, from = buildStory(events)) {
  const found = from.groups.find((item) => item.stage === stage);
  if (found === undefined) throw new Error(`no group ${stage}`);
  return found;
}

describe("buildStory", () => {
  it("groups events by stage in order, one anchor per milestone", () => {
    const story = buildStory(events);
    expect(story.groups.map((item) => item.stage)).toEqual(["brief", "claim", "qa", "review", "findings", "fix", "verdict", "pr"]);
    expect(story.groups.map((item) => item.anchor)).toEqual(["m-brief", "m-claim", "m-qa", "m-review", "m-findings", "m-fix", "m-verdict", "m-pr"]);
  });

  it("nests an answer under its question", () => {
    const qa = group("qa");
    expect(qa.entries).toHaveLength(1);
    const entry = qa.entries[0];
    expect(entry.type).toBe("question");
    if (entry.type !== "question") return;
    expect(entry.question.id).toBe("e-2105");
    expect(entry.answer?.id).toBe("e-2106");
    expect(entry.answeredInSeconds).toBe(17);
  });

  it("nests a reply under the finding it answers", () => {
    const findings = group("findings");
    const second = findings.entries.find((item) => item.type === "finding" && item.event.id === "e-2121");
    expect(second?.type === "finding" && second.replies.map((item) => item.id)).toEqual(["e-2122"]);
    const first = findings.entries.find((item) => item.type === "finding" && item.event.id === "e-2120");
    expect(first?.type === "finding" && first.replies).toEqual([]);
  });

  it("links each finding to its fix round and to the verdict by the same reviewer", () => {
    const findings = group("findings");
    for (const entry of findings.entries) {
      expect(entry.type).toBe("finding");
      if (entry.type !== "finding") continue;
      expect(entry.fix).toEqual({ anchor: "m-fix", round: 1, sha: "410715b" });
      expect(entry.verdict?.event.author).toBe(entry.event.author);
      expect(entry.verdict?.event.verdict).toBe("pass");
      expect(entry.verdict?.anchor).toBe("m-verdict");
    }
  });

  it("leaves a finding unlinked while no fix answers it", () => {
    const open = events.filter((item) => item.id <= "e-2121");
    const finding = group("findings", buildStory(open)).entries[0];
    expect(finding.type === "finding" && finding.fix).toBeUndefined();
    expect(finding.type === "finding" && finding.verdict).toBeUndefined();
  });

  it("marks verdicts, findings, the PR and the merge as milestones that stand out", () => {
    const story = buildStory(events);
    const emphasised = story.groups.filter((item) => item.emphasis).map((item) => item.stage);
    expect(emphasised).toEqual(["findings", "verdict", "pr"]);
  });

  it("folds status lines into one chatter line per run with counts", () => {
    const review = group("review");
    const chatter = review.entries.filter((item) => item.type === "chatter");
    expect(chatter).toHaveLength(1);
    const line = chatter[0];
    expect(line.type === "chatter" && line.count).toBe(5);
    expect(line.type === "chatter" && line.summary).toBe("suite slot taking, suite slot free, review started ×2, usage note");
    expect(review.entries.some((item) => item.type === "message" && item.event.type === "status")).toBe(false);
  });

  it("keeps a delta review request after a fix inside the fix round", () => {
    const fix = group("fix");
    expect(fix.entries.some((item) => item.type === "message" && item.event.id === "e-2124")).toBe(true);
    expect(buildStory(events).groups.filter((item) => item.stage === "review")).toHaveLength(1);
  });

  it("ends a group's time range at its latest event, not its last id", () => {
    expect(group("pr").endAt).toBe("2026-12-04T00:20:00Z");
  });

  it("opens a numbered anchor when a stage repeats", () => {
    const again: BoardEvent[] = [
      ...events,
      { id: "e-2150", type: "review_verdict", at: "2026-12-04T00:50:00Z", author: "reviewer-claude-1", cause: "e-2124", sha: "410715b", verdict: "findings", text: "Late finding." },
      { id: "e-2151", type: "fix_ready", at: "2026-12-04T01:00:00Z", author: "codex-c2", cause: "e-2150", sha: "abc1234", text: "Round 2." },
    ];
    const story = buildStory(again);
    expect(story.groups.filter((item) => item.stage === "fix").map((item) => [item.anchor, item.title])).toEqual([
      ["m-fix", "Fix round 1"],
      ["m-fix-2", "Fix round 2"],
    ]);
  });

  it("keeps a superseding request in its own fix round when other milestones came between", () => {
    const again: BoardEvent[] = [
      ...events,
      { id: "e-2150", type: "review_request", at: "2026-12-04T01:00:00Z", author: "codex-a", cause: "e-2124", sha: "abc1234", text: "Rebased." },
    ];
    const fixes = buildStory(again).groups.filter((item) => item.stage === "fix");
    expect(fixes.map((item) => [item.anchor, item.title])).toEqual([
      ["m-fix", "Fix round 1"],
      ["m-fix-2", "Fix round 1"],
    ]);
  });

  it("treats a reply to an unknown event as an ordinary message", () => {
    const orphan: BoardEvent = { id: "e-2200", type: "post", at: "2026-12-04T02:00:00Z", author: "observer", cause: "e-9999", text: "Stray." };
    const story = buildStory([...events, orphan]);
    const last = story.groups[story.groups.length - 1].entries.at(-1);
    expect(last?.type === "message" && last.event.id).toBe("e-2200");
  });

  it("derives stage states for the header chips", () => {
    const story = buildStory(events);
    expect(story.chips.map((item) => [item.stage, item.state])).toEqual([
      ["brief", "done"],
      ["claim", "done"],
      ["qa", "done"],
      ["review", "done"],
      ["findings", "done"],
      ["fix", "done"],
      ["verdict", "done"],
      ["pr", "done"],
      ["merge", "todo"],
    ]);
    expect(story.done).toBe(8);
    expect(story.total).toBe(9);
  });

  it("flags open findings and skips stages a task never needed", () => {
    const open = buildStory(events.filter((item) => item.id <= "e-2121"));
    expect(open.chips.find((item) => item.stage === "findings")).toMatchObject({ state: "open", count: 2 });
    const clean = buildStory(events.filter((item) => item.type !== "review_verdict" || item.verdict === "pass").filter((item) => item.type !== "fix_ready"));
    expect(clean.chips.find((item) => item.stage === "findings")?.state).toBe("skipped");
    expect(clean.total).toBe(7);
  });
});

describe("findings link by review round", () => {
  const byId = (id: string, patch: Partial<BoardEvent>) => events.map((item) => (item.id === id ? { ...item, ...patch } : item));

  it("links the verdict on the fix request even when another reviewer gave it", () => {
    const story = buildStory(byId("e-2130", { author: "replacement-rev" }));
    const finding = group("findings", story).entries.find((item) => item.type === "finding" && item.event.id === "e-2120");
    expect(finding?.type === "finding" && finding.verdict?.event.id).toBe("e-2130");
  });

  it("links a findings verdict on the fix and chains the next fix round to it", () => {
    const again: BoardEvent[] = [
      ...byId("e-2131", { verdict: "findings", counts: { p1: 1 } }),
      { id: "e-2150", type: "fix_ready", at: "2026-12-04T01:00:00Z", author: "codex-c2", sha: "abc1234", cause: "e-2131", text: "Round 2." },
    ];
    const story = buildStory(again);
    const first = group("findings", story).entries.find((item) => item.type === "finding" && item.event.id === "e-2121");
    expect(first?.type === "finding" && first.verdict?.event).toMatchObject({ id: "e-2131", verdict: "findings" });
    const repeat = story.groups.filter((item) => item.stage === "findings")[1].entries[0];
    expect(repeat.type === "finding" && repeat.fix).toEqual({ anchor: "m-fix-2", round: 2, sha: "abc1234" });
    expect(repeat.type === "finding" && repeat.verdict).toBeUndefined();
  });

  it("does not match a verdict from an earlier request that shares the same commit and author", () => {
    const stale: BoardEvent = { id: "e-2119", type: "review_verdict", at: "2026-12-03T23:30:00Z", author: "security-claude-1", cause: "e-2108", sha: "410715b", verdict: "pass", text: "Old." };
    const story = buildStory([...events, stale]);
    const finding = group("findings", story).entries.find((item) => item.type === "finding" && item.event.id === "e-2120");
    expect(finding?.type === "finding" && finding.verdict?.event.id).toBe("e-2130");
  });
});

describe("workingNow", () => {
  const now = Date.parse("2026-12-04T05:00:00Z");
  const signal = (overrides: Partial<ActivitySignal>): ActivitySignal => ({
    agent: "codex-a",
    taskId: "T71",
    kind: "run_heartbeat",
    at: "2026-12-04T04:59:48Z",
    ...overrides,
  });

  it("shows an agent only from a fresh heartbeat on this task", () => {
    expect(workingNow([signal({})], "T71", now)).toEqual([{ agent: "codex-a", ageSeconds: 12, kind: "run_heartbeat" }]);
  });

  it("shows nobody without signals, with stale ones, or for another task", () => {
    expect(workingNow([], "T71", now)).toEqual([]);
    expect(workingNow([signal({ at: "2026-12-04T04:58:00Z" })], "T71", now)).toEqual([]);
    expect(workingNow([signal({ taskId: "T72" })], "T71", now)).toEqual([]);
  });

  it("ignores future or unparseable timestamps and unknown kinds", () => {
    expect(workingNow([signal({ at: "2026-12-04T05:10:00Z" })], "T71", now)).toEqual([]);
    expect(workingNow([signal({ at: "not a date" })], "T71", now)).toEqual([]);
    expect(workingNow([signal({ kind: "post" as ActivitySignal["kind"] })], "T71", now)).toEqual([]);
  });

  it("keeps the newest signal per agent", () => {
    const out = workingNow([signal({ at: "2026-12-04T04:59:20Z" }), signal({ at: "2026-12-04T04:59:55Z" })], "T71", now);
    expect(out).toEqual([{ agent: "codex-a", ageSeconds: 5, kind: "run_heartbeat" }]);
  });
});

describe("a close without merge", () => {
  const base = { at: "2026-12-06T01:00:00Z", author: "lead-a" };
  const closed: BoardEvent = { ...base, id: "e-90", type: "merge", text: "Closed without merge", reason: "" };
  const merged: BoardEvent = { ...base, id: "e-91", type: "merge", text: "Merged.", sha: "abc1234" };

  it("is titled and phrased as a close, not a merge", () => {
    expect(group("merge", buildStory([closed])).title).toBe("Closed without merge");
    expect(verbOf(closed)).toBe("closed");
  });

  it("labels the Merge chip as a close, not a merge", () => {
    expect(buildStory([closed]).chips.find((chip) => chip.stage === "merge")?.label).toBe("Closed without merge");
    expect(buildStory([merged]).chips.find((chip) => chip.stage === "merge")?.label).toBeUndefined();
  });

  it("keeps the merge wording when there is a SHA", () => {
    expect(group("merge", buildStory([merged])).title).toBe("Merged");
    expect(verbOf(merged)).toBe("merged");
  });
});
