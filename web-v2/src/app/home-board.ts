import { useEffect, useRef } from "react";
import { readStored, storeChoice } from "../shell-size";
import { navigate, type Route } from "./router";

/** What the choice needs to know about a project. A count that is not known counts as none. */
type Choice = { id: string; needs_you?: { count: number } | null };

const waiting = (board: Choice): number => board.needs_you?.count ?? 0;

/**
 * The project to open when the address names none: the last used one, unless nothing waits for the owner there
 * and something does elsewhere; then the one with the most.
 */
export function pickBoard(boards: readonly Choice[], last: string | null): string | undefined {
  const used = boards.find((board) => board.id === last);
  const most = Math.max(0, ...boards.map(waiting));
  const chosen = used !== undefined && (waiting(used) > 0 || most === 0) ? used : boards.find((board) => waiting(board) === most);
  return chosen?.id;
}

const LAST_USED = "ab-board";

/**
 * The project of an address that names none, chosen once: the page never moves to another project by itself.
 * `list` is every project the owner can see, empty until it is known. The choice is written into the address, so
 * that a reload stays there, unless there is only one project, or a task or a document, which has its own.
 */
export function useHomeBoard(route: Route, list: readonly Choice[]): string | undefined {
  const home = useRef<string | undefined>(undefined);
  if (route.board !== null) {
    if (list.some((board) => board.id === route.board)) home.current = route.board;
  } else if (home.current === undefined) home.current = pickBoard(list, readStored(LAST_USED));
  const board = home.current;
  const bare = route.board === null && route.taskId === null && route.view !== "docs" && list.length > 1;
  useEffect(() => {
    if (bare && board !== undefined) navigate({ ...route, board }, { replace: true });
  }, [bare, board, route]);
  return board;
}

/** Keeps the project on the screen as the last used one, when it is one that the owner can see. */
export function useLastBoard(board: string | undefined, list: readonly Choice[]): void {
  const known = list.some(({ id }) => id === board);
  useEffect(() => { if (known && board !== undefined) storeChoice(LAST_USED, board); }, [known, board]);
}
