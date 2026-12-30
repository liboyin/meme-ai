FROM mcr.microsoft.com/devcontainers/python:3.15-bookworm

RUN rm -f /etc/apt/sources.list.d/yarn.list /usr/share/keyrings/yarn-archive-keyring.gpg \
    && su vscode -c "curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -" \
    && curl -fsSL -o /usr/share/keyrings/githubcli-archive-keyring.gpg https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y gh nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    && curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh

# Git reaches GitHub through the forwarded SSH agent. These are the host keys from https://api.github.com/meta,
# so that the first connection does not stop at a prompt.
COPY --chmod=644 github_known_hosts /etc/ssh/ssh_known_hosts

# A new volume takes the owner of its mount point in the image, and would otherwise belong to root.
RUN install -d -o vscode -g vscode -m 700 /home/vscode/persist /home/vscode/.gemini

ENV PATH="/workspaces/meme-ai/.venv/bin:${PATH}"

WORKDIR /workspaces/meme-ai
