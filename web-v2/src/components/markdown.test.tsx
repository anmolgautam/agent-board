// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import { Lexer } from "marked";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, it, vi } from "vitest";
import { Markdown, markdownLabel, SafeLink } from "./markdown";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("styles every Markdown heading level without adding to the page outline", () => {
  const headings = Array.from({ length: 6 }, (_, index) => `${"#".repeat(index + 1)} Heading ${index + 1}`);
  const { container } = render(<Markdown text={[...headings, "", "First line\r\nSecond line", "", "Another paragraph"].join("\n")} />);
  expect(screen.queryAllByRole("heading")).toHaveLength(0);
  expect([...container.querySelectorAll("p.markdown-heading")].map((heading) => heading.textContent)).toEqual(
    headings.map((_, index) => `Heading ${index + 1}`),
  );
  expect([...container.querySelectorAll("p:not(.markdown-heading)")].map((paragraph) => paragraph.textContent)).toEqual([
    "First lineSecond line", "Another paragraph",
  ]);
  expect(container.querySelector("p br")).not.toBeNull();
});

it("renders ordered and nested bullet lists, quotes and code without interpreting code contents", () => {
  const text = [
    "4. First", "   - Nested", "5. Second", "", "> Quote with `<tag>`", "> Next line", "",
    "~~~html", "<img src=x>", "~~~",
  ].join("\n");
  const { container } = render(<Markdown text={text} />);
  const ordered = container.querySelector("ol");
  expect(ordered?.start).toBe(4);
  expect(ordered?.querySelector("li ul li")?.textContent).toBe("Nested");
  expect(container.querySelector("blockquote code")?.textContent).toBe("<tag>");
  expect(container.querySelector("blockquote br")).not.toBeNull();
  expect(container.querySelector("pre code")?.textContent).toBe("<img src=x>");
  expect(container.querySelector("img")).toBeNull();
});

it("only links explicit HTTP(S) destinations and marks external links", () => {
  const text = [
    "[HTTP](http://example.test) [HTTPS](https://example.test/path_(a)?q=a&b=2)",
    "[JavaScript](javascript:example()) [Data](data:text/plain,hello) [Mail](mailto:a@example.test)",
    "[Relative](/all) [Protocol-relative](//example.test) [Entity](javascript&#58;example())",
  ].join("\n");
  render(<Markdown text={text} />);
  const links = screen.getAllByRole("link");
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "http://example.test", "https://example.test/path_(a)?q=a&b=2",
  ]);
  for (const link of links) {
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(link.getAttribute("target")).toBe("_blank");
    const marker = within(link).getByText("↗");
    expect(marker.getAttribute("aria-hidden")).toBe("true");
    expect(marker.textContent).toBe("\u00a0↗");
  }
  expect(screen.getByRole("link", { name: "HTTPS" })).toBeTruthy();
});

it("uses the same URL policy for links outside Markdown", () => {
  const { container } = render(<>
    <SafeLink href="https://example.test/pull/42">PR 42</SafeLink>
    <SafeLink href="file:///other/location">Local path</SafeLink>
    <SafeLink href="https://">Incomplete URL</SafeLink>
  </>);
  const link = screen.getByRole("link", { name: "PR 42" });
  expect(link.getAttribute("href")).toBe("https://example.test/pull/42");
  expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(container.textContent).toContain("Local path");
  expect(container.textContent).toContain("Incomplete URL");
});

it("autolinks bare web URLs outside code, link labels and literal markup", () => {
  const text = [
    "See (https://example.test/path_(a)?q=a&amp;b=2), HTTP://example.test/docs!",
    "www.example.test and name@example.test stay plain.",
    "[https://label.test](https://target.test), `https://code.test` and <img src='https://image.test'>",
    "~~strike~~",
  ].join("\n");
  const { container } = render(<Markdown text={text} />);
  const links = screen.getAllByRole("link");
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "https://example.test/path_(a)?q=a&b=2", "HTTP://example.test/docs", "https://target.test",
  ]);
  expect(container.textContent).toContain("↗), HTTP://example.test/docs\u00a0↗!");
  expect(container.textContent).toContain("~~strike~~");
  for (const link of links) expect(link.getAttribute("rel")).toBe("noopener noreferrer");
});

it("decodes basic named and numeric references once as text and preserves code literally", () => {
  const source = "Q&amp;A &lt;img src=x&gt; &quot;x&quot; &#39; &#65; &#x1F600; &#38;amp; &amp;lt; `&lt; &#65;`";
  const { container } = render(<Markdown text={source} />);
  expect(container.textContent).toBe("Q&A <img src=x> \"x\" ' A 😀 &amp; &lt; &lt; &#65;");
  expect(container.querySelector("img")).toBeNull();
});

