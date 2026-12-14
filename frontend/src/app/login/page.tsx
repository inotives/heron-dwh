import { Suspense } from "react";

import { Badge } from "@/shared/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/shared/components/ui/card";
import { getBackendStatus, type BackendStatus } from "@/shared/lib/backend-health";

const statusVariant = {
  ok: "default",
  degraded: "secondary",
  unreachable: "destructive",
} as const satisfies Record<BackendStatus, "default" | "secondary" | "destructive">;

// Fixed messages only: the page never echoes request data or backend errors.
const errorMessages: Record<string, string> = {
  invalid: "Invalid credentials.",
  locked: "Too many failed attempts. Try again later.",
  unavailable: "Sign-in is unavailable. Try again later.",
};

async function BackendStatusBadge() {
  const status = await getBackendStatus();
  return (
    <Badge variant={statusVariant[status]} data-testid="backend-status">
      {`backend: ${status}`}
    </Badge>
  );
}

type SearchParams = Promise<Record<string, string | string[] | undefined>>;

async function LoginError({ searchParams }: { searchParams: SearchParams }) {
  const { error } = await searchParams;
  const message = typeof error === "string" ? errorMessages[error] : undefined;
  if (!message) {
    return null;
  }
  return (
    <p role="alert" className="text-sm text-destructive" data-testid="login-error">
      {message}
    </p>
  );
}

const inputClass =
  "h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50";

export default function LoginPage({ searchParams }: { searchParams: SearchParams }) {
  return (
    <main className="flex flex-1 items-center justify-center p-8">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>heron-dwh</CardTitle>
          <CardDescription>Financial data warehouse and analytics</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <form method="post" action="/api/session/login" className="flex flex-col gap-3">
            <label className="flex flex-col gap-1 text-sm">
              Email
              <input name="email" type="email" autoComplete="username" required className={inputClass} />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              Password
              <input
                name="password"
                type="password"
                autoComplete="current-password"
                required
                className={inputClass}
              />
            </label>
            <Suspense fallback={null}>
              <LoginError searchParams={searchParams} />
            </Suspense>
            <button
              type="submit"
              className="h-9 rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/80"
            >
              Sign in
            </button>
          </form>
          <Suspense fallback={<Badge variant="outline">backend: checking</Badge>}>
            <BackendStatusBadge />
          </Suspense>
        </CardContent>
      </Card>
    </main>
  );
}
