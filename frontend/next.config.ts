import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server bundle for the Docker image (decision 6).
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  // The home page is the analytics page; proxy.ts then checks the session.
  async redirects() {
    return [{ source: "/", destination: "/analytics", permanent: false }];
  },
  experimental: {
    // No upgrade reminders in dev, build, CI or Docker; upgrades follow the repository workflow.
    agentUpgrade: false,
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
