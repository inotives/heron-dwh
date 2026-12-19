/**
 * The sign-in artwork from the wireframes: the heron standing on a waterline,
 * its reflection drawn as a row of tick bars. Two red ticks are the noise it
 * wades through. Decorative only; the bars rise once on load and stay still
 * when the user prefers reduced motion (see `.heron-tick` in login.css).
 */

type Tick = [x: number, height: number, tone: "signal" | "alert" | "primary"];

const TICKS: readonly Tick[] = [
  [4.20, 2.07, "signal"],
  [5.02, 1.87, "signal"],
  [5.84, 3.22, "signal"],
  [6.66, 1.97, "signal"],
  [7.48, 3.38, "signal"],
  [8.30, 3.1, "signal"],
  [9.12, 2.33, "signal"],
  [9.94, 3.94, "signal"],
  [10.76, 2.53, "signal"],
  [11.58, 4.1, "signal"],
  [12.40, 2.91, "signal"],
  [13.22, 3.13, "alert"],
  [14.04, 4.66, "signal"],
  [14.86, 6.6, "signal"],
  [15.68, 3.7, "signal"],
  [16.50, 4.15, "signal"],
  [17.32, 5.74, "signal"],
  [18.14, 6.83, "signal"],
  [18.96, 5.07, "signal"],
  [19.78, 4.16, "signal"],
  [20.60, 6.06, "signal"],
  [21.42, 2.56, "signal"],
  [22.24, 5.09, "signal"],
  [23.06, 3.05, "alert"],
  [23.88, 2.45, "signal"],
  [24.70, 2.23, "signal"],
  [25.52, 2.58, "signal"],
  [26.34, 3.61, "signal"],
  [27.16, 1.94, "signal"],
  [27.98, 2.6, "primary"],
];

const FILL = { signal: "var(--signal)", alert: "#f07a86", primary: "var(--primary)" } as const;
const OPACITY = { signal: 0.55, alert: 0.85, primary: 0.85 } as const;

export function HeronArt() {
  return (
    <svg viewBox="2 2 28 38" width="220" className="block max-w-full" aria-hidden="true">
      <defs>
        <linearGradient id="heron-fade" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="var(--background)" stopOpacity="0" />
          <stop offset="1" stopColor="var(--background)" stopOpacity="1" />
        </linearGradient>
      </defs>
      <path
        d="M9 27 L14 16 C10 13 11 6 17 5 C20 4.6 22 6 23 8 L28 9 L23 10.5 C22 14 18 15.5 16 16.5 L12 27"
        fill="none"
        stroke="var(--primary)"
        strokeWidth="2.2"
        vectorEffect="non-scaling-stroke"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="19.5" cy="7.5" r="0.55" fill="var(--signal)" />
      <line x1="2" y1="27.3" x2="30" y2="27.3" stroke="var(--input)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
      {TICKS.map(([x, height, tone], index) => (
        <rect
          key={x}
          className="heron-tick"
          x={x}
          y="27.6"
          width="0.42"
          height={height}
          rx="0.21"
          fill={FILL[tone]}
          opacity={OPACITY[tone]}
          style={{ animationDelay: `${index * 28}ms` }}
        />
      ))}
      <rect x="2" y="27.5" width="28" height="12.5" fill="url(#heron-fade)" />
    </svg>
  );
}
