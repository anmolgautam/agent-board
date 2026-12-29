import { useEffect, useId, useRef, useState, type ReactElement, type ReactNode } from "react";
import { Link, type Route } from "../../app/router";
import { DESKTOP_QUERY } from "../../app/use-narrow";
import { Glyph } from "./glyphs";
import { isNeeds, NEEDS, needsLink } from "../needs/anchors";
import { viewLink } from "./lane";
import { countLabel } from "./model";
import "./lane.css";

type Props = {
  route: Route;
  /** The Needs you count, for the badge. `null` while unknown: no badge. */
  needsCount: number | null;
  /** The count is a lower bound. */
  needsMore?: boolean;
  /** The theme control, inside More. `null`: none here (the layout shows it elsewhere). */
  theme: ReactNode;
  /** The board choices, inside More: the phone's only board picker. */
  boards?: ReactNode;
  /** Another board needs the owner: a dot on More, where the boards are. */
  elsewhere?: boolean;
};

/**
 * More: Agents, Dashboard and the theme, as a disclosure of plain links and buttons (Tab moves through them).
 * It closes when focus leaves it, on a press outside, on Escape (focus returns to the button) and when the
 * layout turns desktop, so a hidden panel never lingers.
 */
function More({ current, theme, boards, elsewhere }: { current: boolean; theme: ReactNode; boards?: ReactNode; elsewhere?: boolean }): ReactElement {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  useEffect(() => {
    if (!open) return;
    wrap.current?.querySelector<HTMLElement>(".ab-more a")?.focus();
    const onDown = (event: PointerEvent) => {
      if (!wrap.current?.contains(event.target as Node)) setOpen(false);
    };
    const desktop = typeof matchMedia === "function" ? matchMedia(DESKTOP_QUERY) : null;
    const onWide = () => {
      if (desktop?.matches) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    desktop?.addEventListener("change", onWide);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      desktop?.removeEventListener("change", onWide);
    };
  }, [open]);
  return (
    <div
      ref={wrap}
      className="ab-tabcell"
      onBlur={(event) => {
        if (!wrap.current?.contains(event.relatedTarget as Node | null)) setOpen(false);
      }}
      onClick={(event) => {
        // A board choice navigates; the panel closes like a link would.
        if ((event.target as Element).closest("[data-closes]") !== null) setOpen(false);
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        event.preventDefault();
        setOpen(false);
        button.current?.focus();
      }}
    >
      <button
        ref={button}
        type="button"
        className="ab-tab"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-current={current ? "page" : undefined}
        aria-label={elsewhere ? "More, another board needs you" : undefined}
        onClick={() => setOpen(!open)}
      >
        <Glyph name="agents" />
        More
        {elsewhere ? <span className="ln-elsewhere" /> : null}
      </button>
      {open ? (
        <div id={panelId} role="group" aria-label="More" className="ab-more">
          <Link to={viewLink("agents")} onClick={() => setOpen(false)}>
            <Glyph name="agents" />
            Agents
          </Link>
          <Link to={viewLink("dashboard")} onClick={() => setOpen(false)}>
            <Glyph name="dash" />
            Dashboard
          </Link>
          {boards ? <div className="ab-more-boards">{boards}</div> : null}
          {theme ? (
            <div className="ab-more-theme">
              <span>Theme</span>
              {theme}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** The Dashboard opens with Needs you at its top; a page that was scrolled down goes back there. */
const showNeeds = () => {
  const main = document.querySelector(".ab-main");
  if (main !== null) main.scrollTop = 0;
};

/** The phone's only navigation: Workspace, Needs you, Activity, Tasks, More. Every tab is a URL. */
export function TabBar({ route, needsCount, needsMore, theme, boards, elsewhere }: Props): ReactElement {
  // The Dashboard is two pages here: its list, as a tab, and the whole of it, under More.
  const needs = route.view === "dashboard" && isNeeds(route.hash);
  const tab = (on: boolean) => (on ? "page" : undefined);
  return (
    <nav aria-label="Tabs" className="ab-tabbar">
      <Link to={viewLink("workspace")} className="ab-tab" aria-current={tab(route.view === "workspace")}>
        <Glyph name="work" />
        Workspace
      </Link>
      <Link to={needsLink(NEEDS)} className="ab-tab" onClick={showNeeds} aria-current={tab(needs)}>
        <Glyph name="inbox" />
        Needs you
        {needsCount !== null && (needsCount > 0 || needsMore) ? <span className="ab-badge">{countLabel(needsCount, needsMore)}</span> : null}
      </Link>
      <Link to={viewLink("activity")} className="ab-tab" aria-current={tab(route.view === "activity")}>
        <Glyph name="pulse" />
        Activity
      </Link>
      <Link to={viewLink("all")} className="ab-tab" aria-current={tab(route.view === "all")}>
        <Glyph name="list" />
        Tasks
      </Link>
      <More current={route.view === "agents" || (route.view === "dashboard" && !needs)} theme={theme} boards={boards} elsewhere={elsewhere} />
    </nav>
  );
}
