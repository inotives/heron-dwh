import type { ReactNode } from "react";

import { AccountTabs } from "@/features/account/account-tabs";

export default function AccountLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <div className="flex max-w-6xl flex-col gap-5">
      <div>
        <h1 className="text-2xl font-semibold">Account settings</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Your profile, password and the access tokens that let scripts and AI assistants read the
          warehouse as you.
        </p>
      </div>
      <AccountTabs />
      {children}
    </div>
  );
}
