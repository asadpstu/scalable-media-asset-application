import { expect, signIn, test } from "../support/fixtures";

test.describe("authentication and sessions", () => {
  test("rejects wrong credentials without revealing which part was wrong", async ({ page, env }) => {
    await page.goto("/");
    await page.getByLabel("Email").fill(`nobody-${env.runId}@e2e.example`); // an unknown account: same answer as a wrong password
    await page.getByLabel("Password").fill("definitely-not-the-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert")).toContainText(/invalid|incorrect/i);
    await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
  });

  test("a new tab signs in silently with the HttpOnly refresh cookie, which scripts cannot read", async ({ consolePage: page }) => {
    const context = page.context();
    const cookie = (await context.cookies()).find((c) => c.name === "smas_refresh");
    expect(cookie, "refresh cookie set").toBeDefined();
    expect(cookie).toMatchObject({ httpOnly: true, secure: true, sameSite: "Strict", path: "/api/v1/auth" });
    expect(await page.evaluate(() => document.cookie)).not.toContain("smas_refresh");
    // sessionStorage is per tab: the second tab can only be signed in through the cookie
    const second = await context.newPage();
    const refreshed = second.waitForResponse((r) => r.url().endsWith("/api/v1/auth/refresh") && r.status() === 200);
    await second.goto("/#/assets");
    await refreshed;
    await expect(second.getByRole("heading", { name: "Assets", level: 1 })).toBeVisible();
  });

  test("signing out revokes the session: a reload stays signed out", async ({ page, tenantA }) => {
    await signIn(page, tenantA);
    await page.getByRole("button", { name: /account menu/i }).click();
    await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
  });

  test("one device can be signed out on its own, then every device at once", async ({ browser, tenantB }) => {
    const laptop = await browser.newContext();
    // a distinct client, so its row in the device list is unambiguous
    const phone = await browser.newContext({ userAgent: "Mozilla/5.0 (Android 14; Mobile; rv:128.0) Gecko/128.0 Firefox/128.0" });
    const laptopPage = await laptop.newPage();
    const phonePage = await phone.newPage();
    await signIn(laptopPage, tenantB);
    await signIn(phonePage, tenantB);

    await laptopPage.getByRole("button", { name: /account menu/i }).click();
    await laptopPage.getByRole("menuitem", { name: "Account & security" }).click();
    const devices = laptopPage.getByRole("list", { name: "Signed-in devices" });
    await expect(devices.getByRole("listitem").filter({ hasText: "This device" })).toHaveCount(1);
    const phoneRows = devices.getByRole("button", { name: "Sign out Firefox on Android" });
    await expect(phoneRows.first()).toBeVisible();
    // the phone's session plus any left behind by an interrupted earlier run
    while ((await phoneRows.count()) > 0) {
      const before = await phoneRows.count();
      const revoked = laptopPage.waitForResponse((r) => r.request().method() === "DELETE" && /\/api\/v1\/auth\/sessions\/[0-9a-f-]{36}$/.test(r.url()));
      await phoneRows.first().click();
      await laptopPage.getByRole("dialog").getByRole("button", { name: "Sign out session" }).click();
      expect((await revoked).status()).toBe(204);
      await expect(phoneRows).toHaveCount(before - 1);
    }
    // the phone is out at its next request; the laptop is untouched
    await phonePage.evaluate(() => { window.location.hash = "#/assets"; });
    await expect(phonePage.getByRole("button", { name: "Sign in" })).toBeVisible();
    await expect(devices.getByRole("listitem").filter({ hasText: "This device" })).toHaveCount(1);

    // sign out everywhere: a second browser that is still signed in loses its session too
    const desktop = await browser.newContext();
    const desktopPage = await desktop.newPage();
    await signIn(desktopPage, tenantB);
    await laptopPage.getByRole("button", { name: "Sign out everywhere" }).click();
    await laptopPage.getByRole("dialog").getByRole("button", { name: "Sign out everywhere" }).click();
    await expect(laptopPage.getByRole("button", { name: "Sign in" })).toBeVisible();
    // (an in-page navigation, so nothing but the revoked tokens decides the outcome)
    await desktopPage.evaluate(() => { window.location.hash = "#/assets"; });
    await expect(desktopPage.getByRole("button", { name: "Sign in" })).toBeVisible();
    await Promise.all([laptop.close(), phone.close(), desktop.close()]);
  });
});
