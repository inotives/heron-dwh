"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, apiError } from "@/shared/api/client";
import { ErrorReference } from "@/shared/components/error-reference";

import { fieldClass, hintClass, inputClass, panelClass, primaryButtonClass } from "./ui";

const MIN_LENGTH = 12;
const MAX_LENGTH = 128; // the backend input bound

function messageFor(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 400) {
      return "Current password is incorrect.";
    }
    if (error.status === 422) {
      // The policy check returns one fixed string; a validation error returns a list,
      // which apiError turns into a generic text. Show only the fixed string.
      return error.message.startsWith("request failed")
        ? "The new password does not meet the password rules."
        : error.message;
    }
    if (error.status === 429) {
      return "Too many failed attempts. Try again later.";
    }
  }
  return "The password was not changed. Try again.";
}

/**
 * Change password. The Next.js proxy stores the fresh session JWT in the
 * httpOnly cookie, so this browser stays signed in and the body never holds
 * a token (D20, D21).
 */
export function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);

  const change = useMutation({
    mutationFn: async () => {
      const response = await fetch("/api/v1/auth/password", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ current_password: current, new_password: next }),
      });
      if (!response.ok) {
        throw apiError(response, await response.json().catch(() => null));
      }
    },
    onSuccess: () => {
      setCurrent("");
      setNext("");
      setConfirm("");
    },
  });

  return (
    <section aria-label="Password" className={`${panelClass} flex flex-col gap-4 p-5`}>
      <h2 className="text-[15px] font-semibold">Change password</h2>
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          change.reset();
          if (next.length < MIN_LENGTH) {
            setLocalError(`Use at least ${MIN_LENGTH} characters.`);
          } else if (next.length > MAX_LENGTH) {
            setLocalError(`Use at most ${MAX_LENGTH} characters.`);
          } else if (next !== confirm) {
            setLocalError("The new passwords do not match.");
          } else {
            setLocalError(null);
            change.mutate();
          }
        }}
      >
        <label className={fieldClass}>
          Current password
          <input
            type="password"
            autoComplete="current-password"
            required
            value={current}
            onChange={(event) => setCurrent(event.target.value)}
            className={inputClass}
          />
        </label>
        <label className={fieldClass}>
          New password
          <input
            type="password"
            autoComplete="new-password"
            required
            value={next}
            onChange={(event) => setNext(event.target.value)}
            className={inputClass}
          />
          <span className={hintClass}>
            {MIN_LENGTH} to {MAX_LENGTH} characters.
          </span>
        </label>
        <label className={fieldClass}>
          Confirm new password
          <input
            type="password"
            autoComplete="new-password"
            required
            value={confirm}
            onChange={(event) => setConfirm(event.target.value)}
            className={inputClass}
          />
        </label>
        <div className="flex items-center gap-3">
          <button type="submit" disabled={change.isPending} className={primaryButtonClass}>
            {change.isPending ? "Changing…" : "Change password"}
          </button>
          <span role="status" className="text-[13px]">
            {change.isSuccess ? <span className="text-signal">Password changed.</span> : null}
            {localError ? <span className="text-destructive">{localError}</span> : null}
            {change.isError ? (
              <span className="text-destructive">
                {messageFor(change.error)}
                {change.error instanceof ApiError && change.error.status >= 500 ? (
                  <ErrorReference error={change.error} />
                ) : null}
              </span>
            ) : null}
          </span>
        </div>
      </form>
      <p className={hintClass}>
        You stay signed in here. Every other browser session is signed out. Access tokens keep
        working; revoke them on the Access tokens tab.
      </p>
    </section>
  );
}
