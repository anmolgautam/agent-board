// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { commitLink, createFixtureAdapter, DataProvider } from "../../data";
import { CommitBoard, CommitId } from "./commit-id";

const sha = "5984b0b3c1d2e4f5a6b7c8d9e0f1a2b3c4d5e6f7";
const address = `https://github.com/example/board/commit/${sha}`;
const writeText = vi.fn<(text: string) => Promise<void>>();

beforeEach(() => {
  writeText.mockReset().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
});
afterEach(cleanup);

function show(url: string | null | Error, props: Partial<Parameters<typeof CommitId>[0]> = {}) {
  const adapter = { ...createFixtureAdapter(), commitLinks: vi.fn(async (_: string, commits: readonly string[]) => {
    if (url instanceof Error) throw url;
    return { items: commits.map((commit) => commitLink(commit, url)) };
  }) };
  render(<DataProvider adapter={adapter}><CommitBoard value="one"><CommitId sha={sha} {...props} /></CommitBoard></DataProvider>);
  return adapter;
}

it("opens a commit that is on GitHub in a new tab, with a mark that says it leaves the page", async () => {
  show(address);
  const link = await screen.findByRole("link", { name: "Open commit 5984b0b on GitHub" });
  expect(link.getAttribute("href")).toBe(address);
  expect(link.getAttribute("target")).toBe("_blank");
  expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  expect(link.textContent).toBe("5984b0b↗");
  expect(screen.queryByRole("button")).toBeNull();
});

it("shows the short id at once, before the board has answered", () => {
  show(address);
  expect(screen.getByText("5984b0b")).toBeTruthy();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

it.each([["no link", null], ["another host", `https://example.net/a/b/commit/${sha}`], ["a failed read", new Error("down")]])(
  "copies the full id with %s, and says so only after it worked", async (_, url) => {
    let done = (): void => {};
    writeText.mockReturnValue(new Promise((resolve) => { done = resolve; }));
    show(url);
    const button = await screen.findByRole("button", { name: "Copy full commit id 5984b0b" });
    expect(screen.queryByRole("link")).toBeNull();
    expect(button.getAttribute("aria-description")).toBe("No GitHub link found");
    fireEvent.focus(button);
    expect(screen.getByText("No GitHub link found")).toBeTruthy();
    fireEvent.click(button);
    expect(writeText).toHaveBeenCalledWith(sha);
    expect(screen.queryByText("Copied")).toBeNull();
    await act(async () => done());
    expect(screen.getByRole("status").textContent).toBe("Copied");
  },
);

it("says when the copy did not work", async () => {
  writeText.mockRejectedValue(new Error("denied"));
  show(null);
  const button = await screen.findByRole("button");
  fireEvent.focus(button);
  fireEvent.click(button);
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Could not copy"));
  expect(screen.queryByText("Copied")).toBeNull();
});

it("keeps the copy button under the reader's focus when a link comes in", async () => {
  vi.useFakeTimers();
  try {
    let url: string | null = null;
    const adapter = { ...createFixtureAdapter(), commitLinks: async (_: string, commits: readonly string[]) => ({ items: commits.map((commit) => commitLink(commit, url)) }) };
    render(<DataProvider adapter={adapter}><CommitId sha={sha} board="one" /></DataProvider>);
    await act(() => vi.advanceTimersByTimeAsync(100));
    const button = screen.getByRole("button");
    act(() => button.focus());
    url = address;
    await act(() => vi.advanceTimersByTimeAsync(61_000));
    expect(document.activeElement).toBe(button);
    act(() => button.blur());
    expect(screen.getByRole("link").getAttribute("href")).toBe(address);
  } finally {
    vi.useRealTimers();
  }
});

it("keeps the reader's place when the link under the focus becomes a copy button", async () => {
  vi.useFakeTimers();
  try {
    let url: string | null = address;
    const adapter = { ...createFixtureAdapter(), commitLinks: async (_: string, commits: readonly string[]) => ({ items: commits.map((commit) => commitLink(commit, url)) }) };
    render(<DataProvider adapter={adapter}><CommitId sha={sha} board="one" /><CommitId sha={sha} board="one" /></DataProvider>);
    await act(() => vi.advanceTimersByTimeAsync(100));
    act(() => screen.getAllByRole("link")[1].focus());
    url = null;
    await act(() => vi.advanceTimersByTimeAsync(301_000));
    const buttons = screen.getAllByRole("button", { name: "Copy full commit id 5984b0b" });
    expect(buttons).toHaveLength(2);
    expect(document.activeElement).toBe(buttons[1]);
    expect(screen.getAllByText("No GitHub link found")).toHaveLength(1);
    // Only once: a later change must not pull the reader back.
    act(() => buttons[1].blur());
    url = address;
    await act(() => vi.advanceTimersByTimeAsync(61_000));
    expect(screen.getAllByRole("link")).toHaveLength(2);
    url = null;
    await act(() => vi.advanceTimersByTimeAsync(301_000));
    expect(screen.getAllByRole("button")).toHaveLength(2);
    expect(document.activeElement).toBe(document.body);
  } finally {
    vi.useRealTimers();
  }
});

it("offers a short old id as it is, and never asks for its link", async () => {
  const adapter = show(address, { sha: "5984b0b" });
  fireEvent.click(await screen.findByRole("button", { name: "Copy commit id 5984b0b" }));
  expect(writeText).toHaveBeenCalledWith("5984b0b");
  expect(adapter.commitLinks).not.toHaveBeenCalled();
});

it.each([["under_review", "Under review"], ["reviewed", "Reviewed"], ["merged", "Merged"]] as const)("says that a commit is %s", async (kind, word) => {
  show(address, { kind });
  expect((await screen.findByRole("link")).parentElement?.textContent).toBe(`5984b0b↗${word}`);
});

function unseen(props: Partial<Parameters<typeof CommitId>[0]> = {}) {
  const adapter = { ...createFixtureAdapter(), commitLinks: async (_: string, commits: readonly string[]) => ({ items: commits.map((commit) => ({ commit, url: null, state: "not_seen" as const })) }) };
  return render(<DataProvider adapter={adapter}><CommitId sha={sha} board="one" {...props} /></DataProvider>);
}

it("marks a commit that this computer has not seen on GitHub, by eye and by name", async () => {
  unseen();
  const button = await screen.findByRole("button", { name: "Copy full commit id 5984b0b, not on GitHub" });
  expect(button.querySelector("[data-icon=laptop]")).not.toBeNull();
  expect(button.getAttribute("aria-description")).toBe("This computer has not seen it on GitHub");
  fireEvent.focus(button);
  expect(screen.getByText("This computer has not seen it on GitHub. Click to copy.")).toBeTruthy();
  fireEvent.click(button);
  expect(writeText).toHaveBeenCalledWith(sha);
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Copied. This computer has not seen it on GitHub."));
});

it("says it in words where there is room, once for a screen reader", async () => {
  unseen({ words: true });
  await screen.findByRole("button");
  const words = screen.getByText("not on GitHub");
  expect(words.getAttribute("aria-hidden")).toBe("true");
});

it.each([["on GitHub", address], ["without an address", null]])("has no such words or mark for a commit %s", async (_, url) => {
  show(url, { words: true });
  await waitFor(() => expect(document.querySelector("a.commit-ref, button.commit-ref")).not.toBeNull());
  expect(screen.queryByText("not on GitHub")).toBeNull();
  expect(document.querySelector("[data-icon=laptop]")).toBeNull();
});
