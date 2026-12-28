import type { ReadAdapter } from "./types";

const maxBusyRetryMs = 5000;

/** A read failure with a status, server error code and optional retry delay. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly retryAfterMs?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function retryDelay(value: string | null, now: number): number {
  if (!value) return 2000;
  const delay = /^\d+$/.test(value) ? Number(value) * 1000 : Date.parse(value) - now;
  return Number.isFinite(delay) ? Math.max(0, delay) : 2000;
}

async function readError(response: Response): Promise<ApiError> {
  const delay = response.status === 503 ? retryDelay(response.headers.get("Retry-After"), Date.now()) : undefined;
  let body: unknown;
  try {
    body = await response.json();
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
  }
  const error = (body as { error?: { code?: unknown; message?: unknown } } | null)?.error;
  if (typeof error?.code === "string" && typeof error.message === "string") {
    return new ApiError(response.status, error.code, error.message, delay);
  }
  const code = response.status === 401 ? "unauthorized" : "request_failed";
  return new ApiError(response.status, code, "The read request failed.", delay);
}

function waitForRetry(delay: number, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, delay);
    function abort() {
      clearTimeout(timer);
      reject(signal?.reason);
    }
    signal?.addEventListener("abort", abort, { once: true });
  });
}

/** Read from T81's fixed, credentialed same-origin JSON routes. */
export function createFetchAdapter(request: typeof fetch = (...args) => fetch(...args)): ReadAdapter {
  async function get<T>(path: string, query: object = {}, signal?: AbortSignal): Promise<T> {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined) params.set(key, String(value));
    }
    const url = "/api/v1" + path + (params.size ? "?" + params.toString() : "");
    const read = () => request(url, {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      headers: { Accept: "application/json" },
      signal,
    });
    try {
      let response = await read();
      if (!response.ok) {
        const error = await readError(response);
        const delay = error.retryAfterMs;
        if (error.code !== "busy" || delay === undefined || delay > maxBusyRetryMs
          || !response.headers.has("Retry-After")) throw error;
        await waitForRetry(delay, signal);
        signal?.throwIfAborted();
        response = await read();
      }
      if (!response.ok) throw await readError(response);
      return await response.json() as T;
    } catch (error) {
      if (error instanceof ApiError || signal?.aborted) throw error;
      throw new ApiError(0, "connection_error", "The server could not be reached.");
    }
  }

  const taskPath = (id: string) => {
    // encodeURIComponent does not escape dot segments, which the browser normalizes.
    if (id === "." || id === ".." || !id) {
      throw new ApiError(400, "invalid_input", "Invalid task ID.");
    }
    return "/tasks/" + encodeURIComponent(id);
  };

  return {
    overview: (board, signal) => get("/overview", { board }, signal),
    tasks: (query, signal) => get("/tasks", query, signal),
    lane: (query, signal) => get("/lane", query, signal),
    taskDetail: async (id, signal) => get(taskPath(id), {}, signal),
    thread: async (id, query, signal) => get(taskPath(id) + "/events", query, signal),
    activity: (query, signal) => get("/activity", query, signal),
    presence: (query, signal) => get("/presence", query, signal),
    pending: (query, signal) => get("/pending", query, signal),
    boards: (query, signal) => get("/boards", query, signal),
    commitLinks: (board, commits, signal) => get("/commit-links", { board, commits: commits.join(",") }, signal),
    session: (signal) => get("/session", {}, signal),
    bootstrap: (signal) => get("/overview", { live_bootstrap: true }, signal),
  };
}

/** Construct a same-origin attachment URL without interpreting a filename or arbitrary input as a path. */
export function attachmentUrl(id: string, preview = false): string | null {
  if (!/^a-[1-9][0-9]{0,18}$/.test(id)) return null;
  return `/api/v1/attachments/${id}${preview ? "?view=preview" : ""}`;
}

async function readAttachment(id: string, signal: AbortSignal, preview: boolean): Promise<Response> {
  const url = attachmentUrl(id, preview);
  if (url === null) throw new ApiError(404, "not_found", "Resource not found.");
  const response = await fetch(url, { signal, credentials: "same-origin", cache: "no-store", redirect: "error" });
  if (!response.ok) throw await readError(response);
  return response;
}


/** Request a board attachment preview while preserving the HTTP error for its card. */
export function readAttachmentPreview(id: string, signal: AbortSignal): Promise<Response> {
  return readAttachment(id, signal, true);
}

/** Verify the relative download response before a browser can save an error body as a file. */
export async function readAttachmentDownload(id: string, size: number, signal: AbortSignal): Promise<Blob> {
  if (!Number.isSafeInteger(size) || size <= 0 || size > 10_000_000) {
    throw new ApiError(410, "attachment_unavailable", "Attachment unavailable.");
  }
  const response = await readAttachment(id, signal, false);
  if (response.status !== 200 || response.headers.get("Content-Type") !== "application/octet-stream"
      || response.headers.get("Content-Length") !== String(size)) {
    await response.body?.cancel();
    throw new ApiError(410, "attachment_unavailable", "Attachment unavailable.");
  }
  const blob = await response.blob();
  if (blob.size !== size) throw new ApiError(410, "attachment_unavailable", "Attachment unavailable.");
  return blob;
}
