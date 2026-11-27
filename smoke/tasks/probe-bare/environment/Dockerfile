FROM debian:bookworm-slim
# bash and the base system alone: no curl, no Node.js, no package archive at setup
RUN useradd --create-home --shell /bin/bash agent
WORKDIR /app
RUN chown agent:agent /app
