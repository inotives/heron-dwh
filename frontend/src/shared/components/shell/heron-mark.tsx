import { useId } from "react";

/** The heron-dwh logo (assets/logo-dark.svg): heron wing and beak over rising candlesticks. */
export function HeronMark({ size = 30, title }: { size?: number; title?: string }) {
  // Decorative unless titled: next to the "heron" wordmark it would repeat the name.
  const label = title ? { role: "img", "aria-label": title } : { "aria-hidden": true };
  // The gradient id must be unique when the mark appears more than once on a page.
  const wing = `heron-wing-${useId()}`;
  return (
    <svg width={size} height={size} viewBox="0 0 240 240" {...label} className="flex-none">
      <defs>
        <linearGradient id={wing} x1="56" y1="115" x2="188" y2="56" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#2DD4BF" />
          <stop offset="100%" stopColor="#F8FAFC" />
        </linearGradient>
      </defs>
      <rect x="2" y="2" width="236" height="236" rx="46" fill="#090D16" stroke="#1E293B" strokeWidth="2" />
      <circle cx="120" cy="120" r="88" fill="none" stroke="#1E293B" strokeWidth="3" />
      <path d="M56 118 L112 88 L82 62 L126 70 L188 62 L134 90 L114 112 Z" fill={`url(#${wing})`} />
      <path d="M98 76 L112 52 L132 68 Z" fill="#F59E0B" />
      <g strokeLinecap="round">
        <line x1="78" y1="128" x2="78" y2="180" stroke="#2DD4BF" strokeWidth="4" />
        <rect x="69" y="140" width="18" height="28" rx="4" fill="#2DD4BF" />
        <line x1="116" y1="114" x2="116" y2="180" stroke="#F59E0B" strokeWidth="4" />
        <rect x="107" y="126" width="18" height="40" rx="4" fill="#F59E0B" />
        <line x1="154" y1="98" x2="154" y2="180" stroke="#34D399" strokeWidth="4" />
        <rect x="145" y="110" width="18" height="54" rx="4" fill="#34D399" />
      </g>
    </svg>
  );
}
