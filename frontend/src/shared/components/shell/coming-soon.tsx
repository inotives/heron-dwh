import { Suspense } from "react";

import { requirePage } from "@/shared/lib/current-user";

type ComingSoonProps = {
  href: string;
  title: string;
  summary: string;
  phase: string;
  testId: string;
};

async function Gated({ href, title, summary, phase, testId }: ComingSoonProps) {
  // Defense in depth: proxy.ts already redirected lower roles.
  await requirePage(href);
  return (
    <section data-testid={testId} className="max-w-xl">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-2 text-muted-foreground">{summary}</p>
      <p className="mt-6 inline-flex items-center gap-2 rounded-md border border-dashed border-primary px-3 py-1.5 text-sm text-accent-foreground">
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
