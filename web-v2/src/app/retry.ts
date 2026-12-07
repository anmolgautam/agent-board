// Manual Retry for cached T88 reads, shared by the task column and the workspace.
import { useCallback, useRef, useState } from "react";
import type { ApiError, ReadResult } from "../data";

/** A read the user can retry by hand: its state and the cache's refresh for it. */
export type Retryable = Pick<ReadResult<unknown>, "status" | "error" | "refresh">;

/** Retry requests remembered at once. Older entries can only be settled ones, so dropping them is safe. */
const REMEMBERED = 64;

/**
 * Coalesces manual retries per read. While a failed read is being retried the cache keeps reporting the error
 * it retried (with any data it had); a settled retry reports a new result, success or a new error. So "the
 * error is still the one we retried" is exactly "this read's retry is pending", and a second Retry in that
 * window asks for nothing more. Refreshes the cache starts itself (invalidations, visibility) are untouched.
 */
export function useRetry(): { retry: (reads: readonly Retryable[]) => void; retrying: (reads: readonly Retryable[]) => boolean } {
  const pending = useRef(new Map<() => void, ApiError>());
  const [, rerender] = useState(0);
  const waiting = (read: Retryable) => read.status === "error" && read.error !== undefined && pending.current.get(read.refresh) === read.error;
  const retry = useCallback((reads: readonly Retryable[]) => {
    let asked = false;
    for (const read of reads) {
      if (read.status !== "error" || read.error === undefined || waiting(read)) continue;
      pending.current.delete(read.refresh);
      pending.current.set(read.refresh, read.error);
      read.refresh();
      asked = true;
    }
    for (const key of pending.current.keys()) {
      if (pending.current.size <= REMEMBERED) break;
      pending.current.delete(key);
    }
    if (asked) rerender((value) => value + 1);
  }, []);
  /** True when every failed read in `reads` already has a retry in flight. */
  const retrying = (reads: readonly Retryable[]) => {
    const failed = reads.filter((read) => read.status === "error");
    return failed.length > 0 && failed.every(waiting);
  };
  return { retry, retrying };
}
