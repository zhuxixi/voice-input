#!/usr/bin/env bash
set -euo pipefail

repoDir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

if [ "$#" -ne 1 ]; then
    echo "usage: $0 <NPU-model-alias>" >&2
    exit 1
fi
alias="$1"

if [ ! -x "$repoDir/venv/bin/python3" ]; then
    echo "download-npu-model.sh: project venv interpreter not found at $repoDir/venv/bin/python3" >&2
    exit 1
fi

modelRepo=$("$repoDir/venv/bin/python3" -c '
import sys
sys.path.insert(0, sys.argv[1])
from npu_engine import model_config
try:
    print(model_config(sys.argv[2]))
except ValueError as exc:
    sys.exit(str(exc))
' "$repoDir" "$alias")

cacheRoot=$("$repoDir/venv/bin/python3" -c '
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from npu_engine import cache_root
try:
    print(cache_root(dict(os.environ, HOME=str(Path.home()))).absolute())
except ValueError as exc:
    sys.exit(str(exc))
' "$repoDir")

if [ ! -x "$repoDir/venv/bin/hf" ]; then
    echo "download-npu-model.sh: install huggingface_hub into the project venv to provide venv/bin/hf" >&2
    exit 1
fi

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
"$repoDir/venv/bin/hf" download "$modelRepo" --cache-dir "$cacheRoot" >&2
"$repoDir/venv/bin/python3" -c '
import sys
sys.path.insert(0, sys.argv[1])
from npu_engine import resolve_model_path
try:
    print(resolve_model_path(sys.argv[2]))
except (ValueError, RuntimeError, OSError) as exc:
    sys.exit(str(exc))
' "$repoDir" "$alias"
