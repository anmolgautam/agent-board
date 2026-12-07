/** Limit one tab's concurrent reads from the local board. */
export function queueReads(request: typeof fetch): typeof fetch {
  let tail: Promise<void> = Promise.resolve();
  let pending = 0;
  return (input, init) => {
    if (pending >= 32) return Promise.reject(new Error("read_queue_full"));
    const deadline = AbortSignal.timeout(15_000);
    const signal = init?.signal
      ? AbortSignal.any([deadline, init.signal])
      : deadline;
    pending++;
    const next = tail.then(() => {
      signal.throwIfAborted();
      return request(input, { ...init, signal });
    });
    const finished = () => {
      pending--;
    };
    tail = next.then(finished, finished);
    return next;
  };
}
