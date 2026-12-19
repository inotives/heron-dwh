import { Suspense } from "react";

import {
  fieldClass,
  hintClass,
  inputClass,
  panelClass,
  placeholderBadgeClass,
} from "@/features/account/ui";
import { requirePage } from "@/shared/lib/current-user";

async function Preferences() {
  await requirePage("/account/preferences");
  return (
    <section
      aria-label="Preferences"
      data-testid="page-account-preferences"
      className={`${panelClass} flex max-w-xl flex-col gap-4 p-5`}
    >
      <span className={placeholderBadgeClass} title="Built later; tracked in BL-0026">
        Placeholder · BL-0026
      </span>
      <label className={fieldClass}>
        Color scheme
        <select disabled className={inputClass} defaultValue="dark">
          <option value="dark">Dark</option>
        </select>
      </label>
      <label className={fieldClass}>
        Language
        <select disabled className={inputClass} defaultValue="en">
          <option value="en">English</option>
        </select>
      </label>
      <p className={hintClass}>Light mode and more languages come in a later release.</p>
    </section>
  );
}

export default function AccountPreferencesPage() {
  return (
    <Suspense fallback={null}>
      <Preferences />
    </Suspense>
  );
}
