/** The heron mark from the wireframes: a wading heron in one stroke, cyan eye. */
export function HeronMark({ size = 30, title }: { size?: number; title?: string }) {
  // Decorative unless titled: next to the "heron" wordmark it would repeat the name.
  const label = title ? { role: "img", "aria-label": title } : { "aria-hidden": true };
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" {...label} className="flex-none">
      <path
        d="M9 27 L14 16 C10 13 11 6 17 5 C20 4.6 22 6 23 8 L28 9 L23 10.5 C22 14 18 15.5 16 16.5 L12 27"
        fill="none"
        stroke="var(--primary)"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="19.5" cy="7.5" r="1.2" fill="var(--signal)" />
    </svg>
  );
}
