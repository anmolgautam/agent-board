import { useEffect, useState } from "react";

/** What an element needs so that Escape closes a tip which CSS opens on hover and focus. Spread `props` on the wrapper. */
export function useTip() {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const active = hovered || focused;
  useEffect(() => {
    if (!active) return;
    const onKey = (event: KeyboardEvent): void => { if (event.key === "Escape") setDismissed(true); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [active]);
  return {
    "data-tip": "",
    "data-dismissed": dismissed ? "" : undefined,
    onPointerEnter: () => { setHovered(true); setDismissed(false); },
    onPointerLeave: () => setHovered(false),
    onFocus: () => { setFocused(true); setDismissed(false); },
    onBlur: () => setFocused(false),
  };
}
