FROM python:3.13-alpine
RUN apk add --no-cache bash coreutils findutils grep sed gawk diffutils git python3 ripgrep jq curl ca-certificates \
        tmux patch procps tar gzip xz unzip file
ENV LANG=C.UTF-8
WORKDIR /app
RUN adduser -D -s /bin/bash agent && chown agent:agent /app
