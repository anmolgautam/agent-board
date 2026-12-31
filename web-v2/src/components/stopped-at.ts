import { createContext, useContext } from "react";

const StoppedAt = createContext<Date | null>(null);
/** Set while the board does not answer, to when the page was read. Null: the board answers. */
export const Stopped = StoppedAt.Provider;

/**
 * When what the page shows was read, while the board does not answer; else null. The page then says once that the
 * board has stopped: a view keeps its rows, speaks of them in the past and adds no failure text of its own.
 */
export const useStoppedAt = (): Date | null => useContext(StoppedAt);
