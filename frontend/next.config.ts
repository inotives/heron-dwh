import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server bundle for the Docker image (decision 6).
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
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
