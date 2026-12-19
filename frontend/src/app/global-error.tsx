"use client";

import "./globals.css";

import { ErrorReference } from "@/shared/components/error-reference";

/** Last resort when the root layout itself fails: no shell, plain page. */
export default function GlobalError({ error, retry }: { error: unknown; retry: () => void }) {
  return (
    <html lang="en" className="dark h-full">
      <body className="flex min-h-full items-center justify-center p-8">
        <section role="alert" className="flex max-w-md flex-col gap-3">
          <h1 className="text-2xl font-semibold">heron could not load</h1>
          <p className="text-muted-foreground">
            Something went wrong on our side. Try again; if it keeps happening, send the reference
            below to your super admin.
          </p>
          <ErrorReference error={error} />
          <div>
            <button
              type="button"
              onClick={() => retry()}
              className="mt-2 h-9 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground"
            >
              Try again
            </button>
          </div>
        </section>
      </body>
    </html>
  );
}
