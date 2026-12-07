import type { View } from "../../app/router";
import type { IconName } from "../../components/icon";

// Enable after mounting the Docs page in the shell.
const SHOW_DOCS = false;
const all: { view: View; label: string; icon: IconName }[] = [
  { view: "workspace", label: "Workspace", icon: "msg" },
  { view: "dashboard", label: "Dashboard", icon: "grid" },
  { view: "agents", label: "Agents", icon: "users" },
  { view: "docs", label: "Docs", icon: "book" },
];
export const VIEWS = all.filter(({ view }) => view !== "docs" || SHOW_DOCS);
