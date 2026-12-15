import { StrictMode, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import "./preview.css";
import { createFixtureAdapter, DataProvider, type EventPage, type PublicEvent, type ReadAdapter } from "../../data";
import { ActivityView } from "./index";
import { at, ev, mockStory, NOW } from "./fixtures";

// Screenshot page only, not part of the app build: the real ActivityView over the real data layer, with an
// activity read that serves the mock's story (moved to the viewer's clock) and one older page.

const OLDER: PublicEvent[] = [
  ev("post", null, at(18, 10, 9), { text: "Release notes drafted for the owner page." }, "claude-lead"),
  ev("post", null, at(18, 2, 9), { text: "Two agents idle; picking up the review queue." }, "codex-coordinator"),
  ev("post", "T260", at(17, 40, 9), { text: "Task facts not loaded yet: the title falls back to the T-number." }, "grok-builder"),
  ev("claim", "T260", at(17, 31, 9), {}, "grok-builder"),
  ev("post", "T151", at(16, 30, 9), { text: "Repro on a closed lid: two wake events 40 ms apart." }, "codex-builder"),
  ev("claim", "T151", at(15, 2, 9), {}, "codex-builder"),
  ev("task.done", "T245", at(11, 12, 9), { merged_commit: "77c0a1e2bb" }, "claude-lead"),
];

const shift = Date.now() - NOW;
const moved = (events: PublicEvent[]) => events.map((event) => ({ ...event, created_at: new Date(Date.parse(event.created_at) + shift).toISOString() }));
const pages: Record<string, EventPage> = {
  head: { items: moved(mockStory()), next_cursor: "older" },
  older: { items: moved(OLDER), next_cursor: null },
};
const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const adapter: ReadAdapter = {
  ...createFixtureAdapter(),
  activity: async (query) => {
    await delay(query?.before === undefined ? 0 : 400);
    return pages[query?.before ?? "head"] ?? { items: [], next_cursor: null };
  },
};

function Preview(): ReactElement {
  return (
    <div className="pv-scroll">
      <DataProvider adapter={adapter}>
        <ActivityView board="agent-board" />
      </DataProvider>
    </div>
  );
}

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <Preview />
  </StrictMode>,
);
