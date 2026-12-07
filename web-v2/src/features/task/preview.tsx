import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import { TaskPage } from "./task-page";

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <TaskPage />
  </StrictMode>,
);
