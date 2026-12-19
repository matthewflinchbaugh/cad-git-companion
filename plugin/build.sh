#!/usr/bin/env bash
# Builds the SolidCraft plugin package: dist/cad-git-companion-<version>.zip
# Needs: rustup target add wasm32-unknown-unknown; cargo install wasm-tools
set -euo pipefail
cd "$(dirname "$0")"
PKG=cad-git-companion
VER=$(python3 -c "import json;print(json.load(open('$PKG/plugin.json'))['version'])")
cargo build --release --target wasm32-unknown-unknown --manifest-path src/Cargo.toml --target-dir target
wasm-tools component new target/wasm32-unknown-unknown/release/cad_git_companion.wasm -o "$PKG/$PKG.wasm"
wasm-tools validate "$PKG/$PKG.wasm"
mkdir -p dist && rm -f "dist/$PKG-$VER.zip"
(cd "$PKG" && zip -q -X "../dist/$PKG-$VER.zip" plugin.json "$PKG.wasm")
echo "dist/$PKG-$VER.zip"
