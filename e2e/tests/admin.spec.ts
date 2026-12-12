import { expect, signIn, test } from "../support/fixtures";

/**
 * Platform administration needs platform-admin credentials (E2E_ADMIN_EMAIL /
 * E2E_ADMIN_PASSWORD). Without them these tests are reported as skipped, never passed.
 */
test.describe("platform administration", () => {
  test.beforeEach(({ env }) => {
    test.skip(!env.admin, "set E2E_ADMIN_EMAIL and E2E_ADMIN_PASSWORD to run administration tests");
  });

  test("disabling a user signs them out at once; enabling lets them back in", async ({ browser, env }) => {
    const tenant = env.tenants[1];
    const adminContext = await browser.newContext();
    const userContext = await browser.newContext();
    const admin = await adminContext.newPage();
    const member = await userContext.newPage();
    await signIn(member, tenant);
    await signIn(admin, { email: env.admin!.email, password: env.admin!.password, isolated: false }, "#/administration");

    const row = admin.getByRole("row").filter({ hasText: tenant.email });
    await row.getByRole("button", { name: /^Users of/ }).click();
    const drawer = admin.getByRole("dialog", { name: /^Users ·/ });
    const item = drawer.getByRole("listitem").filter({ hasText: tenant.email });
    await item.getByRole("button", { name: "Disable" }).click();
    await admin.getByRole("dialog", { name: `Disable ${tenant.email}?` }).getByRole("button", { name: "Disable user" }).click();
    await expect(item.getByRole("button", { name: "Enable" })).toBeVisible();

    await member.evaluate(() => { window.location.hash = "#/assets"; });
    await expect(member.getByRole("button", { name: "Sign in" })).toBeVisible();

    await item.getByRole("button", { name: "Enable" }).click();
    await expect(item.getByRole("button", { name: "Disable" })).toBeVisible();
    await signIn(member, tenant);
    await adminContext.close();
    await userContext.close();
  });

});

test("a workspace user never sees or reaches platform administration", async ({ consolePage: page }) => {
  await expect(page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "Administration" })).toHaveCount(0);
  await page.goto("/#/administration");
  await expect(page.getByRole("heading", { name: "Overview", level: 1 })).toBeVisible();
});
