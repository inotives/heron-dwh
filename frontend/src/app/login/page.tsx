import { CircleAlert } from "lucide-react";
import { Suspense } from "react";

import { HeronMark } from "@/shared/components/shell/heron-mark";
import { getBackendStatus } from "@/shared/lib/backend-health";

import { HeronArt } from "./heron-art";
import "./login.css";
import { PasswordField } from "./password-field";

// Fixed messages only: the page never echoes request data or backend errors.
// "invalid" never says whether the email exists.
const errorMessages: Record<string, string> = {
  invalid: "Email or password is incorrect.",
  locked: "Too many failed attempts. Try again later.",
  unavailable: "Sign-in is unavailable. Try again later.",
};

const statusTone = {
  ok: "bg-signal",
  degraded: "bg-warning",
  unreachable: "bg-destructive",
} as const;

async function BackendStatus() {
  const status = await getBackendStatus();
  return (
    <span data-testid="backend-status" className="inline-flex items-center gap-2">
      <span aria-hidden="true" className={`size-2 rounded-full ${statusTone[status]}`} />
      {`backend: ${status}`}
    </span>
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
    <div
      role="alert"
      data-testid="login-error"
      className="flex gap-2.5 rounded-lg border border-[#5a2a35] bg-[#241a1f] px-3 py-2.5 text-sm leading-snug text-[#f3b6be]"
    >
      <CircleAlert size={18} aria-hidden="true" className="mt-px flex-none text-[#f07a86]" />
      {message}
    </div>
  );
}

const inputClass =
  "h-11 w-full rounded-lg border border-input bg-sidebar px-3 text-[15px] text-foreground placeholder:text-muted-foreground/70";

export default function LoginPage({ searchParams }: { searchParams: SearchParams }) {
  return (
    <div className="grid min-h-screen flex-1 grid-cols-1 md:grid-cols-[minmax(0,7fr)_minmax(360px,5fr)]">
      <div className="hidden items-center justify-center border-r border-[#1f232a] p-12 md:flex">
        <div className="flex flex-col items-center gap-1 text-center">
          <HeronArt />
          <span className="mt-1 text-[56px] leading-none font-bold tracking-[-1px]">heron</span>
          <p className="mt-3.5 max-w-[30ch] text-[19px] leading-[1.45] font-light text-[#b7bec8]">
            Wades through noisy ticks.
            <br />
            Serves clean rows to agents.
          </p>
        </div>
      </div>
      <main className="flex flex-col justify-center px-[clamp(28px,6vw,88px)] py-14">
        <div className="flex w-full max-w-[360px] flex-col gap-7">
          <div className="flex items-center gap-2.5">
            <HeronMark size={28} />
            <span className="text-[17px] font-bold">heron</span>
          </div>
          <div className="flex flex-col gap-2">
            <h1 className="text-[40px] leading-[1.1] font-light tracking-[-0.5px]">Sign in</h1>
            <p className="text-[15px] leading-normal text-muted-foreground">
              Use the email and password your super admin gave you.
            </p>
          </div>
          <form method="post" action="/api/session/login" className="flex flex-col gap-4">
            <Suspense fallback={null}>
              <LoginError searchParams={searchParams} />
            </Suspense>
            <label className="flex flex-col gap-1.5 text-[13px] text-[#c9ced6]">
              Email
              <input
                name="email"
                type="email"
                autoComplete="username"
                placeholder="you@example.com"
                required
                className={inputClass}
              />
            </label>
            <div className="flex flex-col gap-1.5 text-[13px] text-[#c9ced6]">
              <label htmlFor="password">Password</label>
              <PasswordField inputClass={inputClass} />
            </div>
            <button
              type="submit"
              className="mt-1 h-11 rounded-lg bg-primary text-[15px] font-semibold text-primary-foreground hover:bg-primary/85"
            >
              Sign in
            </button>
          </form>
          <div className="flex flex-col gap-2.5 border-t border-sidebar-border pt-5 text-[13px] leading-normal text-muted-foreground">
            <p>Forgot your password? A super admin can reset it for you.</p>
            <p>Connecting a script or an AI agent? Sign in, then create an access token in Account settings.</p>
            <Suspense fallback={<span data-testid="backend-status">backend: checking</span>}>
              <BackendStatus />
            </Suspense>
          </div>
        </div>
      </main>
    </div>
  );
}
