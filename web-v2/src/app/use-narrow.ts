import { useEffect, useState } from "react";

/** The one shell switch: at 1023 px and below the lane hides and the phone tab bar takes over. */
export const PHONE_QUERY = "(max-width: 1023px)";
/** The same switch seen from the desktop side. */
export const DESKTOP_QUERY = "(min-width: 1024px)";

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
