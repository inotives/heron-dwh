# Frontend image: Next.js standalone server (decision 6, D10, D20).
# Build from the repository root:
#   docker build -f docker/frontend.Dockerfile -t heron-frontend:latest .
# The build context is filtered by docker/frontend.Dockerfile.dockerignore.
# No secret or backend URL is baked into this image. INTERNAL_API_URL is read
# at request time on the server only; there is no NEXT_PUBLIC_* variable.

FROM node:24-alpine AS base
ENV NEXT_TELEMETRY_DISABLED=1 \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /app

FROM base AS deps
# pnpm version comes from package.json "packageManager".
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN corepack enable \
    && corepack install \
    && pnpm install --frozen-lockfile

FROM deps AS builder
COPY frontend/ ./
RUN pnpm build \
    && mkdir -p public

FROM node:24-alpine AS runner
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0
WORKDIR /app

RUN addgroup -S -g 10001 heron \
    && adduser -S -D -H -u 10001 -G heron heron

# App files stay root-owned and read-only for the runtime user.
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
COPY --from=builder /app/public ./public

# Only the Next.js runtime cache is writable by the runtime user.
RUN mkdir -p .next/cache \
    && chown 10001:10001 .next/cache

USER 10001:10001

EXPOSE 3000

CMD ["node", "server.js"]
