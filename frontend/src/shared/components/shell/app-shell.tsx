import Link from "next/link";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";

import { getCurrentUser } from "@/shared/lib/current-user";
import { navFor } from "@/shared/lib/navigation";

import { HeronMark } from "./heron-mark";
import { SidebarNav } from "./sidebar-nav";
import { UserMenu } from "./user-menu";

/**
 * The workbench frame: header with the heron mark and the account menu, the
 * role-filtered icon rail, and the page. The user and role come from
 * `GET /api/v1/auth/me` on the server; the session token never reaches the
 * browser (D20).
 */
export async function AppShell({ children }: Readonly<{ children: ReactNode }>) {
  const user = await getCurrentUser();
  if (!user) {
    redirect("/login");
  }
  return (
    <div className="flex min-h-screen flex-1 flex-col">
      <header className="flex h-14 flex-none items-center gap-4 border-b border-sidebar-border bg-sidebar px-5">
        <Link href="/" className="flex items-center gap-2.5 rounded-md text-foreground">
          <HeronMark />
          <span className="text-[17px] font-bold tracking-[0.2px]">heron</span>
        </Link>
        <div className="ml-auto flex items-center gap-3.5">
          <span className="sr-only" data-testid="current-user">
            {user.email}
          </span>
          <UserMenu email={user.email} displayName={user.displayName} role={user.role} />
          <form id="sign-out-form" method="post" action="/api/session/logout" hidden />
        </div>
      </header>
      <div className="flex flex-1">
        <SidebarNav items={navFor(user.role)} />
        <main className="min-w-0 flex-1 px-8 py-7">{children}</main>
      </div>
    </div>
  );
}

/** Shown while the user loads: the frame without content, so the page does not jump. */
export function AppShellFallback() {
  return (
    <div className="flex min-h-screen flex-1 flex-col" aria-busy="true">
      <header className="flex h-14 flex-none items-center gap-2.5 border-b border-sidebar-border bg-sidebar px-5">
        <HeronMark />
        <span className="text-[17px] font-bold tracking-[0.2px]">heron</span>
      </header>
      <div className="flex flex-1">
        <div className="w-16 flex-none border-r border-sidebar-border bg-sidebar" />
      </div>
    </div>
  );
}
