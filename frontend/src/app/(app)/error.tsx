"use client";

import { CircleAlert } from "lucide-react";

import { ErrorReference } from "@/shared/components/error-reference";

/** Unexpected errors inside the workbench: the shell stays, the page shows this. */
export default function AppError({ error, retry }: { error: unknown; retry: () => void }) {
  return (
    <section role="alert" data-testid="page-error" className="flex max-w-xl flex-col gap-3">
      <h1 className="flex items-center gap-2 text-2xl font-semibold">
        <CircleAlert size={22} aria-hidden="true" className="text-destructive" />
        This page could not load
      </h1>
      <p className="text-muted-foreground">
        Something went wrong on our side. Try again; if it keeps happening, send the reference
        below to your super admin.
      </p>
      <ErrorReference error={error} />
      <div>
        <button
          type="button"
          onClick={() => retry()}
          className="mt-2 h-9 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/85"
        >
          Try again
        </button>
      </div>
    </section>
  );
}
