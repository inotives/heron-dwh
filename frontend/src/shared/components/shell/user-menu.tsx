"use client";

import { Menu } from "@base-ui/react/menu";
import { ChevronDown, CircleUser, LogOut } from "lucide-react";
import Link from "next/link";

import type { Role } from "@/shared/lib/session";

const ROLE_LABELS: Record<Role, string> = {
  data_analyst: "Analyst",
  data_engineer: "Engineer",
  super_admin: "Super admin",
};

function initials(name: string): string {
  const words = name.split(/[\s@._-]+/).filter(Boolean);
  return ((words[0]?.[0] ?? "") + (words[1]?.[0] ?? "")).toUpperCase() || "?";
}

const itemClass =
  "flex w-full cursor-default items-center gap-2 rounded-md px-2.5 py-2 text-sm text-foreground outline-none select-none data-highlighted:bg-secondary";

/** Header account button: initials and role; opens Account settings and Sign out. */
export function UserMenu({
  email,
  displayName,
  role,
}: Readonly<{ email: string; displayName: string | null; role: Role }>) {
  const name = displayName || email; // an admin-set "" shows the email too
  return (
    <Menu.Root>
      <Menu.Trigger
        data-testid="user-menu"
        data-role={role}
        aria-label={`${ROLE_LABELS[role]}: account menu for ${email}`}
        className="flex h-[34px] items-center gap-2 rounded-full border border-input bg-card pr-2.5 pl-1 text-sm text-foreground hover:bg-secondary"
      >
        <span
          aria-hidden="true"
          className="flex size-[26px] items-center justify-center rounded-full bg-accent text-xs font-semibold text-accent-foreground"
        >
          {initials(name)}
        </span>
        <span data-testid="current-role">{ROLE_LABELS[role]}</span>
        <ChevronDown size={14} aria-hidden="true" className="text-muted-foreground" />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner sideOffset={8} align="end" className="outline-none">
          <Menu.Popup className="min-w-56 origin-[var(--transform-origin)] rounded-lg border border-border bg-popover p-1 shadow-lg outline-none transition-[scale,opacity] duration-100 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0 motion-reduce:transition-none">
            <div className="px-2.5 pt-2 pb-2.5">
              <div className="truncate text-sm font-medium">{name}</div>
              {name === email ? null : <div className="truncate text-xs text-muted-foreground">{email}</div>}
            </div>
            <Menu.Separator className="mx-1 my-1 h-px bg-border" />
            {/* Base UI keeps the menu open on a link by default; Link navigates client-side. */}
            <Menu.LinkItem closeOnClick className={itemClass} render={<Link href="/account" />}>
              <CircleUser size={16} aria-hidden="true" />
              Account settings
            </Menu.LinkItem>
            <Menu.Item
              className={itemClass}
              onClick={() => {
                // The form sits outside the menu portal; a same-origin POST (D20).
                const form = document.getElementById("sign-out-form");
                if (form instanceof HTMLFormElement) {
                  form.requestSubmit();
                }
              }}
            >
              <LogOut size={16} aria-hidden="true" />
              Sign out
            </Menu.Item>
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}
