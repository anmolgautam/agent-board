import { StrictMode, useCallback, useMemo, useState, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import "./preview.css";
import type { PublicEvent } from "../../data";
import { ActivityTimeline } from "./activity-view";
import { at, ev, mockStory, NOW, TASKS } from "./fixtures";
import { mergePages, type ActivityTask } from "./timeline";

/** Stand-in for U4's five-dot glyph, from the task state. Preview only. */
const BEAT: Partial<Record<ActivityTask["state"], number>> = { ready: 0, building: 2, fixing: 2, in_review: 3, passed_review: 3 };

function Glyph({ task }: { task: ActivityTask }): ReactElement {
  if (task.state === "done") return <span className="pv-mini full" aria-hidden="true">{[0, 1, 2, 3, 4].map((i) => <i key={i} />)}</span>;
  const beat = BEAT[task.state] ?? 0;
  return (
    <span className="pv-mini" aria-hidden="true">
      {[0, 1, 2, 3, 4].map((i) => <i key={i} className={i < beat ? "d" : i === beat ? "c" : ""} />)}
    </span>
  );
}

const OLDER: PublicEvent[] = [
  ev("post", null, at(18, 10, 9), { text: "Release notes drafted for the owner page." }, "claude-lead"),
  ev("post", null, at(18, 2, 9), { text: "Two agents idle; picking up the review queue." }, "codex-coordinator"),
  ev("post", "T260", at(17, 40, 9), { text: "Task facts not loaded yet: the title falls back to the T-number." }, "grok-builder"),
  ev("claim", "T260", at(17, 31, 9), {}, "grok-builder"),
  ev("post", "T151", at(16, 30, 9), { text: "Repro on a closed lid: two wake events 40 ms apart." }, "codex-builder"),
  ev("claim", "T151", at(15, 2, 9), {}, "codex-builder"),
  ev("task.done", "T245", at(11, 12, 9), { merged_commit: "77c0a1e2bb" }, "claude-lead"),
];

function Preview(): ReactElement {
  const [pages, setPages] = useState<PublicEvent[][]>([mockStory()]);
  const [loading, setLoading] = useState(false);
  const onLoadOlder = useCallback(() => {
    setLoading(true);
    window.setTimeout(() => {
      setPages((current) => [...current, OLDER]);
      setLoading(false);
    }, 400);
  }, []);
  const events = useMemo(() => mergePages(pages), [pages]);
  return (
    <div className="pv-scroll">
      <ActivityTimeline
        events={events}
        tasks={TASKS}
        now={NOW}
        hasMore={pages.length === 1}
        loadingOlder={loading}
        onLoadOlder={onLoadOlder}
        leading={(task) => <Glyph task={task} />}
      />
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
