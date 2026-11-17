#!/usr/bin/env bash
# Install Foundry v1.9.0 and solc 0.8.37 from their GitHub releases, each checked against the
# sha256 digest the publisher's release lists. Prints the paths as GitHub env lines.
set -euo pipefail

FOUNDRY_TAG="v1.9.0"
FOUNDRY_FILE="foundry_${FOUNDRY_TAG}_linux_amd64.tar.gz"
FOUNDRY_SHA256="8d17599b42e3139f1a9c171be3798c4ed8e743ae17b84cc3435e57bf2a51ae99"
SOLC_TAG="v0.8.37"
SOLC_SHA256="5de843c2c93563cc66425c99a4fb13fdbf32b4c4ae07469480faaf126e14404a"

dir="${RUNNER_TEMP:-/tmp}/toolchain"
mkdir -p "$dir/bin"
cd "$dir"
curl -fsSL --retry 3 -o "$FOUNDRY_FILE" "https://github.com/foundry-rs/foundry/releases/download/${FOUNDRY_TAG}/${FOUNDRY_FILE}"
echo "${FOUNDRY_SHA256}  ${FOUNDRY_FILE}" | sha256sum -c -
tar -xzf "$FOUNDRY_FILE" -C bin
curl -fsSL --retry 3 -o bin/solc "https://github.com/ethereum/solidity/releases/download/${SOLC_TAG}/solc-static-linux"
echo "${SOLC_SHA256}  bin/solc" | sha256sum -c -
chmod +x bin/*
"$dir/bin/forge" --version
"$dir/bin/solc" --version | tail -n 1
echo "$dir/bin" >> "${GITHUB_PATH:-/dev/null}"
echo "SOLC_PATH=$dir/bin/solc" >> "${GITHUB_ENV:-/dev/null}"
