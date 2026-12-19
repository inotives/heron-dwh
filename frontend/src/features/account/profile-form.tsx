"use client";

import { useMutation } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { api, unwrap } from "@/shared/api/client";
import { ErrorReference } from "@/shared/components/error-reference";

import { fieldClass, hintClass, inputClass, panelClass, primaryButtonClass } from "./ui";

const ROLE_NAMES = {
  data_analyst: "Data analyst",
  data_engineer: "Data engineer",
  super_admin: "Super admin",
} as const;

type ProfileFormProps = {
  email: string;
  displayName: string | null;
  role: keyof typeof ROLE_NAMES;
};

/** Display name (editable), email and role (read-only). */
export function ProfileForm({ email, displayName, role }: Readonly<ProfileFormProps>) {
  const router = useRouter();
  const [name, setName] = useState(displayName || "");
  const save = useMutation({
    mutationFn: async (value: string) =>
      unwrap(await api.PATCH("/api/v1/auth/me", { body: { display_name: value.trim() || null } })),
    // The header reads the name on the server; refresh it.
    onSuccess: () => router.refresh(),
  });
  const changed = name.trim() !== (displayName || "");

  return (
    <section aria-label="Profile" className={`${panelClass} flex flex-col gap-4 p-5`}>
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate(name);
        }}
      >
        <label className={fieldClass}>
          Display name
          <input
            name="display_name"
            value={name}
            maxLength={200}
            onChange={(event) => {
              setName(event.target.value);
              save.reset();
            }}
            className={inputClass}
          />
          <span className={hintClass}>Shown in the header. Leave empty to show your email.</span>
        </label>
        <label className={fieldClass}>
          Email
          <input value={email} readOnly className={inputClass} />
          <span className={hintClass}>Your sign-in. It can&apos;t be changed.</span>
        </label>
        <div className={fieldClass}>
          <span>Role</span>
          <span className="text-sm text-foreground" data-testid="profile-role">
            {ROLE_NAMES[role]}
          </span>
          <span className={hintClass}>Set by a super admin on the Users page.</span>
        </div>
        <div className="flex items-center gap-3">
          <button type="submit" disabled={!changed || save.isPending} className={primaryButtonClass}>
            {save.isPending ? "Saving…" : "Save profile"}
          </button>
          <span role="status" className="text-[13px]">
            {save.isSuccess ? <span className="text-signal">Profile saved.</span> : null}
            {save.isError ? (
              <span className="text-destructive">
                The profile was not saved. Try again.
                <ErrorReference error={save.error} />
              </span>
            ) : null}
          </span>
        </div>
      </form>
    </section>
  );
}
