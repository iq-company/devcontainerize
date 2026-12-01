# Reverse proxy image (frontend service in ops/compose/compose.stack.yml).
#
# Built by Docker Compose, not by baker: locally `up` builds it when the image
# is missing. Stages using a registry image pull it first, so no build runs.

ARG CADDY_VERSION=2

# cache-handler (Souin) caches /assets responses. Since cache-handler v1.7 the
# storage is a separate module; otter keeps the cache in memory, so recreating
# the container (ops stage run --update does) starts with an empty cache.
FROM caddy:${CADDY_VERSION}-builder AS builder
RUN xcaddy build \
    --with github.com/caddyserver/cache-handler \
    --with github.com/darkweak/storages/otter/caddy

FROM caddy:${CADDY_VERSION}-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
COPY Caddyfile /etc/caddy/Caddyfile
COPY --chmod=0755 caddy-entrypoint.sh /etc/caddy/entrypoint.sh

CMD ["/bin/sh", "/etc/caddy/entrypoint.sh"]
