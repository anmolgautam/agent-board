import { expect, test } from "@playwright/test";

const shots = [
  { name: "desktop-light", width: 1440, height: 900, theme: "light" },
  { name: "desktop-dark", width: 1440, height: 900, theme: "dark" },
  { name: "phone-light", width: 390, height: 844, theme: "light" },
  { name: "phone-dark", width: 390, height: 844, theme: "dark" },
] as const;

for (const shot of shots) {
  test(`gallery ${shot.name} has no CSP violation`, async ({ page }) => {
    const violations: string[] = [];
    await page.addInitScript((theme) => {
      localStorage.setItem("ab-theme", theme);
      const record = window as unknown as { __csp: string[] };
      record.__csp = [];
      document.addEventListener("securitypolicyviolation", (event) => {
        const hit = event as SecurityPolicyViolationEvent;
        record.__csp.push(`${hit.violatedDirective} ${hit.blockedURI}`);
      });
    }, shot.theme);
    await page.setViewportSize({ width: shot.width, height: shot.height });
    await page.goto("/gallery");
    await expect(page.getByRole("heading", { name: "Component gallery" })).toBeVisible();
    const root = page.locator("html");
    if (shot.theme === "dark") await expect(root).toHaveClass(/dark/);
    else await expect(root).not.toHaveClass(/dark/);
    await page.reload();
    await expect(root).toHaveAttribute("data-theme", shot.theme);
    await page.getByRole("tab", { name: "workspace" }).focus();
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("tab", { name: "dashboard" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("tabpanel", { name: "dashboard" })).toHaveText("Showing dashboard");
    if (shot.width >= 1024) {
      await page.getByRole("separator", { name: "Resize task list" }).focus();
      await page.keyboard.press("ArrowRight");
      await expect(page.getByRole("separator", { name: "Resize task list" })).toHaveAttribute("aria-valuenow", "380");
    }
    await page.getByTestId("live-reveal").click();
    await expect(page.getByTestId("live-reveal")).toContainText("longer tail");
    await page.getByRole("button", { name: "Jump" }).click();
    await page.getByRole("textbox", { name: "Filter tasks" }).fill("gallery");
    await expect(page.getByRole("option", { name: /T78/ })).toBeVisible();
    await expect(page.getByRole("option", { name: /T71/ })).toHaveCount(0);
    const found = await page.evaluate(() => (window as unknown as { __csp: string[] }).__csp);
    violations.push(...found);
    expect(violations).toEqual([]);
    await page.screenshot({ path: `shots/gallery-${shot.name}.png`, fullPage: true });
  });
}

test("reduced motion shows the live post at once", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.addInitScript(() => {
    localStorage.setItem("ab-theme", "light");
  });
  await page.goto("/gallery");
  await expect(page.getByTestId("live-reveal")).toContainText("longer tail", { timeout: 300 });
});
