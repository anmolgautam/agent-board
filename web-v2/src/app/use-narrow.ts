import { useEffect, useState } from "react";

/** The one shell switch: the desktop layout starts here; below it the lane hides behind the tab bar. */
export const DESKTOP_MIN = 1024;
/** The phone and tablet side of the switch. */
export const PHONE_QUERY = `(max-width: ${DESKTOP_MIN - 1}px)`;
/** The desktop side of the switch. */
export const DESKTOP_QUERY = `(min-width: ${DESKTOP_MIN}px)`;

/** The phone layout (≤ 1023 px): the lane hides and the tab bar takes over. Follows the window as it resizes. */
export function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => typeof matchMedia === "function" && matchMedia(PHONE_QUERY).matches);
  useEffect(() => {
    if (typeof matchMedia !== "function") return;
    const media = matchMedia(PHONE_QUERY);
    const apply = () => setNarrow(media.matches);
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, []);
  return narrow;
}
