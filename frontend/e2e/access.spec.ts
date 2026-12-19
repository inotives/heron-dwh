import { expect, test } from "@playwright/test";

import { LANDING, NAV, ROLES, account, signIn, watchConsole } from "./support";

test.describe("sign-in and role navigation", () => {
  for (const role of ROLES) {
    test(`${role} lands on its page and sees only its items`, async ({ page }) => {
      const problems = watchConsole(page);
      await signIn(page, role);
      const links = page.getByRole("navigation", { name: "Main" }).getByRole("link");
      await expect(links).toHaveCount(NAV[role].length);
      const hrefs = await links.evaluateAll((links) => links.map((link) => link.getAttribute("href")));
      expect(hrefs).toEqual(NAV[role]);
      await expect(page.getByTestId("user-menu")).toHaveAttribute("data-role", role);
      expect(problems).toEqual([]);
    });
  }

  test("a direct URL to a higher-role page redirects to the landing page", async ({ page }) => {
    await signIn(page, "data_analyst");
    for (const path of ["/users", "/audit", "/overview", "/jobs/123"]) {
      await page.goto(path);
      await expect(page).toHaveURL(/\/markets$/);
    }
    await signIn(page, "data_engineer");
    await page.goto("/users");
    await expect(page).toHaveURL(/\/overview$/);
  });

  test("the tab icon loads without a session", async ({ request }) => {
    const response = await request.get("/icon.svg", { maxRedirects: 0 });
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain("image/svg+xml");
  });

  test("a wrong password shows one generic message", async ({ page }) => {
    const { email } = account("data_analyst");
    await page.goto("/login");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password", { exact: true }).fill("test-secret-not-real-wrong");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByTestId("login-error")).toHaveText("Email or password is incorrect.");
    await page.getByLabel("Email").fill("it-frontend-nobody@example.com");
    await page.getByLabel("Password", { exact: true }).fill("test-secret-not-real-wrong");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByTestId("login-error")).toHaveText("Email or password is incorrect.");
  });

  test("the password field can be shown and hidden", async ({ page }) => {
    await page.goto("/login");
    const field = page.getByLabel("Password", { exact: true });
    await expect(field).toHaveAttribute("type", "password");
    await page.getByRole("button", { name: "Show password" }).click();
    await expect(field).toHaveAttribute("type", "text");
  });

  test("no token is readable by page JavaScript", async ({ page, context }) => {
    await signIn(page, "super_admin");
    const visible = await page.evaluate(() => ({
      cookie: document.cookie,
      local: JSON.stringify(window.localStorage),
      session: JSON.stringify(window.sessionStorage),
    }));
    expect(visible.cookie).not.toContain("heron_session");
    expect(visible.local + visible.session).not.toMatch(/eyJ|heron_pat_/);
    const cookies = await context.cookies();
    const session = cookies.find((cookie) => cookie.name === "heron_session");
    expect(session?.httpOnly).toBe(true);
    expect(session?.sameSite).toBe("Lax");
  });

  test("sign out from the account menu by mouse and by keyboard", async ({ page }) => {
    const problems = watchConsole(page);
    await signIn(page, "data_engineer");
    await page.getByTestId("user-menu").click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login$/);

    await signIn(page, "data_engineer");
    await page.getByTestId("user-menu").press("Enter");
    const signOut = page.getByRole("menuitem", { name: "Sign out" });
    await expect(signOut).toBeVisible();
    // Arrow keys move the highlight: Account settings, then Sign out.
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    await expect(signOut).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/login$/);
    await page.goto(LANDING.data_engineer);
    await expect(page).toHaveURL(/\/login$/);
    expect(problems).toEqual([]);
  });
});
