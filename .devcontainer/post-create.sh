#!/usr/bin/env bash
set -euo pipefail

xz -dc images/cEOS-lab-4.32.0F.tar.xz | docker import - ceos:4.32.0F
docker pull wbitt/network-multitool:latest
docker pull ghcr.io/nokia/srlinux:24.10

python -m pip install --upgrade pip && python -m pip install -r requirements.txt