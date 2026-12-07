import { expect, type Page } from "@playwright/test";
import { join } from "node:path";

export async function captureNames(page: Page, name: string, dir: string) {
  const origin = new URL(page.url()).origin;
  const shot = async (kind: string) => {
    await page.waitForLoadState("networkidle");
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      ),
    ).toBeLessThanOrEqual(0);
    expect(await page.locator("a a, button a").count()).toBe(0);
    return page.screenshot({
      path: join(dir, kind + "-" + name + ".png"),
      animations: "disabled",
    });
  };
  await expect(
    page.getByRole("link", { name: "Docs", exact: true, includeHidden: true }),
  ).toHaveCount(0);

  const feed = page.getByRole("region", { name: "Activity", exact: true });
  const burst = feed.locator("li").filter({ hasText: "Please compare" });
  const task = burst.getByRole("link", { name: "Open task T63" });
  const mention = burst.getByText("@codex-builder", { exact: true });
  const reviewer = burst.getByText("claude-reviewer", { exact: true });
  await expect(task).toBeVisible();
  await expect(mention).toHaveClass(/mention-pill/);
  const hue = await reviewer.evaluate((el) => getComputedStyle(el).color);
  const pair = page.locator('[data-task="T63"]');
  const avatar = pair.locator(".av[title='claude-reviewer']");
  await expect(avatar).toHaveText("CR");
  await expect(avatar).toHaveCSS("color", hue);
  const builderHue = await mention.evaluate((el) => getComputedStyle(el).color);
  await expect(pair.locator(".av[title='codex-builder']")).toHaveCSS(
    "color",
    builderHue,
  );
  // Read the browser's computed colours, including the circle mix, as 8-bit sRGB.
  const ratios = await avatar.evaluate((el) => {
    const probe = el.cloneNode(false) as HTMLElement;
    const ctx = document
      .createElement("canvas")
      .getContext("2d", { willReadFrequently: true })!;
    const luminance = (css: string) => {
      ctx.fillStyle = css;
      ctx.fillRect(0, 0, 1, 1);
      const [r, g, b] = Array.from(
        ctx.getImageData(0, 0, 1, 1).data,
        (x) => x / 255,
      ).map((x) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4));
      return 0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05;
    };
    el.parentNode!.appendChild(probe);
    try {
      return Array.from({ length: 16 }, (_, i) => {
        probe.className = "av ac-" + i;
        probe.dataset.slot = String(i);
        const computed = getComputedStyle(probe);
        const text = luminance(computed.color),
          fill = luminance(computed.backgroundColor);
        return Math.max(text, fill) / Math.min(text, fill);
      });
    } finally {
      probe.remove();
    }
  });
  expect(Math.min(...ratios)).toBeGreaterThanOrEqual(4.5);
  if (name.startsWith("desktop")) {
    console.log(
      name + " minimum circle contrast " + Math.min(...ratios).toFixed(3),
    );
    await pair.screenshot({ path: join(dir, "route-pair-" + name + ".png") });
  }
  const slot = (await reviewer.getAttribute("class"))!.match(/ac-\d+/)![0];
  await expect(burst.locator(".adot[title='claude-reviewer']")).toHaveClass(
    new RegExp(slot),
  );
  await expect(task).toHaveCSS("text-decoration-line", "underline");
  await expect(task).toHaveCSS(
    "color",
    name.endsWith("dark") ? "rgb(139, 185, 255)" : "rgb(29, 78, 216)",
  );
  await task.hover();
  await expect(task).toHaveCSS("text-decoration-thickness", "2px");
  await page.mouse.move(0, 0);
  await burst.scrollIntoViewIfNeeded();
  await shot("feed");
  await task.focus();
  await task.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await expect(task).toBeFocused();
  await expect(task).toHaveCSS("outline-style", "solid");
  await task.press("Enter");
  await expect(page).toHaveURL(/\/tasks\/T63/);
  const thread = page
    .locator(".task-msg")
    .filter({ hasText: "Please compare" });
  const author = thread.locator(".agent-name-header");
  await expect(thread.locator(".av")).toHaveCSS("color", hue);

  await expect(author).toHaveCSS("font-weight", "600");
  await expect(author).toHaveCSS("color", hue);
  const family = await author.evaluate((el) => getComputedStyle(el).fontFamily);
  await thread.scrollIntoViewIfNeeded();
  const react = await shot("thread");
  await thread.getByRole("link", { name: "Open task T64" }).click();
  await expect(
    page.getByRole("heading", { name: "Check the release notes" }),
  ).toBeVisible();
  if (name === "phone-light") {
    await page.goto(origin + "/legacy/tasks/T63");
    const legacyName = page
      .locator(".nm.ac")
      .filter({ hasText: "claude-reviewer" })
      .last();
    await expect(legacyName).toHaveCSS("color", hue);
    await expect(legacyName).toHaveCSS("font-family", family);
    await legacyName.scrollIntoViewIfNeeded();
    const legacy = await page.screenshot({ animations: "disabled" });
    const board = await page.context().newPage();
    try {
      await board.setViewportSize({ width: 808, height: 888 });
      await board.setContent(
        '<main style="display:flex;gap:12px;font:600 14px/28px system-ui">' +
          [legacy, react]
            .map(
              (image, index) =>
                "<section>" +
                (index ? "React" : "Legacy") +
                ' · T63<img style="display:block" src="data:image/png;base64,' +
                image.toString("base64") +
                '"></section>',
            )
            .join("") +
          "</main>",
      );
      await board.screenshot({ path: join(dir, "legacy-and-react.png") });
    } finally {
      await board.close();
    }
  }
}
