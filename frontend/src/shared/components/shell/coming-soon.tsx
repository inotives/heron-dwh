import { Suspense } from "react";

import { requireRole } from "@/shared/lib/current-user";
import type { Role } from "@/shared/lib/session";

type ComingSoonProps = {
  minimum: Role;
  title: string;
  summary: string;
  phase: string;
  testId: string;
};

async function Gated({ minimum, title, summary, phase, testId }: ComingSoonProps) {
  // Defense in depth: proxy.ts already redirected lower roles.
  await requireRole(minimum);
  return (
    <section data-testid={testId} className="max-w-xl">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-2 text-muted-foreground">{summary}</p>
      <p className="mt-6 inline-flex items-center gap-2 rounded-md border border-dashed border-[#6e4bb8] px-3 py-1.5 text-sm text-accent-foreground">
        Arrives in Phase {phase}
      </p>
    </section>
  );
}

/** A page whose content lands in a later sub-phase; still role-gated. */
export function ComingSoon(props: ComingSoonProps) {
  return (
    <Suspense fallback={null}>
      <Gated {...props} />
    </Suspense>
  );
}
