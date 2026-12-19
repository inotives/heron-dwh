/**
 * The page map and role map (IP-0006 D-ac, D-ad). One source for the sidebar,
 * the `proxy.ts` gates, and each role's landing page.
 *
 * - data_analyst: Markets and Account settings; lands on /markets.
 * - data_engineer: adds Overview, Data lineage, Jobs, Custom sources and
 *   Parameters; lands on /overview.
 * - super_admin: adds Users and Audit log.
 *
 * Plain data only: `proxy.ts` imports this module.
 *
 * Gating is by prefix and a path under no prefix is open to every signed-in
 * user. Put every new page under the prefix whose role it needs (for example
 * model and source pages under /lineage/...), or add an entry here.
 */
import { type Role, hasRole } from "./session";

export type NavGroup = "data" | "operations" | "account";

export type NavItem = {
  href: string;
  label: string;
  minimum: Role;
  group: NavGroup;
};

export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/overview", label: "Overview", minimum: "data_engineer", group: "data" },
  { href: "/lineage", label: "Data lineage", minimum: "data_engineer", group: "data" },
  { href: "/markets", label: "Markets", minimum: "data_analyst", group: "data" },
  { href: "/jobs", label: "Jobs", minimum: "data_engineer", group: "operations" },
  { href: "/custom-sources", label: "Custom sources", minimum: "data_engineer", group: "operations" },
  { href: "/parameters", label: "Parameters", minimum: "data_engineer", group: "operations" },
  { href: "/users", label: "Users", minimum: "super_admin", group: "operations" },
  { href: "/audit", label: "Audit log", minimum: "super_admin", group: "operations" },
  { href: "/account", label: "Account settings", minimum: "data_analyst", group: "account" },
];

/** The sidebar items a role sees, in order. */
export function navFor(role: Role): NavItem[] {
  return NAV_ITEMS.filter((item) => hasRole(role, item.minimum));
}

/** The lowest role that may open `pathname`, or null for a page open to every signed-in user. */
export function requiredRole(pathname: string): Role | null {
  for (const item of NAV_ITEMS) {
    if (pathname === item.href || pathname.startsWith(`${item.href}/`)) {
      return item.minimum;
    }
  }
  return null;
}

/** Where a role lands after sign-in, and where it goes from a page above its role. */
export function landingFor(role: Role): string {
  return hasRole(role, "data_engineer") ? "/overview" : "/markets";
}
