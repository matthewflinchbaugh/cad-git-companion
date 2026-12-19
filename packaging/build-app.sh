#!/usr/bin/env bash
# macOS / Linux: builds the companion as a stand-alone app into dist/.
#   macOS -> dist/CAD Git Companion.app (zipped)    Linux -> dist/cad-git-companion (folder, tar.gz)
set -euo pipefail
cd "$(dirname "$0")/../companion"
python3 -m venv .venv-build
. .venv-build/bin/activate
pip install -q --upgrade pip
pip install -q . pyinstaller
NAME="CAD Git Companion"
VER=$(python -c "import cadgit;print(cadgit.__version__)")
pyinstaller --noconfirm --clean --windowed --name "$NAME" \
  --collect-submodules keyring --hidden-import keyring.backends --add-data "cadgit/fusion_addin:cadgit/fusion_addin" \
  --distpath ../dist/app --workpath ../build/pyi cadgit/__main__.py
cd ../dist
if [[ "$(uname)" == "Darwin" ]]; then
  ditto -c -k --keepParent "app/$NAME.app" "CAD-Git-Companion-$VER-macos-$(uname -m).zip"
else
  tar -C app -czf "CAD-Git-Companion-$VER-linux-$(uname -m).tar.gz" "$NAME"
fi
ls -lh ./*.zip ./*.tar.gz 2>/dev/null || true
