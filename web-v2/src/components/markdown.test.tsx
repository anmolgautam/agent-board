// @vitest-environment happy-dom
import { cleanup, render, screen, within } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, it } from "vitest";
import { Markdown, SafeLink } from "./markdown";

afterEach(cleanup);

it("renders all heading levels, paragraphs and visible line breaks", () => {
  const headings = Array.from({ length: 6 }, (_, index) => `${"#".repeat(index + 1)} Heading ${index + 1}`);
  const { container } = render(<Markdown text={[...headings, "", "First line\r\nSecond line", "", "Another paragraph"].join("\n")} />);
  for (let level = 1; level <= 6; level += 1) {
    expect(screen.getByRole("heading", { level }).textContent).toBe(`Heading ${level}`);
  }
  expect([...container.querySelectorAll("p")].map((paragraph) => paragraph.textContent)).toEqual([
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
    expect(within(link).getByText("↗").getAttribute("aria-hidden")).toBe("true");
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

it("keeps raw HTML inert and leaves images, tables and emphasis as text", () => {
  const text = [
    "<script>window.executed = true</script>", "",
    "<img src=x onerror=alert(1)>", "",
    "![image](https://example.test/image.png)", "",
    "| Head | Other |", "| --- | --- |", "| Cell | Other |", "",
    "Plain **bold** and *emphasis* with A & B",
  ].join("\n");
  const { container } = render(<Markdown text={text} />);
  expect(container.querySelector("script, img, table, strong, em, [onerror]")).toBeNull();
  expect(container.textContent).toContain("<script>window.executed = true</script>");
  expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  expect(container.textContent).toContain("![image](https://example.test/image.png)");
  expect(container.textContent).toContain("| Head | Other |");
  expect(container.textContent).toContain("Plain **bold** and *emphasis* with A & B");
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
  expect(screen.getByRole("heading", { name: "Heading" })).toBeTruthy();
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
