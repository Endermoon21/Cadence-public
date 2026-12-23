# The docs site as a small web server, for any Docker host. Build from the repository root (site/compose.yaml does).
# The build stage runs the same site/build.sh as everywhere else; the full Node image already has git and python3.
FROM node:24-bookworm AS build
WORKDIR /src
COPY . .
RUN bash site/build.sh

FROM nginxinc/nginx-unprivileged:1-alpine
COPY site/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/site/public /usr/share/nginx/html
