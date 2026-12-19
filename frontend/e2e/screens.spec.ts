import { type Page, expect, test } from "@playwright/test";

import { signIn } from "./support";

/** Screenshots for the manual comparison with the wireframes (not asserted). */
test("capture the 5a screens", async ({ page }) => {
  const shot = (name: string) => page.screenshot({ path: `e2e-screenshots/${name}.png`, fullPage: true });
  const open = async (target: Page, path: string, testId: string) => {
    await target.goto(path);
    await expect(target.getByTestId(testId)).toBeVisible();
    await target.waitForLoadState("networkidle");
  };
  await page.goto("/login");
  await page.waitForTimeout(1200); // let the reflection ticks finish rising
  await shot("login");
  await page.goto("/login?error=invalid");
  await page.waitForTimeout(1200);
  await shot("login-error");
  await signIn(page, "super_admin");
  await shot("overview-stub");
  await page.getByTestId("user-menu").click();
  await expect(page.getByRole("menu")).toBeVisible();
  await shot("user-menu");
  await page.keyboard.press("Escape");
  await open(page, "/account", "page-account");
  await shot("account-profile");
  await open(page, "/account/tokens", "page-account-tokens");
  await page.getByLabel("Name").fill("screenshot-token");
  await page.getByLabel("Expires after").selectOption("never");
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByTestId("new-token")).toBeVisible();
  await shot("account-tokens");
  await open(page, "/account/preferences", "page-account-preferences");
  await shot("account-preferences");
  await signIn(page, "data_analyst");
  await shot("markets-stub-analyst");
});
