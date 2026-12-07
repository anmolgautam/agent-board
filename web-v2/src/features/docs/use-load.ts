import { useEffect, useRef, useState } from "react";

export type Loaded<T> = { state: "loading" } | { state: "error" } | { state: "ready"; data: T };

/** Runs `load` when `key` changes and ignores results that arrive after a newer request. */
export function useLoad<T>(key: string, load: () => Promise<T>): Loaded<T> {
  const [result, setResult] = useState<{ key: string; value: Loaded<T> }>({ key, value: { state: "loading" } });
  useEffect(() => {
    let live = true;
    load().then(
      (data) => live && setResult({ key, value: { state: "ready", data } }),
      () => live && setResult({ key, value: { state: "error" } }),
    );
    return () => {
      live = false;
    };
    // `load` is a closure over `key`'s inputs; the key is the identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return result.key === key ? result.value : { state: "loading" };
}

/** Restores focus after a user-requested cursor page replaces its controls. */
export function useLoadedPageFocus(state: Loaded<unknown>["state"], first?: string) {
  const region = useRef<HTMLElement>(null);
  const requested = useRef(false);
  useEffect(() => {
    const target = region.current;
    if (!requested.current || state === "loading" || target === null) return;
    requested.current = false;
    (first === undefined ? target : target.querySelector<HTMLElement>(first) ?? target).focus();
  }, [state, first]);
  return {
    region: (element: HTMLElement | null) => { region.current = element; },
    requestFocus: () => { requested.current = true; },
  };
}
