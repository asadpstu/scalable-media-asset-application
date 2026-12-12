# syntax=docker/dockerfile:1.7
FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json .npmrc ./
RUN --mount=type=cache,target=/root/.npm npm ci

FROM deps AS build
COPY . .
# type-check, lint and unit tests gate the production bundle
RUN npm run typecheck && npm run lint && npm test && npm run build \
    && find dist -name '*.map' -delete  # source maps stay out of the public image

FROM nginx:1.27-alpine AS runtime
# rendered by the image's envsubst at start-up (only defined variables are replaced)
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY security-headers.inc /etc/nginx/templates/security-headers.inc.template
ENV MEDIA_ORIGINS=http://localhost:9000
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=15s --timeout=3s CMD wget -qO- http://127.0.0.1/healthz || exit 1