it("keeps raw HTML inert and leaves images, tables and single-star emphasis as text", () => {
  const text = [
    "<script>window.executed = true</script>", "",
    "<img src=x onerror=alert(1)>", "",
    "![image](https://example.test/image.png)", "",
    "| Head | Other |", "| --- | --- |", "| Cell | Other |", "",
    "Plain **bold** and *emphasis* with A & B",
  ].join("\n");
  const { container } = render(<Markdown text={text} />);
  expect(container.querySelector("script, img, table, em, [onerror]")).toBeNull();
  expect(container.textContent).toContain("<script>window.executed = true</script>");
  expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  expect(container.textContent).toContain("![image](https://example.test/image.png)");
  expect(container.textContent).toContain("| Head | Other |");
  expect(container.textContent).toContain("Plain bold and *emphasis* with A & B");
  expect(container.querySelector("strong")?.textContent).toBe("bold");
});

it("sets and updates the CSS line limit only for a positive integer", () => {
  const text = "# Heading\n\nOne\nTwo\nThree";
  const { container, rerender } = render(<Markdown text={text} clamp={2} />);
  const root = container.firstElementChild as HTMLElement;
  expect(root.style.getPropertyValue("--markdown-clamp")).toBe("2");
  rerender(<Markdown text={text} clamp={3} />);
  expect(root.style.getPropertyValue("--markdown-clamp")).toBe("3");
  rerender(<Markdown text={text} clamp={-1} />);
  expect(root.style.getPropertyValue("--markdown-clamp")).toBe("");
  expect(screen.getByText("Heading", { selector: "p.markdown-heading" })).toBeTruthy();
});

it.each(["a", "😀"])("passes at most 4 KiB of an input of %s to the lexer for a snippet", (character) => {
  const lex = vi.spyOn(Lexer, "lex");
  const source = character.repeat(5000);
  const { rerender } = render(<Markdown text={source} clamp={2} />);
  const bytes = new TextEncoder();
  const prefix = lex.mock.calls[0][0];
  expect(bytes.encode(prefix).byteLength).toBe(4096);
  expect(source.startsWith(prefix)).toBe(true);
  expect([...prefix].every((unit) => unit === character)).toBe(true);
  rerender(<Markdown text={source} />);
  expect(lex.mock.calls[1][0]).toBe(source);
});

it("renders the source as plain text after a non-range lexer error", () => {
  vi.spyOn(Lexer, "lex").mockImplementationOnce(() => { throw new Error("Test lexer failure"); });
  const source = "# Plain fallback\n<script>inert</script>";
  const { container } = render(<Markdown text={source} />);
  expect(container.querySelector("script, .markdown-heading")).toBeNull();
  expect(container.textContent).toBe(source);
});

it.each(["> ".repeat(4096), "- ".repeat(40), `- ${"> ".repeat(4096)}`])("bounds hostile block nesting %#", (prefix) => {
  const source = `${prefix}<script>example</script>`;
  const start = performance.now();
  const { container } = render(<Markdown text={source} />);
  expect(performance.now() - start).toBeLessThan(2000);
  expect(container.querySelector("blockquote, ul, script") === null).toBe(true);
  expect(container.textContent === source).toBe(true);
});

it("renders a hostile 128 KiB input within the render budget", () => {
  const tail = "\n\n<script>example</script>\n\n<img src=x onerror=example()>\n\n[bad](javascript:example())";
  const source = "[a](".repeat(32768).slice(0, 128 * 1024 - tail.length) + tail;
  expect(new TextEncoder().encode(source).byteLength).toBe(128 * 1024);
  const start = performance.now();
  const markup = renderToStaticMarkup(<Markdown text={source} />);
  expect(performance.now() - start).toBeLessThan(2000);
  expect(markup).toContain("&lt;script&gt;example&lt;/script&gt;");
  expect(markup).toContain("&lt;img src=x onerror=example()&gt;");
  expect(markup).not.toMatch(/<(?:script|img|a)\b/);
  expect(markup.includes("javascript:")).toBe(false);
});

it.each(["**a", "/**/", " **a/", "**a** ", "*", "** "])("renders 128 KiB of the mark %j within the render budget", (mark) => {
  const start = performance.now();
  renderToStaticMarkup(<Markdown text={`**a${mark.repeat(Math.floor((128 * 1024 - 3) / mark.length))}`} />);
  expect(performance.now() - start).toBeLessThan(2000);
});

it("keeps a block's closing full stops in their own span, so a line clamp can drop them before its ellipsis", () => {
  const { container } = render(<Markdown text={"Ship it?\n\nThe focus ring.\n\n- one item.\n- two\n\nwait...\n\n# Done."} />);
  expect([...container.querySelectorAll(".markdown-stop")].map((stop) => stop.textContent)).toEqual([".", ".", "...", "."]);
  expect([...container.querySelectorAll("p, li")].map((block) => block.textContent)).toEqual(["Ship it?", "The focus ring.", "one item.", "two", "wait...", "Done."]);
  expect(container.querySelector("p")?.querySelector(".markdown-stop")).toBeNull();
});

