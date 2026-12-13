// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DataProvider } from "../../data/hooks";
import type { EventAttachment } from "../../data/types";
import { AttachmentList } from "./attachments";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function file(id: number, filename: string, media_type: string, byte_size = 16): EventAttachment {
  return { id: `a-${id}`, filename, media_type, byte_size, availability: "available" };
}

function refused(status: number): Response {
  return Response.json({ error: { code: status === 503 ? "busy" : "attachment_unavailable", message: "Unavailable" } }, { status });
}

it("renders all five cards with checked download and only approved previews", () => {
  const files = [
    file(1, "diagram.png", "image/png"),
    file(2, "notes.md", "text/markdown"),
    file(3, "report.pdf", "application/pdf"),
    file(4, "notes.txt", "text/plain"),
    file(5, "large.md", "text/markdown", 128 * 1024 + 1),
  ];
  render(<AttachmentList files={files} />);
  expect(screen.getAllByRole("listitem")).toHaveLength(5);
  expect(screen.getByText("Loading image…")).toBeTruthy();
  expect(screen.getByText("Download to open this PDF.")).toBeTruthy();
  expect(screen.getByText("Preview unavailable")).toBeTruthy();
  expect(screen.getByText("This file is too large to preview. Download it to open it.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Open preview large.md" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Open in PDF viewer" })).toBeNull();
  expect(screen.getAllByRole("button", { name: /Download/ })).toHaveLength(5);
});

it("keeps a pruned filename and hides all actions or source requests", () => {
  const fixture = { ...file(1, "old.png", "image/png"), availability: "pruned" as const };
  render(<AttachmentList files={[fixture]} />);
  expect(screen.getByTitle("old.png")).toBeTruthy();
  expect(screen.getByText("Attachment pruned")).toBeTruthy();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
  expect(document.querySelector("img")).toBeNull();
});

it("will not use an invalid ID or a filename as a URL", () => {
  const fixture = { ...file(1, "https://other.invalid/still-text.png", "image/png"), id: "//outside.invalid" };
  render(<AttachmentList files={[fixture]} />);
  expect(screen.getByTitle(fixture.filename)).toBeTruthy();
  expect(screen.getByText("Attachment unavailable.")).toBeTruthy();
  expect(screen.queryByRole("link")).toBeNull();
  expect(document.querySelector("img")).toBeNull();
});

it("opens the small thumbnail by keyboard, wraps focus, and restores focus after Escape", () => {
  render(<AttachmentList files={[file(12, "diagram.png", "image/png")]} />);
  const thumb = screen.getByRole("button", { name: "Open image diagram.png" });
  const img = thumb.querySelector("img")!;
  expect(img.getAttribute("loading")).toBe("lazy");
  expect(img.getAttribute("src")).toBe("/api/v1/attachments/a-12?view=preview");
  fireEvent.load(img);
  thumb.focus();
  fireEvent.click(thumb);
  const dialog = screen.getByRole("dialog", { name: "diagram.png" });
  const close = within(dialog).getByRole("button", { name: "Close" });
  const download = within(dialog).getByRole("button", { name: "Download" });
  expect(document.activeElement).toBe(close);
  fireEvent.keyDown(close, { key: "Tab" });
  expect(document.activeElement).toBe(download);
  fireEvent.keyDown(download, { key: "Tab", shiftKey: true });
  expect(document.activeElement).toBe(close);
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(thumb);
});

it("offers an explicit viewer for large images without requesting a thumbnail", () => {
  render(<AttachmentList files={[file(7, "wide.png", "image/png", 512 * 1024 + 1)]} />);
  expect(document.querySelector("img")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Open image wide.png" }));
  expect(screen.getByRole("dialog", { name: "wide.png" }).querySelector("img")?.getAttribute("src"))
    .toBe("/api/v1/attachments/a-7?view=preview");
});

it("renders Markdown safely, retries a busy server, and only fetches when opened", async () => {
  const source = "# Title\n\n[External link](https://example.test)\n\n<script>example text</script>\n\n<img src=x onerror=example()>";
  const request = vi.fn().mockResolvedValueOnce(refused(503))
    .mockResolvedValueOnce(new Response(source, { headers: { "Content-Type": "text/plain" } }));
  vi.stubGlobal("fetch", request);
  render(<AttachmentList files={[file(2, "notes.md", "text/markdown")]} />);
  expect(request).not.toHaveBeenCalled();
  const trigger = screen.getByRole("button", { name: "Open preview notes.md" });
  fireEvent.click(trigger);
  expect(screen.getByText("Loading text…")).toBeTruthy();
  const button = await screen.findByRole("button", { name: "Retry" });
  expect(screen.getByText("Attachment unavailable.")).toBeTruthy();
  fireEvent.click(button);
  const dialog = screen.getByRole("dialog", { name: "notes.md" });
  const heading = await within(dialog).findByText("Title", { selector: "p.markdown-heading" });
  const preview = screen.getByRole("region", { name: "Markdown preview" });
  const external = within(preview).getByRole("link", { name: "External link" });
  const download = within(dialog).getByRole("button", { name: "Download" });
  expect(preview.contains(heading)).toBe(true);
  expect(within(preview).queryByRole("heading")).toBeNull();
  expect(preview.tabIndex).toBe(0);
  expect(preview.textContent).toContain("<script>example text</script>");
  expect(preview.querySelector("script, img, [onerror]")).toBeNull();
  external.focus();
  fireEvent.keyDown(external, { key: "Tab" });
  expect(document.activeElement).toBe(download);
  fireEvent.keyDown(download, { key: "Tab", shiftKey: true });
  expect(document.activeElement).toBe(external);
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  expect(request.mock.calls.map(([path]) => path)).toEqual(Array(2).fill("/api/v1/attachments/a-2?view=preview"));
  expect(request.mock.calls[0][1]).toMatchObject({ credentials: "same-origin", redirect: "error" });
});

it.each([410, 503])("shows the image error state for HTTP %i without hiding the parent", async (status) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(refused(status)));
  render(<AttachmentList files={[file(2, "diagram.png", "image/png")]} />);
  const thumb = screen.getByRole("button", { name: "Open image diagram.png" });
  fireEvent.error(thumb.querySelector("img")!);
  await screen.findByText("Attachment unavailable.");
  expect(screen.getByTitle("diagram.png")).toBeTruthy();
  if (status === 503) {
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(screen.getByText("Loading image…")).toBeTruthy();
  } else {
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  }
});

it.each([
  ["application/json", "16"],
  ["application/octet-stream", "99"],
])("refuses a download with invalid response headers (%s, %s)", async (mediaType, length) => {
  const request = vi.fn().mockResolvedValue(new Response("0123456789abcdef", {
    headers: { "Content-Type": mediaType, "Content-Length": length },
  }));
  vi.stubGlobal("fetch", request);
  render(<AttachmentList files={[file(4, "report.pdf", "application/pdf")]} />);
  fireEvent.click(screen.getByRole("button", { name: "Download report.pdf" }));
  expect(await screen.findByText("Attachment unavailable.")).toBeTruthy();
  expect(request).toHaveBeenCalledOnce();
  expect(request.mock.calls[0][0]).toBe("/api/v1/attachments/a-4");
});

it("offers image retry if the first image request failed but the second HTTP request succeeds", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("ok")));
  render(<AttachmentList files={[file(2, "image.png", "image/png")]} />);
  fireEvent.error(screen.getByRole("button", { name: "Open image image.png" }).querySelector("img")!);
  const retry = await screen.findByRole("button", { name: "Retry" });
  fireEvent.click(retry);
  expect(screen.getByText("Loading image…")).toBeTruthy();
});

