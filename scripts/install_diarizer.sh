#!/bin/bash
# Install the speaker diarizer (STORY-L02). You run this yourself; MeetingMind never downloads.
#   scripts/install_diarizer.sh [DATA_DIR]
# Creates DATA_DIR/diarizer/venv with two pinned packages (from PyPI) and downloads two model files
# (from GitHub releases). Each model is checked against a pinned SHA-256 before it is put in
# place. Running it twice changes nothing. Remove it all with: rm -rf DATA_DIR/diarizer
set -euo pipefail
DATA="${1:-$HOME/Library/Application Support/MeetingMind}"
D="$DATA/diarizer"; M="$D/models"
PY="${MM_INSTALL_PYTHON:-/usr/bin/python3}"
SEG_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
EMB_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx"
SEG_SHA="220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"
EMB_SHA="ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e"

sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
have() { [ -f "$1" ] && [ "$(sha "$1")" = "$2" ]; }

umask 077
mkdir -p "$M"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

if [ ! -x "$D/venv/bin/python" ]; then "$PY" -m venv "$D/venv"; fi
if ! "$D/venv/bin/python" -c "import importlib.metadata as m,sys;sys.exit(0 if (m.version('sherpa-onnx'),m.version('numpy'))==('2.0.4','2.0.2') else 1)" 2>/dev/null; then
  "$D/venv/bin/python" -m pip install --quiet sherpa-onnx==2.0.4 numpy==2.0.2
fi

if ! have "$M/embedding.onnx" "$EMB_SHA"; then
  curl -fsSL --max-time 300 --retry 2 -o "$TMP/embedding.onnx" "$EMB_URL"
  have "$TMP/embedding.onnx" "$EMB_SHA" || { echo "embedding.onnx does not match its pinned SHA-256; not installed" >&2; exit 1; }
  mv "$TMP/embedding.onnx" "$M/embedding.onnx"
fi
if ! have "$M/segmentation.onnx" "$SEG_SHA"; then
  curl -fsSL --max-time 300 --retry 2 -o "$TMP/seg.tar.bz2" "$SEG_URL"
  tar -xjf "$TMP/seg.tar.bz2" -C "$TMP" sherpa-onnx-pyannote-segmentation-3-0/model.onnx
  have "$TMP/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" "$SEG_SHA" || { echo "segmentation model does not match its pinned SHA-256; not installed" >&2; exit 1; }
  mv "$TMP/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" "$M/segmentation.onnx"
fi
echo "diarizer installed in $D"
