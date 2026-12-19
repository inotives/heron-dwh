import { Suspense, type ReactNode } from "react";

import { QueryProvider } from "@/shared/api/query-provider";
import { AppNav } from "@/shared/components/auth/app-nav";

export default function AppLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <div className="flex flex-1 flex-col">
      <header className="flex items-center gap-6 border-b px-6 py-3">
        <span className="font-heading font-medium">heron-dwh</span>
        <div className="flex-1">
          <Suspense fallback={null}>
            <AppNav />
          </Suspense>
        </div>
      </header>
      <main className="flex-1 p-6">
        <QueryProvider>{children}</QueryProvider>
      </main>
    </div>
  );
}
