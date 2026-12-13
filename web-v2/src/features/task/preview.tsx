import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import "./preview.css";
import t251 from "./fixture/t251.json";
import t71 from "./fixture/t71.json";
import { exactTrail, noMergeTrail, unknownTrail } from "./fixture/review-trail";
import { createFixtureSource } from "./source";
import { TaskPage } from "./task-page";
import type { TaskSnapshot } from "./types";

const source = createFixtureSource(t71 as TaskSnapshot, t251 as TaskSnapshot, exactTrail, unknownTrail, noMergeTrail);
const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
// A blank lane stands in for the shell's 288 px lane, so the page is seen at its real width.
createRoot(root).render(
  <StrictMode>
    <div className="preview-frame">
      <aside className="preview-lane" aria-hidden="true" />
      <TaskPage source={source} />
    </div>
  </StrictMode>,
);
