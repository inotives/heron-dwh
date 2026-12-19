import type { Metadata } from "next";
import { Figtree } from "next/font/google";
import type { ReactNode } from "react";

import "./globals.css";

const figtree = Figtree({ subsets: ["latin"], variable: "--font-figtree", display: "swap" });

export const metadata: Metadata = {
  title: "heron",
  description: "Financial data warehouse and analytics",
};

export default function RootLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en" className={`dark h-full antialiased ${figtree.variable}`}>
      <body className="flex min-h-full flex-col">{children}</body>
    </html>
  );
}
