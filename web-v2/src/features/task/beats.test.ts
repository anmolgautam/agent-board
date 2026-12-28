import { describe, expect, it } from "vitest";
import type { TaskDetail, TaskState } from "./api-types";
import { BEATS, BEAT_OF_STAGE, pageBeats, rowProgress } from "./beats";
import fixture from "./fixture/t71.json";
import { buildStory } from "./story-model";
import { STAGES, type BoardEvent, type TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;
const detail = (patch: Partial<TaskDetail>): TaskDetail => ({ ...(snapshot.detail as TaskDetail), ...patch });

describe("five beats group the nine stages for display", () => {
  it("maps every stage to the spec's beat", () => {
    expect(BEATS).toEqual(["brief", "claim", "build", "review", "merge"]);
    expect(STAGES.map((stage) => `${stage}:${BEAT_OF_STAGE[stage]}`)).toEqual([
      "brief:brief",
      "claim:claim",
      "qa:build",
      "review:review",
      "findings:build",
      "fix:build",
      "verdict:review",
      "pr:merge",
      "merge:merge",
    ]);
  });
});

describe("row progress comes from the state alone", () => {
  const states = (state: TaskState, ownerNext = false) => rowProgress(state, ownerNext).beats.join(" ");

  it("maps each state to its current beat", () => {
    expect(states("ready")).toBe("current upcoming upcoming upcoming upcoming");
    expect(states("building")).toBe("done done current upcoming upcoming");
    expect(states("fixing")).toBe("done done current upcoming upcoming");
    expect(states("blocked_owner")).toBe("done done current upcoming upcoming");
    expect(states("stale")).toBe("done current upcoming upcoming upcoming");
    expect(states("in_review")).toBe("done done done current upcoming");
    expect(states("passed_review")).toBe("done done done current upcoming");
    expect(states("done")).toBe("done done done done done");
  });

  it("marks owner next, a finished line and a cancelled line", () => {
    expect(rowProgress("blocked_owner", true).tone).toBe("owner");
    expect(rowProgress("building").tone).toBe("normal");
    expect(rowProgress("done").tone).toBe("complete");
    expect(rowProgress("cancelled").tone).toBe("muted");
    expect(rowProgress("done", true).tone).toBe("complete");
  });
});

describe("page beats", () => {
  const story = buildStory(snapshot.events);

  it("fills to the state's beat, links each beat to its first milestone and states real facts", () => {
    const beats = pageBeats({ detail: detail({}), story, events: snapshot.events, timeZone: "UTC" });
    expect(beats.tone).toBe("normal");
    expect(beats.nodes.map((node) => `${node.beat}:${node.state}`)).toEqual([
      "brief:done",
      "claim:done",
      "build:done",
      "review:current",
      "merge:upcoming",
    ]);
    expect(beats.nodes.map((node) => node.anchor)).toEqual(["m-brief", "m-claim", "m-qa", "m-review", "m-pr"]);
    expect(beats.nodes[0].fact).toEqual({ text: "23:11", mono: true });
    expect(beats.nodes[2].fact).toEqual({ text: "1 fix round" });
    expect(beats.nodes[3].fact).toEqual({ text: "Passed" });
    expect(beats.nodes[4].fact).toEqual({ text: "observer" });
  });

  it("reads You on the current node when an owner decision is open", () => {
    const open = detail({
      state: "blocked_owner",
      open_decisions: [{ decision_id: "D-12", event_id: "e-9", options: [], question: "Ship it?", recommendation: "" }],
    });
    const beats = pageBeats({ detail: open, story, events: snapshot.events });
    expect(beats.tone).toBe("owner");
    const current = beats.nodes.find((node) => node.state === "current");
    expect(current?.beat).toBe("merge");
    expect(current?.fact).toEqual({ text: "Your decision", short: "You", owner: true });
  });

  it("keeps the furthest beat reached when an owner decision pauses the task after review", () => {
    const ask: BoardEvent = { id: "e-2145", type: "ask", at: "2026-12-04T00:30:00Z", author: "observer", ref: "D-12", toOwner: true, text: "Ship it?" };
    const events = [...snapshot.events.filter((event) => event.id < "e-2140"), ask];
    const open = detail({
      state: "blocked_owner",
      open_decisions: [{ decision_id: "D-12", event_id: "e-2145", options: [], question: "Ship it?", recommendation: "" }],
    });
    const beats = pageBeats({ detail: open, story: buildStory(events), events });
    expect(beats.nodes.map((node) => node.state)).toEqual(["done", "done", "done", "current", "upcoming"]);
    expect(beats.nodes[3].fact).toEqual({ text: "Your decision", short: "You", owner: true });
  });

  it("pauses an owner decision at the latest beat the work reached, from ready or from fixing", () => {
    const ask = (id: string): BoardEvent => ({ id, type: "ask", at: "2026-12-04T00:30:00Z", author: "observer", ref: "D-12", toOwner: true, text: "Ship it?" });
    const blocked = (eventId: string) =>
      detail({ state: "blocked_owner", open_decisions: [{ decision_id: "D-12", event_id: eventId, options: [], question: "Ship it?", recommendation: "" }] });
    // From ready: nothing claimed yet, so the brief is where it waits.
    const fresh = [snapshot.events[0], ask("e-2190")];
    expect(pageBeats({ detail: blocked("e-2190"), story: buildStory(fresh), events: fresh }).nodes.map((node) => node.state)).toEqual([
      "current", "upcoming", "upcoming", "upcoming", "upcoming",
    ]);
    // From fixing: findings sent the work back to Build, past the earlier review.
    const fixing = [...snapshot.events.filter((event) => event.id <= "e-2122"), ask("e-2190")];
    expect(pageBeats({ detail: blocked("e-2190"), story: buildStory(fixing), events: fixing }).nodes.map((node) => node.state)).toEqual([
      "done", "done", "current", "upcoming", "upcoming",
    ]);
  });

  it("pauses on the workflow, not the display milestone: an assignment is no claim, a resubmitted fix is in Review", () => {
    const ask = (id: string): BoardEvent => ({ id, type: "ask", at: "2026-12-04T00:30:00Z", author: "observer", ref: "D-12", toOwner: true, text: "Ship it?" });
    const blocked = (eventId: string) =>
      detail({ state: "blocked_owner", open_decisions: [{ decision_id: "D-12", event_id: eventId, options: [], question: "Ship it?", recommendation: "" }] });
    const states = (events: BoardEvent[], eventId: string) => pageBeats({ detail: blocked(eventId), story: buildStory(events), events }).nodes.map((node) => node.state);
    const assigned: BoardEvent = { id: "e-2102", type: "claim", at: "2026-12-03T23:11:00Z", author: "observer", namedAgents: ["codex-a", "rev-a"], text: "Assigned." };
    expect(states([snapshot.events[0], assigned, ask("e-2190")], "e-2190")).toEqual(["current", "upcoming", "upcoming", "upcoming", "upcoming"]);
    const resubmitted = [...snapshot.events.filter((event) => event.id <= "e-2124"), ask("e-2190")];
    expect(states(resubmitted, "e-2190")).toEqual(["done", "done", "done", "current", "upcoming"]);
  });

  it("counts one fix round once, even when a superseding request splits it on the page", () => {
    const events: BoardEvent[] = [
      ...snapshot.events.filter((event) => event.id <= "e-2124"),
      { id: "e-2128", type: "claim", at: "2026-12-04T00:00:00Z", author: "observer", namedAgents: ["codex-a", "rev-b"], text: "Assigned." },
      { id: "e-2129", type: "review_request", at: "2026-12-04T00:01:00Z", author: "codex-a", cause: "e-2124", sha: "abc1234", text: "Rebased." },
    ];
    const story = buildStory(events);
    expect(story.groups.filter((group) => group.stage === "fix")).toHaveLength(2);
    const beats = pageBeats({ detail: detail({ state: "in_review", next_to_act: "rev-b", current_verdict: null, review_request_id: "e-2129" }), story, events });
    expect(beats.nodes[2].fact).toEqual({ text: "1 fix round" });
  });

  it("takes a close without merge from the served close basis before its event arrives", () => {
    const beats = pageBeats({ detail: detail({ state: "done", next_to_act: null, close_basis: "closed_unmerged" }), story, events: snapshot.events });
    expect(beats.tone).toBe("closed");
    expect(pageBeats({ detail: detail({ state: "done", next_to_act: null, close_basis: "merge_verified" }), story, events: snapshot.events }).tone).toBe("complete");
  });

  it("states Build's fix rounds, never a commit count the board does not serve", () => {
    const first = snapshot.events.filter((event) => event.id <= "e-2108");
    const beats = pageBeats({ detail: detail({ state: "in_review", next_to_act: "reviewer-claude-1", current_verdict: null, review_request_id: "e-2108" }), story: buildStory(first), events: first });
    expect(beats.nodes[2].fact).toBeUndefined();
  });

  it("shows a complete line with the merge SHA for a merged task", () => {
    const merged: BoardEvent = { id: "e-2150", type: "merge", at: "2026-12-04T01:00:00Z", author: "observer", sha: "54bddf8", text: "Merged." };
    const events = [...snapshot.events, merged];
    const beats = pageBeats({ detail: detail({ state: "done", next_to_act: null }), story: buildStory(events), events });
    expect(beats.tone).toBe("complete");
    expect(beats.nodes.every((node) => node.state === "done")).toBe(true);
    expect(beats.nodes[4].fact).toEqual({ text: "54bddf8", mono: true, commit: "54bddf8" });
  });

  it("states the served merge SHA when the merge event is not in the loaded history", () => {
    const beats = pageBeats({ detail: detail({ state: "done", next_to_act: null, close_basis: "merge_verified", merged_commit: "54bddf8aa11" }), story, events: snapshot.events });
    expect(beats.tone).toBe("complete");
    expect(beats.nodes[4].fact).toEqual({ text: "54bddf8", mono: true, commit: "54bddf8aa11" });
  });

  it("takes the owner tone from the served owner_next, not from the decision list", () => {
    const decision = { decision_id: "D-12", event_id: "e-2150", options: [], question: "Ship it?", recommendation: "" };
    const open = pageBeats({ detail: detail({ state: "blocked_owner", open_decisions: [decision], owner_next: true }), story, events: snapshot.events });
    expect(open.tone).toBe("owner");
    const served = pageBeats({ detail: detail({ state: "blocked_owner", open_decisions: [decision], owner_next: false }), story, events: snapshot.events });
    expect(served.tone).toBe("normal");
    expect(served.nodes.some((node) => node.fact?.owner === true)).toBe(false);
  });

  it("shows a complete but muted line that says Closed for a close without merge", () => {
    const closed: BoardEvent = { id: "e-2150", type: "merge", at: "2026-12-04T01:00:00Z", author: "observer", reason: "", text: "Closed without merge" };
    const events = [...snapshot.events, closed];
    const beats = pageBeats({ detail: detail({ state: "done", next_to_act: null }), story: buildStory(events), events });
    expect(beats.tone).toBe("closed");
    expect(beats.nodes.every((node) => node.state === "done")).toBe(true);
    expect(beats.nodes[4].fact).toEqual({ text: "Closed" });
  });

  it("shows a muted line that says Cancelled for a cancelled task", () => {
    const events = snapshot.events.slice(0, 4);
    const beats = pageBeats({ detail: detail({ state: "cancelled", next_to_act: null }), story: buildStory(events), events });
    expect(beats.tone).toBe("muted");
    expect(beats.nodes.map((node) => node.state)).toEqual(["done", "done", "upcoming", "upcoming", "upcoming"]);
    expect(beats.nodes[4].fact).toEqual({ text: "Cancelled" });
  });

  it("reads the current review from the detail, never an older verdict in history", () => {
    // A passed; B is sent for review. History still holds A's pass, the detail has no verdict yet.
    const resubmit: BoardEvent = { id: "e-2150", type: "review_request", at: "2026-12-04T01:00:00Z", author: "codex-a", sha: "b2b2b2b", text: "Sent for review." };
    const events = [...snapshot.events, resubmit];
    const inReview = detail({ state: "in_review", next_to_act: "rev-new", review_request_id: "e-2150", current_verdict: null });
    const beats = pageBeats({ detail: inReview, story: buildStory(events), events });
    expect(beats.nodes[3]).toMatchObject({ beat: "review", state: "current", fact: { text: "rev-new" } });
    // A stale verdict for another request reads as no verdict too.
    const stale = detail({ state: "in_review", next_to_act: "rev-new", review_request_id: "e-2150" });
    expect(pageBeats({ detail: stale, story: buildStory(events), events }).nodes[3].fact).toEqual({ text: "rev-new" });
    // The served verdict for the active request reads as its result, even before history holds it.
    const unloaded = events.filter((event) => event.type !== "review_verdict");
    const passed = detail({ state: "passed_review", review_request_id: "e-2150", current_verdict: { ...snapshot.detail.current_verdict!, cause_id: "e-2150", payload: { commit: "b2b2b2b", result: "pass", text: "ok" } } });
    expect(pageBeats({ detail: passed, story: buildStory(unloaded), events: unloaded }).nodes[3].fact).toEqual({ text: "Passed" });
  });

  it("names who acts on the current beat when history has no fact for it", () => {
    const events = snapshot.events.slice(0, 3);
    const beats = pageBeats({ detail: detail({ state: "building", next_to_act: "codex-a" }), story: buildStory(events), events });
    expect(beats.nodes[2]).toMatchObject({ beat: "build", state: "current", fact: { text: "codex-a" } });
    expect(beats.nodes[2].anchor).toBeUndefined();
  });
});
