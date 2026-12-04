FROM ghcr.io/srl-labs/containerlab/devcontainer-dind-slim:latest

USER root

RUN apt-get update && apt-get upgrade -y && apt-get install -y tmux && rm -rf /var/lib/apt/lists/*

RUN groupadd -f clab_admins && usermod -aG clab_admins,docker vscode

RUN python3 -m venv /opt/venv && chown -R vscode:vscode /opt/venv

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

RUN echo "alias ll='ls -la'" >> /etc/bash.bashrc

USER vscode
