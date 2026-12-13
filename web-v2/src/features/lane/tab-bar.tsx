import { useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { Link, type Route } from "../../app/router";
import { Glyph } from "./glyphs";
import { filterFrom } from "./model";
import "./lane.css";

type Props = {
  route: Route;
  /** The Needs you count, for the badge. `null` while unknown: no badge. */
  needsCount: number | null;
  /** The theme control, inside More. */
  theme: ReactNode;
};

/** More: Agents, Dashboard and the theme. Escape or a press outside closes it and focus returns to the button. */
function More({ current, theme }: { current: boolean; theme: ReactNode }): ReactElement {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>("[role='menuitem']")?.focus();
    const onDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [open]);
  const close = () => {
    setOpen(false);
    button.current?.focus();
  };
  return (
    <>
      <button
        ref={button}
        type="button"
        className="ab-tab"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-current={current ? "page" : undefined}
        onClick={() => setOpen(!open)}
      >
        <Glyph name="agents" />
        More
      </button>
      {open ? (
        <div
          ref={menu}
          role="menu"
          aria-label="More"
          className="ab-more"
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            close();
          }}
        >
          <Link role="menuitem" to={{ view: "agents" }} onClick={() => setOpen(false)}>
            <Glyph name="agents" />
            Agents
          </Link>
          <Link role="menuitem" to={{ view: "dashboard" }} onClick={() => setOpen(false)}>
            <Glyph name="dash" />
            Dashboard
          </Link>
          <div className="ab-more-theme">
            <span>Theme</span>
            {theme}
          </div>
        </div>
      ) : null}
    </>
  );
}

/** The phone's only navigation: Workspace, Needs you, Activity, Tasks, More. Every tab is a URL. */
export function TabBar({ route, needsCount, theme }: Props): ReactElement {
  const filter = route.view === "all" ? filterFrom(route.viewQuery) : null;
  const tab = (on: boolean) => (on ? "page" : undefined);
  return (
    <nav aria-label="Tabs" className="ab-tabbar">
      <Link to={{ view: "workspace" }} className="ab-tab" aria-current={tab(route.view === "workspace")}>
        <Glyph name="work" />
        Workspace
      </Link>
      <Link to={{ view: "all", viewQuery: "group=needs_you" }} className="ab-tab" aria-current={tab(filter === "needs_you")}>
        <Glyph name="inbox" />
        Needs you
        {needsCount !== null && needsCount > 0 ? <span className="ab-badge">{needsCount}</span> : null}
      </Link>
      <Link to={{ view: "activity" }} className="ab-tab" aria-current={tab(route.view === "activity")}>
        <Glyph name="pulse" />
        Activity
      </Link>
      <Link to={{ view: "all" }} className="ab-tab" aria-current={tab(route.view === "all" && filter !== "needs_you")}>
        <Glyph name="list" />
        Tasks
      </Link>
      <More current={route.view === "agents" || route.view === "dashboard"} theme={theme} />
    </nav>
  );
}
