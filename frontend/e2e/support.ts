import { type Page, expect } from "@playwright/test";

export type Role = "data_analyst" | "data_engineer" | "super_admin";
export const ROLES: readonly Role[] = ["data_analyst", "data_engineer", "super_admin"];

const ENV_PREFIX: Record<Role, string> = {
  data_analyst: "E2E_ANALYST",
  data_engineer: "E2E_ENGINEER",
  super_admin: "E2E_ADMIN",
};

/** A per-run test account from the harness (fake values, never logged). */
export function account(role: Role): { email: string; password: string } {
  const email = process.env[`${ENV_PREFIX[role]}_EMAIL`];
  const password = process.env[`${ENV_PREFIX[role]}_PASSWORD`];
  if (!email || !password) {
    throw new Error(`missing E2E account for ${role}`);
  }
  return { email, password };
}

export const LANDING: Record<Role, string> = {
  data_analyst: "/markets",
  data_engineer: "/overview",
  super_admin: "/overview",
};

const ENGINEER_PAGES = ["/overview", "/lineage", "/markets", "/jobs", "/custom-sources", "/parameters"];
export const NAV: Record<Role, string[]> = {
  data_analyst: ["/markets", "/account"],
  data_engineer: [...ENGINEER_PAGES, "/account"],
  super_admin: [...ENGINEER_PAGES, "/users", "/audit", "/account"],
};

export async function signIn(page: Page, role: Role): Promise<void> {
  const { email, password } = account(role);
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(new RegExp(`${LANDING[role]}$`));
  // The shell streams in after the user loads; wait for it and for hydration.
  await expect(page.getByTestId("user-menu")).toBeVisible();
  await page.waitForLoadState("networkidle");
}

/** Fails the test on any browser console error or uncaught page error. */
export function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") {
      problems.push(message.text());
    }
  });
  page.on("pageerror", (error) => problems.push(error.message));
  return problems;
}
