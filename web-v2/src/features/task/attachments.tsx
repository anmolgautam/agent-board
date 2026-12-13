import { createContext, useContext, useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { Icon } from "../../components/icon";
import { attachmentUrl } from "../../data/adapters";
import type { EventAttachment } from "../../data/types";
import { AttachmentDownload, AttachmentImage, AttachmentNotice, AttachmentViewer, type AttachmentIssue } from "./attachment-viewer";

const THUMBNAIL_BYTES = 512 * 1024;
const MARKDOWN_BYTES = 128 * 1024;
const TYPES = {
  "image/png": "PNG",
  "image/jpeg": "JPEG",
  "image/webp": "WebP",
  "image/gif": "GIF",
  "text/markdown": "Markdown",
  "application/pdf": "PDF",
} as const;
const IMAGES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);

function fileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.ceil(bytes * 10 / 1024) / 10} KiB`;
  return `${Math.ceil(bytes * 10 / (1024 * 1024)) / 10} MiB`;
}

interface Preview {
  file: EventAttachment;
  trigger: HTMLElement;
  chapter: Element | null;
}

const OpenPreview = createContext<((preview: Preview) => void) | null>(null);

/** Own the dialog above the fold so moving an event cannot interrupt the preview. */
export function AttachmentPreviews({ children }: { children: ReactNode }): ReactElement {
  const [active, setActive] = useState<Preview | null>(null);
  const dismissed = useRef<Preview | null>(null);
  useEffect(() => {
    const previous = dismissed.current;
    dismissed.current = null;
    if (!previous || previous.trigger.isConnected || !previous.chapter) return;
    // The viewer restored the original trigger if it survived. Find its current row otherwise.
    const row = [...previous.chapter.querySelectorAll<HTMLElement>("[data-file]")].find(
      (item) => item.dataset.file === previous.file.id,
    );
    const trigger = row && [...row.querySelectorAll<HTMLButtonElement>("button")].find(
      (button) => !button.disabled && button.getAttribute("aria-label") === previous.trigger.getAttribute("aria-label"),
    );
    (trigger ?? row ?? previous.chapter.querySelector<HTMLElement>(".task-earlier > summary"))?.focus();
  }, [active]);
  return (
    <OpenPreview.Provider value={setActive}>
      {children}
      {active && <AttachmentViewer file={active.file} type={IMAGES.has(active.file.media_type) ? "image" : "text"}
        trigger={active.trigger} onDismiss={() => { dismissed.current = active; setActive(null); }} />}
    </OpenPreview.Provider>
  );
}

function AttachmentRow({ file }: { file: EventAttachment }): ReactElement {
  const openPreview = useContext(OpenPreview)!;
  const open = (trigger: HTMLElement) => openPreview({ file, trigger, chapter: trigger.closest(".task-chapter") });
  const [imageIssue, setImageIssue] = useState<AttachmentIssue>();
  const [downloadIssue, setDownloadIssue] = useState<AttachmentIssue>();
  const issue = downloadIssue ?? imageIssue;
  const download = attachmentUrl(file.id);
  const image = IMAGES.has(file.media_type);
  const markdown = file.media_type === "text/markdown";
  const pdf = file.media_type === "application/pdf";
  const pruned = file.availability === "pruned";
  const inlineImage = image && file.byte_size <= THUMBNAIL_BYTES;
  const markdownSizeOk = file.byte_size <= MARKDOWN_BYTES;
  const extensionStart = file.filename.lastIndexOf(".");
  const typeLabel = TYPES[file.media_type as keyof typeof TYPES] ?? file.media_type;
  const note = pruned ? "Attachment pruned"
    : download === null ? "Attachment unavailable."
    : pdf ? "Download to open this PDF."
    : markdown && !markdownSizeOk ? "This file is too large to preview. Download it to open it."
    : !image && !markdown ? "Preview unavailable" : null;

  return (
    <li className="task-attachment" data-file={file.id} tabIndex={-1} data-kind={image ? "image" : undefined} data-pruned={pruned} data-error={issue !== undefined}>
      <div className="task-attachment-main">
        <Icon name={image ? "grid" : "book"} className="task-attachment-icon" />
        <div className="task-attachment-id">
          <span className="task-attachment-name" title={file.filename}>
            <span className="task-attachment-stem">{extensionStart > 0 ? file.filename.slice(0, extensionStart) : file.filename}</span>
            {extensionStart > 0 && <span>{file.filename.slice(extensionStart)}</span>}
          </span>
          <span className="task-attachment-meta">{typeLabel} · {fileSize(file.byte_size)}</span>
        </div>
        {!pruned && download !== null && (
          <div className="task-attachment-actions">
            {image && !inlineImage && (
              <button className="task-attachment-action" type="button" aria-label={`Open image ${file.filename}`}
                onClick={(event) => open(event.currentTarget)}>Open</button>
            )}
            {markdown && markdownSizeOk && (
              <button className="task-attachment-action" type="button" aria-label={`Open preview ${file.filename}`}
                onClick={(event) => open(event.currentTarget)}>Open</button>
            )}
            <AttachmentDownload file={file} onIssue={setDownloadIssue} />
          </div>
        )}
      </div>
      {!pruned && inlineImage && download !== null && <AttachmentImage file={file} onIssue={setImageIssue} onOpen={open} />}
      {issue !== undefined ? <AttachmentNotice issue={issue} /> : note !== null && <p className="task-attachment-note">{note}</p>}
    </li>
  );
}

export function AttachmentList({ files }: { files?: EventAttachment[] }): ReactElement | null {
  const openPreview = useContext(OpenPreview);
  if (files === undefined || files.length === 0) return null;
  const list = (
    <ul className="task-attachment-list" aria-label="Attachments" role="list">
      {files.slice(0, 5).map((file) => <AttachmentRow key={file.id} file={file} />)}
    </ul>
  );
  return openPreview ? list : <AttachmentPreviews>{list}</AttachmentPreviews>;
}
