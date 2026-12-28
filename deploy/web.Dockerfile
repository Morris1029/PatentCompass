FROM node:24-bookworm-slim@sha256:c86ecead9e55a5210ac1727de38a4ca840bf03dcaf34dc9749addbf383b1920c AS build
WORKDIR /workspace/web
ENV NEXT_TELEMETRY_DISABLED=1
COPY package.json pnpm-lock.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile
COPY next.config.ts next-env.d.ts tsconfig.json postcss.config.mjs ./
COPY public ./public
COPY src ./src
RUN pnpm build

FROM node:24-bookworm-slim@sha256:c86ecead9e55a5210ac1727de38a4ca840bf03dcaf34dc9749addbf383b1920c
WORKDIR /workspace/web
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
COPY --from=build --chown=node:node /workspace/web/.next/standalone ./
COPY --from=build --chown=node:node /workspace/web/.next/static ./.next/static
COPY --from=build --chown=node:node /workspace/web/public ./public
USER node
EXPOSE 3000
CMD ["node", "server.js"]
