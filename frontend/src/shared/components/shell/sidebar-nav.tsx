"use client";

import {
  ChartLine,
  CircleUser,
  Database,
  FileText,
  LayoutGrid,
  SlidersHorizontal,
  SquareTerminal,
  Users,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Fragment } from "react";

import type { NavItem } from "@/shared/lib/navigation";

const ICONS: Record<string, LucideIcon> = {
  "/overview": LayoutGrid,
  "/lineage": Workflow,
  "/markets": ChartLine,
  "/jobs": SquareTerminal,
  "/custom-sources": Database,
  "/parameters": SlidersHorizontal,
  "/users": Users,
  "/audit": FileText,
  "/account": CircleUser,
};

function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

/**
 * The icon rail. Items arrive already filtered by role on the server. A rule
 * separates the data pages from the operations pages; Account settings sits
 * at the foot of the rail.
 */
export function SidebarNav({ items }: Readonly<{ items: NavItem[] }>) {
  const pathname = usePathname();
  return (
    <nav
      aria-label="Main"
      data-testid="app-nav"
      className="flex w-16 flex-none flex-col items-center gap-1.5 border-r border-sidebar-border bg-sidebar py-3.5"
    >
      {items.map((item, index) => {
        const Icon = ICONS[item.href];
        const active = isActive(pathname, item.href);
        const previous = items[index - 1];
        const newGroup = previous && previous.group === "data" && item.group === "operations";
        return (
          <Fragment key={item.href}>
            {newGroup ? <span aria-hidden="true" className="my-1.5 h-px w-7 bg-border" /> : null}
            <Link
              href={item.href}
              aria-label={item.label}
              title={item.label}
              aria-current={active ? "page" : undefined}
              className={[
                "flex size-11 items-center justify-center rounded-[10px] transition-colors",
                item.group === "account" ? "mt-auto" : "",
                active
                  ? "bg-sidebar-accent text-sidebar-accent-foreground"
                  : "text-sidebar-foreground hover:bg-secondary hover:text-foreground",
              ].join(" ")}
            >
              {Icon ? <Icon size={20} strokeWidth={1.8} aria-hidden="true" /> : null}
            </Link>
          </Fragment>
        );
      })}
    </nav>
  );
}
