import { Suspense, type ReactNode } from "react";

import { QueryProvider } from "@/shared/api/query-provider";
import { AppShell, AppShellFallback } from "@/shared/components/shell/app-shell";

export default function AppLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <Suspense fallback={<AppShellFallback />}>
      <AppShell>
        <QueryProvider>{children}</QueryProvider>
      </AppShell>
    </Suspense>
  );
}
