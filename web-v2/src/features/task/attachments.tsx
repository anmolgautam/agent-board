import { useState, type ReactElement } from "react";
import { Icon } from "../../components/icon";
import { attachmentUrl } from "../../data/adapters";
import type { EventAttachment } from "../../data/types";
import { AttachmentDownload, AttachmentImage, AttachmentViewer } from "./attachment-viewer";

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
  if (bytes < 1024 * 1024) return `${Number((bytes / 1024).toFixed(1))} KiB`;
  return `${Number((bytes / (1024 * 1024)).toFixed(1))} MiB`;
}

function AttachmentRow({ file }: { file: EventAttachment }): ReactElement {
  const [trigger, setTrigger] = useState<HTMLElement>();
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
    <li className="task-attachment" data-kind={image ? "image" : undefined} data-pruned={pruned}>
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
                onClick={(event) => setTrigger(event.currentTarget)}>Open image</button>
            )}
            {markdown && markdownSizeOk && (
              <button className="task-attachment-action" type="button" aria-label={`Open preview ${file.filename}`}
                onClick={(event) => setTrigger(event.currentTarget)}>Open preview</button>
            )}
            <AttachmentDownload file={file} />
          </div>
        )}
      </div>
      {!pruned && inlineImage && download !== null && <AttachmentImage file={file} onOpen={setTrigger} />}
      {note !== null && <p className="task-attachment-note">{note}</p>}
      {trigger !== undefined && (
        <AttachmentViewer file={file} type={image ? "image" : "text"} trigger={trigger} onDismiss={() => setTrigger(undefined)} />
      )}
    </li>
  );
}

export function AttachmentList({ files }: { files?: EventAttachment[] }): ReactElement | null {
  if (files === undefined || files.length === 0) return null;
  return (
    <ul className="task-attachment-list" aria-label="Attachments" role="list">
      {files.slice(0, 5).map((file) => <AttachmentRow key={file.id} file={file} />)}
    </ul>
  );
}
