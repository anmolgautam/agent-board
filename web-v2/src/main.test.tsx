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

  it("enables the live stream on the packaged workspace", async () => {
    await import("./main");
    expect(render).toHaveBeenCalledTimes(1);
    const tree = render.mock.calls[0]?.[0] as { props: { children: { props: { live?: boolean } } } };
    expect(tree.props.children.props.live).toBe(true);
  });
});