it("shows only one unavailable message below the actions and allows retry after a transient failure", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(refused(410)).mockResolvedValueOnce(refused(503)));
  render(<AttachmentList files={[file(2, "image.png", "image/png")]} />);
  fireEvent.error(screen.getByRole("button", { name: "Open image image.png" }).querySelector("img")!);
  await screen.findByText("Attachment unavailable.");
  fireEvent.click(screen.getByRole("button", { name: "Download image.png" }));
  const retry = await screen.findByRole("button", { name: "Retry" });
  const notice = retry.closest(".task-attachment-issue")!;
  expect(notice.closest(".task-attachment-actions")).toBeNull();
  expect(screen.getAllByText("Attachment unavailable.")).toHaveLength(1);
});

it("revokes the successful save URL after starting the download", async () => {
  const url = "blob:http://localhost/fixture";
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue(url);
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  const save = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.href).toBe(url);
    expect(this.download).toBe("notes.txt");
    expect(revoke).not.toHaveBeenCalled();
  });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("0123456789abcdef", {
    headers: { "Content-Type": "application/octet-stream", "Content-Length": "16" },
  })));
  render(<AttachmentList files={[file(4, "notes.txt", "text/plain")]} />);
  fireEvent.click(screen.getByRole("button", { name: "Download notes.txt" }));
  await waitFor(() => expect(revoke).toHaveBeenCalledExactlyOnceWith(url));
  expect(create).toHaveBeenCalledOnce();
  expect(save).toHaveBeenCalledOnce();
});

it.each([404, 410, 503])("never allocates or saves a Blob URL for a %i download response", async (status) => {
  const create = vi.spyOn(URL, "createObjectURL");
  const save = vi.spyOn(HTMLAnchorElement.prototype, "click");
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(refused(status)));
  render(<AttachmentList files={[file(4, "notes.txt", "text/plain")]} />);
  fireEvent.click(screen.getByRole("button", { name: "Download notes.txt" }));
  await screen.findByText("Attachment unavailable.");
  expect(create).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
});

it.each(["preview", "download"])("uses the shared sign-out action after a 401 on %s", async (action) => {
  const onUnauthorized = vi.fn();
  const save = vi.spyOn(HTMLAnchorElement.prototype, "click");
  const create = vi.spyOn(URL, "createObjectURL");
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({
    error: { code: "unauthorized", message: "Sign in to the board." },
  }, { status: 401 })));
  render(
    <DataProvider onUnauthorized={onUnauthorized}>
      <AttachmentList files={[file(4, "notes.md", "text/markdown")]} />
    </DataProvider>,
  );
  const control = action === "preview" ? "Open preview notes.md" : "Download notes.md";
  fireEvent.click(screen.getByRole("button", { name: control }));
  await waitFor(() => expect(onUnauthorized).toHaveBeenCalledOnce());
  expect(create).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
});
