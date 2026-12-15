import { useEffect, useState } from "react";

const PHONE = "(max-width: 1023px)";

/** The phone layout (≤ 1023 px): the lane hides and the tab bar takes over. Follows the window as it resizes. */
export function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => typeof matchMedia === "function" && matchMedia(PHONE).matches);
  useEffect(() => {
    if (typeof matchMedia !== "function") return;
    const media = matchMedia(PHONE);
    const apply = () => setNarrow(media.matches);
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, []);
  return narrow;
}
