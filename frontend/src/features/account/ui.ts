/** Shared class names for the Account settings forms (wireframe styles). */
export const panelClass = "rounded-xl border border-[#262a33] bg-card";
export const fieldClass = "flex flex-col gap-1.5 text-[13px] text-muted-foreground";
export const inputClass =
  "h-[34px] rounded-lg border border-input bg-background px-2.5 text-sm text-foreground read-only:text-muted-foreground disabled:opacity-60";
export const primaryButtonClass =
  "h-9 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/85 disabled:opacity-60";
export const hintClass = "text-xs leading-normal text-[#8a929e]";
export const placeholderBadgeClass =
  "inline-flex h-[22px] items-center gap-1.5 self-start rounded-full border border-dashed border-[#6b5a96] px-2.5 text-[11px] font-medium whitespace-nowrap text-accent-foreground";

/** "19 Dec 2026" in UTC, the same in every browser. */
export function formatDate(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(value));
}
