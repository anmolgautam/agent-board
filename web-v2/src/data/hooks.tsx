import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore,
  type ReactNode,
} from "react";
import { createDataCache, type ReadSnapshot, type Resource } from "./cache";
import { createCommitLinks, type CommitAnswer } from "./commit-links";
import { createFixtureAdapter } from "./fixtures";
import { browserLivePlatform, startLiveClient, type LivePlatform } from "./live";
import { eventNumber, type StreamStatus } from "./stream-types";
import type { LaneView, PageQuery, ReadAdapter, ScopeQuery, TasksQuery } from "./types";

const fixture = createFixtureAdapter();
const defaultCache = createDataCache();
const linksOf = (adapter: ReadAdapter, signOut?: () => void) => createCommitLinks((board, commits) => adapter.commitLinks(board, commits), signOut);
const DataContext = createContext({ adapter: fixture, cache: defaultCache, links: linksOf(fixture) });
const StreamContext = createContext<StreamStatus>("off");

interface DataProviderProps {
  children: ReactNode;
  /** Keep this reference stable for the lifetime of the provider. */
  adapter?: ReadAdapter;
  /** Enable once the S2 endpoint is available on the same origin. */
  live?: boolean;
  /** Keep an injected platform reference stable. */
  platform?: LivePlatform;
  onUnauthorized?: () => void;
}

/** Share one tab cache across screens and optionally join the live stream. */
export function DataProvider({ children, adapter = fixture, live = false, platform, onUnauthorized }: DataProviderProps) {
  const [status, setStatus] = useState<StreamStatus>("off");
  const onUnauthorizedRef = useRef(onUnauthorized);
  const stopLive = useRef<() => void>(undefined);
  useEffect(() => {
    onUnauthorizedRef.current = onUnauthorized;
  }, [onUnauthorized]);
  const context = useMemo(() => {
    const cache = createDataCache(() => {
      stopLive.current?.();
      setStatus("unauthorized");
      if (onUnauthorizedRef.current) onUnauthorizedRef.current();
      else if (typeof window !== "undefined") window.location.replace("/login-required");
    }, typeof document === "undefined" || document.visibilityState === "visible");
    return { adapter, cache, links: linksOf(adapter, cache.signOut) };
  }, [adapter]);

  useEffect(() => {
    const { cache } = context;
    const setVisibility = () => cache.setVisible(document.visibilityState === "visible");
    if (typeof document !== "undefined") {
      setVisibility();
      document.addEventListener("visibilitychange", setVisibility);
    }
    if (live) {
      stopLive.current = startLiveClient({
        platform: platform ?? browserLivePlatform(),
        bootstrap: (signal) => adapter.bootstrap(signal),
        session: (signal) => adapter.session(signal),
        invalidate: cache.invalidate,
        reset: cache.reset,
        poll: (scope) => cache.refresh(undefined, scope === "presence" ? "presence" : undefined),
        status: setStatus,
        unauthorized: cache.signOut,
      });
    } else {
      setStatus("off");
    }
    return () => {
      stopLive.current?.();
      stopLive.current = undefined;
      if (typeof document !== "undefined") document.removeEventListener("visibilitychange", setVisibility);
    };
  }, [context, adapter, live, platform]);

  return (
    <DataContext.Provider value={context}>
      <StreamContext.Provider value={status}>{children}</StreamContext.Provider>
    </DataContext.Provider>
  );
}

/** Invalidate the shared owner session after a read outside the JSON cache gets a 401. */
export function useSignOut() {
  return useContext(DataContext).cache.signOut;
}

/** Track whether live updates, reconnecting, or periodic polling is active. */
export function useStreamStatus(): StreamStatus {
  return useContext(StreamContext);
}

export interface ReadResult<T> extends ReadSnapshot<T> {
  refresh: () => void;
}

const disabledSnapshot: ReadSnapshot<never> = { data: undefined, error: undefined, status: "idle" };
const unsubscribe = () => {};

function useResource<T>(resource: Resource<T>, enabled = true): ReadResult<T> {
  const { cache } = useContext(DataContext);
  const subscribe = useCallback((listener: () => void) => (
    enabled ? cache.subscribe(resource, listener) : unsubscribe
  ), [cache, enabled, resource]);
  const snapshot = useCallback(() => enabled ? cache.snapshot(resource) : disabledSnapshot, [cache, enabled, resource]);
  const value = useSyncExternalStore(subscribe, snapshot, () => disabledSnapshot);
  const refresh = useCallback(() => {
    if (enabled) cache.refresh(resource.key);
  }, [cache, enabled, resource.key]);
  return { ...value, refresh };
}

function latestId<T>(items: T[], idOf: (item: T) => string | null): string | null {
  let newest: string | null = null;
  for (const item of items) {
    const id = idOf(item);
    if (eventNumber(id) > eventNumber(newest)) newest = id;
  }
  return newest;
}

