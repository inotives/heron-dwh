import { expect, test } from "@playwright/test";

import { account, signIn, watchConsole } from "./support";

test.describe("account settings", () => {
  test("edit the display name", async ({ page }) => {
    const problems = watchConsole(page);
    await signIn(page, "data_analyst");
    await page.goto("/account");
    const name = `E2E Analyst ${Date.now()}`;
    await page.getByLabel("Display name").fill(name);
    await page.getByRole("button", { name: "Save profile" }).click();
    await expect(page.getByText("Profile saved.")).toBeVisible();
    await page.reload();
    await expect(page.getByLabel("Display name")).toHaveValue(name);
    await page.getByTestId("user-menu").click();
    await expect(page.getByRole("menu")).toContainText(name);
    expect(problems).toEqual([]);
  });

  test("create a never-expiring token, see it once, list it and revoke it", async ({ page, request }) => {
    const problems = watchConsole(page);
    await signIn(page, "data_engineer");
    await page.goto("/account/tokens");
    const name = `e2e-never-${Date.now()}`;
    await page.getByLabel("Name").fill(name);
    await page.getByLabel("Expires after").selectOption("never");
    await expect(page.getByRole("note")).toContainText("never expires");
    await page.getByRole("button", { name: "Create token" }).click();

    const box = page.getByTestId("new-token");
    await expect(box).toContainText(`Token "${name}" created`);
    const token = (await box.locator("code").textContent())?.trim() ?? "";
    expect(token).toMatch(/^heron_pat_[A-Za-z0-9_-]{43}$/);

    const row = page.getByTestId("token-row").filter({ hasText: name });
    await expect(row).toHaveAttribute("data-status", "never");
    await expect(row).toContainText("Never expires");
    await page.getByRole("button", { name: "Never expires" }).click();
    await expect(page.getByTestId("token-row").filter({ hasText: name })).toBeVisible();

    // The token works on /mcp through the backend until it is revoked; the
    // harness gives the backend URL. The plaintext never appears again.
    const backend = process.env.E2E_BACKEND_URL as string;
    const mcp = (value: string) =>
      request.post(`${backend}/mcp`, {
        headers: {
          Authorization: `Bearer ${value}`,
          Accept: "application/json, text/event-stream",
          "Content-Type": "application/json",
        },
        data: {
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "e2e", version: "1" } },
        },
      });
    expect((await mcp(token)).status()).toBe(200);

    await page.reload();
    await expect(page.getByTestId("new-token")).toHaveCount(0);
    expect(await page.content()).not.toContain(token);

    const listed = page.getByTestId("token-row").filter({ hasText: name });
    await listed.getByRole("button", { name: `Revoke ${name}` }).click();
    await listed.getByRole("button", { name: `Confirm revoke ${name}` }).click();
    await expect(listed).toHaveAttribute("data-status", "revoked");
    expect((await mcp(token)).status()).toBe(401);
    expect(problems).toEqual([]);
  });

  test("a 90-day token shows its expiry date", async ({ page }) => {
    await signIn(page, "data_analyst");
    await page.goto("/account/tokens");
    const name = `e2e-90d-${Date.now()}`;
    await page.getByLabel("Name").fill(name);
    await page.getByRole("button", { name: "Create token" }).click();
    const row = page.getByTestId("token-row").filter({ hasText: name });
    await expect(row).toHaveAttribute("data-status", "active");
    const expected = new Intl.DateTimeFormat("en-GB", {
      day: "2-digit",
      month: "short",
      year: "numeric",
      timeZone: "UTC",
    }).format(new Date(Date.now() + 90 * 86_400_000));
    await expect(row).toContainText(expected);
  });

  test("revoking the token just created hides its value", async ({ page }) => {
    await signIn(page, "data_analyst");
    await page.goto("/account/tokens");
    const name = `e2e-revoke-${Date.now()}`;
    await page.getByLabel("Name").fill(name);
    await page.getByRole("button", { name: "Create token" }).click();
    await expect(page.getByTestId("new-token")).toBeVisible();
    const row = page.getByTestId("token-row").filter({ hasText: name });
    await row.getByRole("button", { name: `Revoke ${name}` }).click();
    await expect(row.getByRole("button", { name: `Confirm revoke ${name}` })).toHaveText("Revoke");
    await row.getByRole("button", { name: `Confirm revoke ${name}` }).click();
    await expect(row).toHaveAttribute("data-status", "revoked");
    await expect(page.getByTestId("new-token")).toHaveCount(0);
  });

  test("Account settings closes the menu; with no display name the email shows once", async ({ page }) => {
    await signIn(page, "super_admin");
    await page.getByTestId("user-menu").click();
    const menu = page.getByRole("menu");
    await expect(menu).toBeVisible();
    const { email } = account("super_admin");
    await expect(menu.getByText(email, { exact: true })).toHaveCount(1);
    await menu.getByRole("menuitem", { name: "Account settings" }).click();
    await expect(page).toHaveURL(/\/account$/);
    await expect(page.getByRole("menu")).toHaveCount(0);
  });

  test("an unexpected backend error shows its correlation ID", async ({ page }) => {
    await signIn(page, "data_analyst");
    await page.route("**/api/v1/auth/tokens", (route) =>
      route.fulfill({
        status: 500,
        contentType: "application/json",
        headers: { "x-request-id": "e2e0000correlation" },
        body: JSON.stringify({ detail: "internal error", correlation_id: "e2e0000correlation" }),
      }),
    );
    await page.goto("/account/tokens");
    await expect(page.getByText("Tokens could not be loaded.")).toBeVisible({ timeout: 15_000 });
    await expect(page.getByTestId("error-reference")).toContainText("e2e0000correlation");
  });
});
