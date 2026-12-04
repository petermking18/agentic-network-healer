#!/usr/bin/env bash
set -euo pipefail

# Install network device images
xz -dc images/cEOS-lab-4.32.0F.tar.xz | docker import - ceos:4.32.0F
docker pull wbitt/network-multitool:3.22
docker pull ghcr.io/nokia/srlinux:24.10

# Install python deps
python -m pip install --upgrade pip && python -m pip install -r controller/requirements.txt

# Deploy network with cleanup just in case
clab destroy --topo network/topology.clab.yml --cleanup 2>/dev/null || true
clab deploy --topo network/topology.clab.yml --reconfigure

# Apply initial network device configuration after clab is running
python .devcontainer/initial-deploy.py