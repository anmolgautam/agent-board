// @vitest-environment happy-dom
import { beforeEach, describe, expect, it, vi } from "vitest";

const render = vi.fn();

vi.mock("react-dom/client", () => ({ createRoot: () => ({ render }) }));
vi.mock("./app/app", () => ({ App: () => null }));
vi.mock("./gallery", () => ({ Gallery: () => null }));

describe("entry point", () => {
  beforeEach(() => {
    render.mockClear();
    document.body.innerHTML = '<div id="root"></div>';
  });

  it("does not join a live stream the server does not have yet", async () => {
    await import("./main");
    expect(render).toHaveBeenCalledTimes(1);
    const tree = render.mock.calls[0]?.[0] as { props: { children: { props: { live?: boolean } } } };
    expect(tree.props.children.props.live ?? false).toBe(false);
  });
});
