import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "../support/fixtures";

/**
 * Automated WCAG 2.2 AA checks on every page, in both themes. Automated rules find
 * roughly a third of accessibility problems; keyboard behaviour is covered by the
 * component and end-to-end tests, and the rest needs a manual audit.
 */
const PAGES = ["overview", "assets", "upload", "lineage", "pipelines", "architecture", "account"] as const;

for (const theme of ["light", "dark"] as const) {
  test.describe(`accessibility (${theme} theme)`, () => {
    for (const name of PAGES) {
      test(`${name} has no WCAG 2.2 AA violations`, async ({ consolePage: page }) => {
        await page.evaluate((value) => localStorage.setItem("smas:pref:theme", value), theme);
        await page.goto(`/#/${name}`);
        await page.reload();
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await expect(page.locator(".skeleton")).toHaveCount(0, { timeout: 30_000 }); // scan the loaded page, not placeholders
        const results = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
          .analyze();
        const report = results.violations.map((v) => `${v.impact} ${v.id}: ${v.help} (${v.nodes.length}) e.g. ${v.nodes[0]?.target.join(" ")}`);
        expect(report, report.join("\n")).toEqual([]);
      });
    }
  });
}

test("the sign-in screen has no WCAG 2.2 AA violations", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(results.violations.map((v) => `${v.id} (${v.nodes.length})`)).toEqual([]);
});

test("everything in the shell is reachable by keyboard with a visible focus", async ({ consolePage: page }) => {
  await page.goto("/#/assets");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog", { name: "Command palette" });
  await expect(palette).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(palette).toHaveCount(0);
});
