import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { expect, test } from "@playwright/test";

test.skip(!process.env.ATTACHMENTS_E2E, "Requires a packaged web build and the disposable attachment fixture.");

interface Fixture {
  origin: string;
  code: string;
  task: string;
}

for (const phone of [false, true]) {
  for (const theme of ["light", "dark"]) {
    const fixtureName = `${phone ? "phone" : "desktop"}-${theme}`;
    test(`${fixtureName} reads and downloads real attachments`, async ({ page }, testInfo) => {
      test.setTimeout(65_000);
      const root = await mkdtemp(join(tmpdir(), "attachment-e2e-"));
      const child = spawn(process.env.ATTACHMENTS_PYTHON || resolve("../.venv/bin/python"),
        [resolve("e2e/attachments_board.py")], {
          cwd: root,
          env: {
            PATH: process.env.PATH,
            PYTHONPATH: [resolve("../src"), resolve("../tests")].join(":"),
            BOARD_HOME: join(root, "board"),
            BOARD_STATE: join(root, "state"),
          },
        });
      const ended = new Promise<void>((resolve) => child.once("close", () => resolve()));
      const input = createInterface({ input: child.stdout });
      let localOrigin = "";
      const foreign: string[] = [];
      page.on("request", (request) => {
        if (localOrigin && new URL(request.url()).origin !== localOrigin) foreign.push(request.resourceType());
      });

      try {
        const fixture = await new Promise<Fixture>((success, failure) => {
          const invalid = () => { clearTimeout(timer); failure(new Error("Fixture failed to start.")); };
          const timer = setTimeout(invalid, 8000);
          child.once("error", invalid);
          child.once("close", invalid);
          input.once("line", (line) => {
            clearTimeout(timer);
            try { success(JSON.parse(line) as Fixture); } catch { invalid(); }
          });
        });
        localOrigin = fixture.origin;
        await page.setViewportSize(phone ? { width: 390, height: 844 } : { width: 1440, height: 900 });
        await page.addInitScript((value) => localStorage.setItem("ab-theme", value), theme);
        try {
          await page.goto(fixture.origin + "/login?code=" + encodeURIComponent(fixture.code));
        } catch {
          throw new Error("Fixture sign-in failed.");
        }
        const taskUrl = fixture.origin + "/tasks/" + fixture.task;
        await page.goto(taskUrl);
        await expect(page.getByText("Please check the attachments.")).toBeVisible();
        const thumbnail = page.getByRole("button", { name: "Open image review-screenshot.png" });
        await thumbnail.scrollIntoViewIfNeeded();
        await expect(thumbnail).toBeEnabled();
        await expect(page.getByText("Attachment pruned")).toBeVisible();
        await expect(page.getByText("This file is too large to preview. Download it to open it.")).toBeVisible();
        await expect(page.getByText("Download to open this PDF.")).toBeVisible();
        await expect(page.getByText("Markdown · 128.1 KiB")).toBeVisible();
        await expect(page.getByRole("button", { name: "Download pruned.md" })).toHaveCount(0);
        if (phone) {
          const photo = await thumbnail.boundingBox();
          const action = await page.getByRole("button", { name: "Download review-screenshot.png" }).boundingBox();
          const textPreview = await page.getByRole("button", { name: "Open preview visual-qa.md" }).boundingBox();
          const textDownload = await page.getByRole("button", { name: "Download visual-qa.md" }).boundingBox();
          expect(photo && action && photo.y + photo.height <= action.y).toBe(true);
          expect(action?.height).toBeGreaterThanOrEqual(44);
          expect(textPreview?.height).toBeGreaterThanOrEqual(44);
          expect(textPreview?.y).toBe(textDownload?.y);
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
        await page.screenshot({ path: testInfo.outputPath(`${fixtureName}.png`) });

        await thumbnail.focus();
        await thumbnail.press("Enter");
        const lightbox = page.getByRole("dialog", { name: "review-screenshot.png" });
        await expect(lightbox.getByRole("button", { name: "Close" })).toBeFocused();
        await expect(lightbox.getByRole("img")).toBeVisible();
        await page.screenshot({ path: testInfo.outputPath(`${fixtureName}-lightbox.png`) });
        await page.keyboard.press("Escape");
        await expect(lightbox).toHaveCount(0);
        await expect(thumbnail).toBeFocused();

        await page.getByRole("button", { name: "Open preview visual-qa.md" }).click();
        const text = page.getByRole("dialog", { name: "visual-qa.md" });
        await expect(text.getByLabel("Markdown preview")).toContainText("<script>example text</script>");
        await expect(text.locator("script")).toHaveCount(0);
        await page.screenshot({ path: testInfo.outputPath(`${fixtureName}-markdown.png`) });
        await text.getByRole("button", { name: "Close" }).click();

        const [download] = await Promise.all([
          page.waitForEvent("download"),
          page.getByRole("button", { name: "Download sample-report.pdf" }).click(),
        ]);
        expect(download.suggestedFilename()).toBe("sample-report.pdf");
        expect(await download.failure()).toBeNull();
        expect((await readFile((await download.path())!)).subarray(0, 5).toString()).toBe("%PDF-");

        await page.getByRole("button", { name: "Open preview busy.md" }).click();
        await expect(page.getByRole("dialog", { name: "busy.md" }).getByRole("button", { name: "Retry" })).toBeVisible();
        await page.getByRole("dialog", { name: "busy.md" }).getByRole("button", { name: "Close" }).click();
        await expect(page.getByText("Attachment unavailable.")).toBeVisible();
        if (!phone && theme === "light") {
          for (const [name, attempt, failureStatus] of [["missing.png", "a-6", 410], ["busy.md", "a-8", 503]] as const) {
            const control = page.getByRole("button", { name: `Download ${name}` });
            const response = await page.request.get(fixture.origin + "/api/v1/attachments/" + attempt);
            expect(response.status()).toBe(failureStatus);
            const [failed] = await Promise.all([
              page.waitForEvent("download", { timeout: 1500 }).catch(() => undefined),
              control.click(),
            ]);
            const attempts = (await readFile(join(root, "download-attempts"), "utf-8")).trim().split("\n");
            expect(attempts.filter((id) => id === attempt)).toHaveLength(2);
            await expect(page).toHaveURL(taskUrl);
            expect(failed).toBeUndefined();
          }
        }
        if (phone && theme === "dark") {
          const download = page.getByRole("button", { name: "Download busy.md" });
          const card = page.locator(".task-attachment").filter({ has: download });
          await download.click();
          const issue = card.getByText("Attachment unavailable.");
          await expect(issue).toBeVisible();
          await expect(card.getByRole("button", { name: "Retry" })).toBeVisible();
          const control = await download.boundingBox();
          const notice = await issue.boundingBox();
          expect(control?.height).toBe(44);
          expect(control && notice && control.y + control.height <= notice.y).toBe(true);
        }
        expect(foreign).toEqual([]);
      } finally {
        input.close();
        child.stdin.end();
        const force = setTimeout(() => child.kill("SIGTERM"), 8000);
        await ended;
        clearTimeout(force);
        await rm(root, { recursive: true, force: true });
      }
    });
  }
}
