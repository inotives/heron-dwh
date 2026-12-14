import Link from "next/link";
import { redirect } from "next/navigation";

import { Badge } from "@/shared/components/ui/badge";
import { getCurrentUser } from "@/shared/lib/current-user";
import { type Role, hasRole } from "@/shared/lib/session";

const NAV_ITEMS: ReadonlyArray<{ href: string; label: string; minimum: Role }> = [
  { href: "/analytics", label: "Analytics", minimum: "data_analyst" },
  { href: "/engineering", label: "Engineering", minimum: "data_engineer" },
  { href: "/admin", label: "Admin", minimum: "super_admin" },
];

/** Role-aware navigation, decided server-side from `GET /api/v1/auth/me`. */
export async function AppNav() {
  const user = await getCurrentUser();
  if (!user) {
    redirect("/login");
  }
  const items = NAV_ITEMS.filter((item) => hasRole(user.role, item.minimum));
  return (
    <nav className="flex items-center gap-4" data-testid="app-nav">
      {items.map((item) => (
        <Link key={item.href} href={item.href} className="text-sm font-medium hover:underline">
          {item.label}
        </Link>
      ))}
      <span className="ml-auto text-sm text-muted-foreground" data-testid="current-user">
        {user.displayName ?? user.email}
      </span>
      <Badge variant="outline" data-testid="current-role">
        {user.role}
      </Badge>
      <form method="post" action="/api/session/logout">
        <button type="submit" className="text-sm font-medium hover:underline">
          Sign out
        </button>
      </form>
    </nav>
  );
}
