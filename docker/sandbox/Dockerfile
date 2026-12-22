FROM ghcr.io/astral-sh/uv:0.6.14 AS uv_bin
FROM node:22-bookworm-slim AS node_bin
FROM python:3.12-slim-bookworm

ARG SANDBOX_UID=1000
ARG SANDBOX_GID=1000

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium \
    UV_LINK_MODE=copy \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
      bash \
      build-essential \
      ca-certificates \
      chromium \
      curl \
      fluxbox \
      fonts-dejavu-core \
      fonts-liberation \
      git \
      jq \
      novnc \
      procps \
      ripgrep \
      scrot \
      sudo \
      websockify \
      x11-utils \
      x11vnc \
      xdotool \
      xvfb \
    && rm -rf /var/lib/apt/lists/*

# Copy uv and Node.js 22 without clobbering Python in /usr/local
COPY --from=uv_bin /uv /uvx /usr/local/bin/
COPY --from=node_bin /usr/local/bin/node /usr/local/bin/node
COPY --from=node_bin /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Install pinned global CLI agent (OpenCode) and Playwright MCP server
RUN npm install -g --unsafe-perm @opencode/cli@2.6.7 @playwright/mcp@0.0.88 \
    && npm cache clean --force

# Create non-root sandbox user with passwordless sudo inside the isolated container
RUN groupadd -g "${SANDBOX_GID}" sandbox \
    && useradd -m -u "${SANDBOX_UID}" -g "${SANDBOX_GID}" -s /bin/bash sandbox \
    && echo "sandbox ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/sandbox \
    && chmod 0440 /etc/sudoers.d/sandbox \
    && mkdir -p /workspace /opt/sandbox-venv /etc/sandbox-config /etc/sandbox-skills /run/sandbox-proxy /run/sandbox-novnc \
    && chown -R sandbox:sandbox /workspace /opt/sandbox-venv /run/sandbox-novnc

USER sandbox
ENV HOME=/home/sandbox \
    PATH="/home/sandbox/.local/bin:/opt/sandbox-venv/bin:/usr/local/bin:/usr/bin:/bin"

# Preinstall pinned Mistral Vibe CLI and Playwright Python package
RUN uv venv /opt/sandbox-venv \
    && uv pip install --python /opt/sandbox-venv/bin/python playwright==1.58.0 httpx==0.28.1 pillow==11.1.0 \
    && uv tool install mistral-vibe==3.2.7 \
    && uv cache clean

COPY --chown=sandbox:sandbox uds_bridge.py /usr/local/bin/sandbox-uds-bridge.py
COPY --chown=sandbox:sandbox entrypoint.sh /usr/local/bin/sandbox-entrypoint.sh
RUN sudo chmod 0755 /usr/local/bin/sandbox-uds-bridge.py /usr/local/bin/sandbox-entrypoint.sh

WORKDIR /workspace

ENTRYPOINT ["/usr/local/bin/sandbox-entrypoint.sh"]
