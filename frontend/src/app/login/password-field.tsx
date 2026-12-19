"use client";

import { useState } from "react";

/** Password input with a Show/Hide toggle. Works as a plain field without JavaScript. */
export function PasswordField({ inputClass }: Readonly<{ inputClass: string }>) {
  const [visible, setVisible] = useState(false);
  return (
    <span className="relative flex">
      <input
        id="password"
        name="password"
        type={visible ? "text" : "password"}
        autoComplete="current-password"
        required
        className={`${inputClass} flex-1 pr-16`}
      />
      <button
        type="button"
        aria-pressed={visible}
        aria-controls="password"
        onClick={() => setVisible((shown) => !shown)}
        className="absolute top-1 right-1 h-9 rounded-md px-2.5 text-[13px] text-link hover:text-link-hover"
      >
        {visible ? "Hide" : "Show"}
        <span className="sr-only"> password</span>
      </button>
    </span>
  );
}