/** Read scoped overview counts and preview pages. */
export function useOverview(board?: string) {
  const { adapter } = useContext(DataContext);
  const resource = useMemo(() => ({
    key: JSON.stringify(["overview", board]), kind: "overview" as const, board,
    load: (signal: AbortSignal) => adapter.overview(board, signal),
    watermark: (value: Awaited<ReturnType<ReadAdapter["overview"]>>) => value.snapshot_event_id,
    generation: (value: Awaited<ReturnType<ReadAdapter["overview"]>>) => value.generation,
  }), [adapter, board]);
  return useResource(resource);
}

/** Read a task page with the selected scope, filters and sort. */
export function useTasks({ board, state, q, group, sort, before, limit }: TasksQuery = {}) {
  const { adapter } = useContext(DataContext);
  const resource = useMemo(() => ({
    key: JSON.stringify(["tasks", board, state, q, group, sort, before, limit]), kind: "tasks" as const, board,
    load: (signal: AbortSignal) => adapter.tasks({ board, state, q, group, sort, before, limit }, signal),
  }), [adapter, board, state, q, group, sort, before, limit]);
  return useResource(resource);
}

const emptyLane: LaneView["groups"] = [];

/** Read the board's bounded lane previews using the browser's local day. */
export function useLane(board?: string) {
  const { adapter } = useContext(DataContext);
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const resource = useMemo(() => ({
    // A wake request comes and goes without a board event.
    key: JSON.stringify(["lane", board, tz]), kind: "tasks" as const, board, polled: true,
    load: (signal: AbortSignal) => adapter.lane({ board, tz }, signal),
  }), [adapter, board, tz]);
  const lane = useResource(resource);
  return { ...lane, groups: lane.data?.groups ?? emptyLane };
}

/** Read the selected task, with no read while there is no selection. */
export function useTaskDetail(taskId?: string) {
  const { adapter } = useContext(DataContext);
  const resource = useMemo(() => ({
    key: JSON.stringify(["task", taskId]), kind: "task" as const, taskId,
    load: (signal: AbortSignal) => adapter.taskDetail(taskId!, signal),
    watermark: (value: Awaited<ReturnType<ReadAdapter["taskDetail"]>>) => value.latest_event_id,
  }), [adapter, taskId]);
  return useResource(resource, !!taskId);
}

/** Read an event page for the selected task, oldest first within the page. */
export function useThread(taskId?: string, { before, limit }: PageQuery = {}) {
  const { adapter } = useContext(DataContext);
  const resource = useMemo(() => ({
    key: JSON.stringify(["thread", taskId, before, limit]), kind: "thread" as const, taskId,
    load: (signal: AbortSignal) => adapter.thread(taskId!, { before, limit }, signal),
    watermark: (value: Awaited<ReturnType<ReadAdapter["thread"]>>) => latestId(value.items, (event) => event.id),
  }), [adapter, taskId, before, limit]);
  return useResource(resource, !!taskId);
}

function useScopedPage<K extends "activity" | "presence" | "pending", T>(
  kind: K,
  { board, before, limit }: ScopeQuery,
  reader: (adapter: ReadAdapter, query: ScopeQuery, signal: AbortSignal) => Promise<T>,
) {
  const { adapter } = useContext(DataContext);
  const resource = useMemo(() => ({
    key: JSON.stringify([kind, board, before, limit]), kind, board,
    load: (signal: AbortSignal) => reader(adapter, { board, before, limit }, signal),
  }), [adapter, kind, reader, board, before, limit]);
  return useResource(resource);
}

const readActivity = (adapter: ReadAdapter, query: ScopeQuery, signal: AbortSignal) => adapter.activity(query, signal);
const readPresence = (adapter: ReadAdapter, query: ScopeQuery, signal: AbortSignal) => adapter.presence(query, signal);
const readPending = (adapter: ReadAdapter, query: ScopeQuery, signal: AbortSignal) => adapter.pending(query, signal);

/** Read recent activity, newest first. */
export function useActivity(query: ScopeQuery = {}) {
  return useScopedPage("activity", query, readActivity);
}

/** Read the visible agents and their board work. */
export function usePresence(query: ScopeQuery = {}) {
  return useScopedPage("presence", query, readPresence);
}

/** Read unanswered questions and open decisions. */
export function usePending(query: ScopeQuery = {}) {
  return useScopedPage("pending", query, readPending);
}

/** The GitHub address of a commit, null when there is no link, or undefined while the board is asked. */
export function useCommitLink(board: string | undefined, sha: string): CommitAnswer | undefined {
  const { links } = useContext(DataContext);
  const subscribe = useCallback((listener: () => void) => links.subscribe(board, sha, listener), [links, board, sha]);
  return useSyncExternalStore(subscribe, () => links.read(board, sha), () => undefined);
}

/** Read the board switcher's visible boards. */
export function useBoards({ before, limit }: PageQuery = {}) {
  const { adapter } = useContext(DataContext);
  const resource = useMemo(() => ({
    key: JSON.stringify(["boards", before, limit]), kind: "boards" as const, polled: true,
    load: (signal: AbortSignal) => adapter.boards({ before, limit }, signal),
  }), [adapter, before, limit]);
  return useResource(resource);
}
