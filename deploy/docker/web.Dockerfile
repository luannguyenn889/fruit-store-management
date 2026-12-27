FROM node:22-alpine AS build
WORKDIR /web
COPY frontend/package*.json ./
# The shared lockfile omits peer dependencies of the optional WASM runtime.
RUN CYPRESS_INSTALL_BINARY=0 npm ci --legacy-peer-deps --no-audit
COPY frontend/ .
ARG GOOGLE_CLIENT_ID
# Override only the production file inside the build stage. Local builds keep their existing ID.
RUN if [ -n "$GOOGLE_CLIENT_ID" ]; then \
    node -e 'const fs=require("node:fs"), path="src/environments/environment.production.ts", id=process.env.GOOGLE_CLIENT_ID; if (!/^[0-9]+-[a-z0-9_-]+\.apps\.googleusercontent\.com$/.test(id)) throw Error("Invalid Google client ID"); const src=fs.readFileSync(path,"utf8").replace(/googleClientId:\s*\x27[^\x27]*\x27/, "googleClientId: "+JSON.stringify(id)); if (!src.includes(id)) throw Error("Missing googleClientId"); fs.writeFileSync(path,src)' ; \
    fi
RUN npm run build -- --configuration production --output-path dist/staging
FROM caddy:2-alpine
COPY --from=build /web/dist/staging/browser /srv
COPY deploy/docker/Caddyfile /etc/caddy/Caddyfile
