import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactElement } from "react";
import { ApiError, attachmentUrl, readAttachmentDownload, readAttachmentPreview } from "../../data/adapters";
import type { EventAttachment } from "../../data/types";

type PreviewIssueState = { message: string; retryable: boolean };

function previewIssue(error: unknown): PreviewIssueState {
  return {
    message: error instanceof ApiError && error.status === 406 ? "Preview unavailable" : "Attachment unavailable.",
    retryable: !(error instanceof ApiError) || error.status >= 500,
  };
}

export function AttachmentDownload({ file, compact = false }: { file: EventAttachment; compact?: boolean }): ReactElement {
  const pending = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(false);
  const [issue, setIssue] = useState<PreviewIssueState>();
  useEffect(() => () => pending.current?.abort(), []);

  async function download(): Promise<void> {
    if (pending.current !== null) return;
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    setIssue(undefined);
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
      if (!controller.signal.aborted) setIssue(previewIssue(error));
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return (
    <div className="task-attachment-download">
      <button className="task-attachment-action" type="button" disabled={loading}
        aria-label={compact ? undefined : `Download ${file.filename}`}
        onClick={() => { void download(); }}>{loading ? "Downloading…" : "Download"}</button>
      {issue !== undefined && <span className="task-attachment-note" role="status">
        {issue.retryable ? "Download unavailable. Try again." : issue.message}
      </span>}
    </div>
  );
}

function PreviewIssue({ issue, retry }: { issue: PreviewIssueState; retry: () => void }): ReactElement {
  return (
    <div className="task-attachment-issue">
      <span role="status">{issue.message}</span>
      {issue.retryable && <button type="button" className="task-attachment-action" onClick={retry}>Retry</button>}
    </div>
  );
}

function Loading({ children }: { children: string }): ReactElement {
  return <span className="task-attachment-loading" role="status">{children}</span>;
}

interface ImagePreviewProps {
  file: EventAttachment;
  onOpen?: (trigger: HTMLElement) => void;
}

/** The browser loads the approved image URL directly so no blob, HTML or third-party source is needed. */
export function AttachmentImage({ file, onOpen }: ImagePreviewProps): ReactElement {
  const [state, setState] = useState<"loading" | "ready" | "check" | PreviewIssueState>("loading");
  const [attempt, setAttempt] = useState(0);
  const url = attachmentUrl(file.id, true)!;
  useEffect(() => {
    if (state !== "check") return;
    const controller = new AbortController();
    readAttachmentPreview(file.id, controller.signal).then(async (response) => {
      await response.body?.cancel();
      if (!controller.signal.aborted) {
        // A successful HTTP response that the browser cannot decode is unavailable.
        setState({ message: "Attachment unavailable.", retryable: false });
      }
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setState(previewIssue(error));
    });
    return () => controller.abort();
  }, [file.id, state]);

  const retry = () => {
    setAttempt((current) => current + 1);
    setState("loading");
  };
  if (typeof state === "object") return <PreviewIssue issue={state} retry={retry} />;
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

type TextState = { type: "loading" } | { type: "ready"; text: string } | { type: "error"; issue: PreviewIssueState };

function AttachmentText({ file }: { file: EventAttachment }): ReactElement {
  const [state, setState] = useState<TextState>({ type: "loading" });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    readAttachmentPreview(file.id, controller.signal)
      .then((response) => response.text())
      .then((text) => {
        if (!controller.signal.aborted) setState({ type: "ready", text });
      }).catch((error: unknown) => {
        if (!controller.signal.aborted) setState({ type: "error", issue: previewIssue(error) });
      });
    return () => controller.abort();
  }, [file.id, attempt]);

  if (state.type === "loading") return <Loading>Loading text…</Loading>;
  if (state.type === "error") {
    return <PreviewIssue issue={state.issue} retry={() => {
      setState({ type: "loading" });
      setAttempt((current) => current + 1);
    }} />;
  }
  return <pre className="task-attachment-text" aria-label="Markdown preview" tabIndex={0}>{state.text}</pre>;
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
        <AttachmentDownload file={file} compact />
        <button ref={close} className="task-attachment-action" type="button" onClick={onDismiss}>Close</button>
      </div>
      <div className="task-attachment-dialog-body">
        {type === "image" ? <AttachmentImage file={file} /> : <AttachmentText file={file} />}
      </div>
    </dialog>
  );
}
