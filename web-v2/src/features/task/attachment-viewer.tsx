import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactElement } from "react";
import { Markdown } from "../../components/markdown";
import { ApiError, attachmentUrl, readAttachmentDownload, readAttachmentPreview } from "../../data/adapters";
import { useSignOut } from "../../data/hooks";
import type { EventAttachment } from "../../data/types";

type PreviewIssueState = { message: string; retryable: boolean };

export type AttachmentIssue = { message: string; retry?: () => void };
type ReportIssue = (issue: AttachmentIssue | undefined) => void;

function previewIssue(error: unknown, signOut: ReturnType<typeof useSignOut>): PreviewIssueState {
  if (error instanceof ApiError && error.status === 401) signOut(error);
  return {
    message: error instanceof ApiError && error.status === 406 ? "Preview unavailable" : "Attachment unavailable.",
    retryable: !(error instanceof ApiError) || error.status >= 500,
  };
}

export function AttachmentDownload({
  file, onIssue, compact = false,
}: { file: EventAttachment; onIssue: ReportIssue; compact?: boolean }): ReactElement {
  const pending = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(false);
  const signOut = useSignOut();
  useEffect(() => () => pending.current?.abort(), []);

  async function download(): Promise<void> {
    if (pending.current !== null) return;
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    onIssue(undefined);
    try {
      const blob = await readAttachmentDownload(file.id, file.byte_size, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      try {
        link.click();
      } finally {
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 0);
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        const issue = previewIssue(error, signOut);
        onIssue({ message: issue.message, retry: issue.retryable ? () => { void download(); } : undefined });
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return (
    <button className="task-attachment-action" type="button" disabled={loading}
      aria-label={compact ? undefined : `Download ${file.filename}`}
      onClick={() => { void download(); }}>{loading ? "Downloading…" : "Download"}</button>
  );
}

export function AttachmentNotice({ issue }: { issue: AttachmentIssue }): ReactElement {
  return (
    <div className="task-attachment-issue">
      <svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4">
        <circle cx="8" cy="8" r="6" />
        <path d="M8 4.7v4M8 10.7v.6" />
      </svg>
      <span role="status">{issue.message}</span>
      {issue.retry !== undefined && <button type="button" className="task-attachment-action" onClick={issue.retry}>Retry</button>}
    </div>
  );
}

function Loading({ children }: { children: string }): ReactElement {
  return <span className="task-attachment-loading" role="status">{children}</span>;
}

interface ImagePreviewProps {
  file: EventAttachment;
  onIssue: ReportIssue;
  onOpen?: (trigger: HTMLElement) => void;
}

/** The browser loads the approved image URL directly so no blob, HTML or third-party source is needed. */
export function AttachmentImage({ file, onIssue, onOpen }: ImagePreviewProps): ReactElement | null {
  const [state, setState] = useState<"loading" | "ready" | "check" | PreviewIssueState>("loading");
  const [attempt, setAttempt] = useState(0);
  const url = attachmentUrl(file.id, true)!;
  const signOut = useSignOut();
  useEffect(() => {
    if (state !== "check") return;
    const controller = new AbortController();
    readAttachmentPreview(file.id, controller.signal).then(async (response) => {
      await response.body?.cancel();
      if (!controller.signal.aborted) {
        // The second request succeeded, so the owner can try loading the image again.
        setState({ message: "Attachment unavailable.", retryable: true });
      }
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setState(previewIssue(error, signOut));
    });
    return () => controller.abort();
  }, [file.id, signOut, state]);

  const retry = useCallback(() => {
    setAttempt((current) => current + 1);
    setState("loading");
  }, []);
  useEffect(() => {
    onIssue(typeof state === "object"
      ? { message: state.message, retry: state.retryable ? retry : undefined } : undefined);
  }, [onIssue, retry, state]);
  if (typeof state === "object") return null;
  if (state === "check") return <Loading>Loading image…</Loading>;
  const image = (
    <img
      key={attempt}
      className="task-attachment-image"
      src={url}
      alt={onOpen === undefined ? file.filename : ""}
      loading={onOpen === undefined ? "eager" : "lazy"}
      decoding="async"
      onLoad={() => setState("ready")}
      onError={() => setState("check")}
    />
  );

  if (onOpen === undefined) {
    return (
      <div className="task-attachment-image-stage" data-loading={state === "loading"}>
        {state === "loading" && <Loading>Loading image…</Loading>}
        {image}
      </div>
    );
  }

  return (
    <button type="button" className="task-attachment-thumb" data-loading={state === "loading"}
      disabled={state !== "ready"} aria-label={`Open image ${file.filename}`}
      onClick={(event) => onOpen(event.currentTarget)}>
      {state === "loading" && <Loading>Loading image…</Loading>}
      {image}
    </button>
  );
}

type TextState = { type: "loading" } | { type: "ready"; text: string } | { type: "error" };

function AttachmentText({ file, onIssue }: { file: EventAttachment; onIssue: ReportIssue }): ReactElement | null {
  const [state, setState] = useState<TextState>({ type: "loading" });
  const [attempt, setAttempt] = useState(0);
  const signOut = useSignOut();
  const retry = useCallback(() => {
    onIssue(undefined);
    setState({ type: "loading" });
    setAttempt((current) => current + 1);
  }, [onIssue]);
  useEffect(() => {
    const controller = new AbortController();
    readAttachmentPreview(file.id, controller.signal)
      .then((response) => response.text())
      .then((text) => {
        if (!controller.signal.aborted) setState({ type: "ready", text });
      }).catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const issue = previewIssue(error, signOut);
        onIssue({ message: issue.message, retry: issue.retryable ? retry : undefined });
        setState({ type: "error" });
      });
    return () => controller.abort();
  }, [file.id, attempt, onIssue, retry, signOut]);

  if (state.type === "loading") return <Loading>Loading text…</Loading>;
  if (state.type === "error") return null;
  return (
    <div className="task-attachment-text markdown-preview" role="region" aria-label="Markdown preview" tabIndex={0}>
      <Markdown text={state.text} />
    </div>
  );
}

function wrapTab(event: KeyboardEvent<HTMLDialogElement>): void {
  if (event.key !== "Tab") return;
  const focusable = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], [tabindex="0"]')];
  const first = focusable.at(0);
  const last = focusable.at(-1);
  if (first === undefined || last === undefined) return;
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

interface ViewerProps {
  file: EventAttachment;
  type: "image" | "text";
  trigger: HTMLElement;
  onDismiss: () => void;
}

export function AttachmentViewer({ file, type, trigger, onDismiss }: ViewerProps): ReactElement {
  const [previewIssue, setPreviewIssue] = useState<AttachmentIssue>();
  const [downloadIssue, setDownloadIssue] = useState<AttachmentIssue>();
  const issue = downloadIssue ?? previewIssue;
  const title = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const node = dialog.current!;
    node.showModal();
    close.current?.focus();
    return () => {
      node.close();
      if (trigger.isConnected) trigger.focus();
    };
  }, [trigger]);

  return (
    <dialog ref={dialog} className="task-attachment-dialog" data-preview={type} aria-labelledby={title}
      onCancel={(event) => { event.preventDefault(); onDismiss(); }} onKeyDown={wrapTab}>
      <div className="task-attachment-dialog-head">
        <h3 id={title} title={file.filename}>{file.filename}</h3>
        <AttachmentDownload file={file} onIssue={setDownloadIssue} compact />
        <button ref={close} className="task-attachment-action" type="button" onClick={onDismiss}>Close</button>
      </div>
      <div className="task-attachment-dialog-body">
        {type === "image"
          ? <AttachmentImage file={file} onIssue={setPreviewIssue} /> : <AttachmentText file={file} onIssue={setPreviewIssue} />}
        {issue !== undefined && <AttachmentNotice issue={issue} />}
      </div>
    </dialog>
  );
}
