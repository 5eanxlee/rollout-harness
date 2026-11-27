FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        bash coreutils findutils grep sed gawk diffutils git python3 ripgrep jq curl ca-certificates \
        tmux patch procps tar gzip xz-utils unzip file \
 && rm -rf /var/lib/apt/lists/*
ENV LANG=C.UTF-8
WORKDIR /app
