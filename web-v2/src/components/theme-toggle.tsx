import { useEffect, useState, type ReactElement } from "react";
import { Icon, type IconName } from "./icon";

type Mode = "light" | "dark" | "system";

const MODES: { mode: Mode; label: string; icon: IconName | "auto" }[] = [
  { mode: "light", label: "Light", icon: "sun" },
  { mode: "dark", label: "Dark", icon: "moon" },
  { mode: "system", label: "System", icon: "auto" },
];

/** System, as the mock draws it: a circle half filled, light and dark at once. */
function AutoIcon(): ReactElement {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.3} aria-hidden="true" className="h-3.5 w-3.5">
      <circle cx="8" cy="8" r="5.75" />
      <path d="M8 2.25v11.5" />
      <path d="M8 2.25a5.75 5.75 0 0 1 0 11.5z" fill="currentColor" stroke="none" />
    </svg>
  );
}

function themeMode(): Mode {
  const stored = document.documentElement.dataset.theme;
  return stored === "light" || stored === "dark" ? stored : "system";
}

const THEME_CHANGE = "agent-board:theme-change";

export function setBoardTheme(mode: Mode): void {
  const dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.dataset.theme = mode;
  try {
    localStorage.setItem("ab-theme", mode);
  } catch (error) {
    void error;
  }
  window.dispatchEvent(new Event(THEME_CHANGE));
}

/** Light, dark or system, remembered per browser. `theme-init.js` applies it before first paint. */
export function ThemeToggle(): ReactElement {
  const [mode, setMode] = useState<Mode>(themeMode);
  useEffect(() => {
    const media = matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      if (document.documentElement.dataset.theme === "system") setBoardTheme("system");
    };
    const sync = () => setMode(themeMode());
    media.addEventListener("change", onChange);
    window.addEventListener(THEME_CHANGE, sync);
    return () => {
      media.removeEventListener("change", onChange);
      window.removeEventListener(THEME_CHANGE, sync);
    };
  }, []);
  return (
    <div role="group" aria-label="Theme" className="seg flex items-center gap-0.5">
      {MODES.map((item) => (
        <button
          key={item.mode}
          type="button"
          aria-label={item.label}
          aria-pressed={mode === item.mode}
          className="grid h-6 w-7 place-items-center"
          onClick={() => setBoardTheme(item.mode)}
        >
          {item.icon === "auto" ? <AutoIcon /> : <Icon name={item.icon} className="h-3.5 w-3.5" />}
        </button>
      ))}
    </div>
  );
}