it("drops the stop that would sit before a clamped snippet's ellipsis", () => {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.classList.contains("markdown")) return new DOMRect(0, 0, 400, 2 * 20);
    if (this.closest("p")?.textContent?.startsWith("Hidden")) return new DOMRect(0, 2 * 20, 400, 20);
    return new DOMRect(0, 20, 400, 20);
  });
  const { container } = render(<Markdown text={"Shown first.\n\nShown second.\n\nHidden third."} clamp={2} />);
  const stops = [...container.querySelectorAll(".markdown-stop")];
  expect(stops.map((stop) => stop.hasAttribute("data-cut"))).toEqual([false, true, false]);
});

it("can highlight board mentions in prose while leaving email, URLs, links and code literal", () => {
  const source = "Ask @codex-builder, @OWNER and @team:ui about T9. a@example.test é@example.test `@code` [@label](https://example.test/) https://example.test/@path";
  const { container, rerender } = render(<Markdown text={source} />);
  expect(container.querySelector(".feed-mention")).toBeNull();

  rerender(<Markdown text={source} mentions />);
  const chips = [...container.querySelectorAll(".feed-mention")];
  expect(chips.map((chip) => chip.textContent)).toEqual(["@codex-builder", "@OWNER", "@team:ui"]);
  expect(chips[1]?.classList.contains("feed-mention-owner")).toBe(true);
  expect(container.querySelector("code")?.textContent).toBe("@code");
  expect(container.textContent).toContain("about T9. a@example.test");
  expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
    "https://example.test/", "https://example.test/@path",
  ]);
});

it("shows two-star passages as bold, with code, links and mentions inside", () => {
  const source = "Two findings, both **high**: **see `a**b.py` and [the notes](https://example.test/n) with @codex-builder.** Done **now**.";
  const { container } = render(<Markdown text={source} mentions />);
  const bold = [...container.querySelectorAll("strong")];
  expect(bold.map((node) => node.textContent)).toEqual(["high", "see a**b.py and the notes\u00a0↗ with @codex-builder.", "now"]);
  expect(bold[1]?.querySelector("code")?.textContent).toBe("a**b.py");
  expect(bold[1]?.querySelector("a")?.getAttribute("href")).toBe("https://example.test/n");
  expect(bold[1]?.querySelector(".feed-mention")?.textContent).toBe("@codex-builder");
});

it.each([
  "Run src/*.py and tests/*.py",
  "Run **/*.ts and src/**/*.tsx, then lib/** and docs/**",
  "Files: src/**/*.py, **/*.ts and **.md, **.css",
  "Keep some_name_here, __init__.py and __all__ as they are",
  "Pass *args and **kwargs, or f(**one, **two)",
  "x**2 + y**2 and 2**3**4",
  "A lone ** and one more ** here",
  "Not closed **here",
  "*one star* and _one line_ and __two lines__",
])("keeps every character of file patterns, names and lone stars: %s", (source) => {
  const { container } = render(<Markdown text={source} />);
  expect(container.textContent).toBe(source);
  expect(container.querySelector("strong, em")).toBeNull();
  expect(markdownLabel(source)).toBe(source);
});

it("keeps a file pattern inside and beside a bold passage", () => {
  const { container } = render(<Markdown text="**Only src/**/*.ts and lib/*.py change**, not **/*.css" />);
  expect(container.querySelector("strong")?.textContent).toBe("Only src/**/*.ts and lib/*.py change");
  expect(container.textContent).toBe("Only src/**/*.ts and lib/*.py change, not **/*.css");
});

it("puts a bold ending's full stop in its own span, so a line clamp can drop it", () => {
  const { container } = render(<Markdown text={"**All checks pass.**\n\nMore"} />);
  expect(container.querySelector("strong .markdown-stop")?.textContent).toBe(".");
});

it.each([
  ["bold", "**", "", "yy** end"],
  ["bold with code", "**one `", "", "yy` two** end"],
  ["the opening mark of bold", "", " *", "*yy** end"],
  ["the opening mark of bold, after both stars", "", " **", "yy** end"],
  ["the closing mark of bold", "**", "*", "* end"],
  ["code", "`", "", "yy` end"],
  ["a link's words", "[", "", "yy](https://example.test/) end"],
  ["a link's address", "[label](https://example.test/", "", "yy) end"],
])("shows no loose mark when a snippet is cut inside %s", (_where, open, close, rest) => {
  const shown = `start ${open}`;
  const text = `${shown}${"x".repeat(4096 - shown.length - close.length)}${close}${rest}`;
  const { container } = render(<Markdown text={text} clamp={2} />);
  expect(container.textContent).toMatch(/^start \w/);
  expect(container.textContent).not.toMatch(/[*`[\]()]/);
});
