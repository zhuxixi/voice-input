"""NPU-only Whisper model registry, local snapshot resolution, and runtime adapter.

This module intentionally uses only the standard library at import time. OpenVINO
GenAI is imported lazily only when constructing a pipeline without an injected
factory, keeping the CUDA/CPU engine facade independent of the NPU runtime.
"""

import os
from collections.abc import Mapping
from pathlib import Path
import re
import shlex
import sys
from types import MappingProxyType, SimpleNamespace


DEFAULT_MODEL = "small-int8-ov"
NPU_MODELS = MappingProxyType({
    DEFAULT_MODEL: "OpenVINO/whisper-small-int8-ov",
    "large-v3-turbo-int8-ov": "OpenVINO/whisper-large-v3-turbo-int8-ov",
    "large-v3-turbo-fp16-ov-npu": "movensys/whisper-large-v3-turbo-fp16-ov-npu",
})

NPU_LIB_DIR = "/usr/lib/x86_64-linux-gnu"
NPU_COMPILE_CACHE = os.path.expanduser("~/.cache/voice-input/npu-compile-cache")

_ENCODER = "openvino_encoder_model.xml"
_REVISION = re.compile(r"[0-9a-fA-F]{40}\Z")
_ZERO_REVISION = "0" * 40


def _is_valid_revision(revision: str) -> bool:
    """True for a 40-hex commit hash that is not Git's all-zero null OID."""
    return bool(_REVISION.fullmatch(revision)) and revision != _ZERO_REVISION


def model_config(alias: str) -> str:
    """Return the immutable registry's Hugging Face repository for an alias."""
    try:
        return NPU_MODELS[alias]
    except KeyError:
        supported = ", ".join(NPU_MODELS)
        raise ValueError(
            f"[voice-input] unsupported NPU model {alias!r}; "
            f"supported aliases: {supported}"
        ) from None


def _mapped_home(env: Mapping[str, str]) -> Path:
    home = env.get("HOME")
    if not home:
        raise ValueError(
            "[voice-input] HOME is required for the default or ~/ Hugging Face "
            "cache path; set HOME or an explicit absolute HF_HUB_CACHE"
        )
    return Path(home)


def _expand_cache_path(value: str, env: Mapping[str, str]) -> Path:
    if value == "~":
        return _mapped_home(env)
    if value.startswith("~/"):
        return _mapped_home(env) / value[2:]
    return Path(value)


def cache_root(env: Mapping[str, str]) -> Path:
    """Compute the HF hub cache solely from the supplied environment mapping."""
    if env.get("HF_HUB_CACHE"):
        variable = "HF_HUB_CACHE"
        root = _expand_cache_path(env[variable], env)
    elif env.get("HF_HOME"):
        variable = "HF_HOME"
        root = _expand_cache_path(env[variable], env) / "hub"
    elif env.get("XDG_CACHE_HOME"):
        variable = "XDG_CACHE_HOME"
        root = (_expand_cache_path(env[variable], env)
                / "huggingface" / "hub")
    else:
        variable = "HOME"
        root = _mapped_home(env) / ".cache" / "huggingface" / "hub"
    if not root.is_absolute():
        value = env[variable]
        raise ValueError(
            f"[voice-input] {variable}={value!r} gives a relative path; "
            "the NPU model cache root must be an absolute path shared by the "
            "download shell and the voice-hold service"
        )
    return root


def model_snapshots_base(alias: str, env: Mapping[str, str]) -> Path:
    """Return the registered repository's local HF hub snapshots directory."""
    repo = model_config(alias)
    return cache_root(env) / f"models--{repo.replace('/', '--')}" / "snapshots"


def _download_hints(alias: str, repo: str, root: Path) -> str:
    # The hint is pasted into a shell: quote the cache root so a path with
    # spaces stays a single --cache-dir argument (plain paths stay unquoted).
    return (f"./download-npu-model.sh {alias} or "
            f"HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download {repo} "
            f"--cache-dir {shlex.quote(str(root))}")


def _ref_state(ref: Path, alias: str, repo: str) -> bool:
    """True when the refs/main entry exists (even as a dangling symlink).

    Only a genuinely missing entry returns False. A failed lookup (for
    example refs/ without search permission) raises instead of being
    mistaken for "no ref", because falling through to the snapshot scan
    would silently load an older revision.
    """
    try:
        os.lstat(ref)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise RuntimeError(
            f"Whisper model {alias!r} ({repo}) has an unreadable ref {ref}; "
            f"expected a 40-hex revision with {_ENCODER}; "
            f"delete or fix {ref}: {exc}"
        ) from exc
    return True


def resolve_model_path(alias: str, *, base: str | None = None,
                       env: Mapping[str, str] | None = None) -> str:
    """Resolve a registered model strictly from its local HF hub snapshot."""
    repo = model_config(alias)
    if base is None:
        if env is None:
            env = dict(os.environ)
            if not env.get("HOME"):
                env["HOME"] = str(Path.home())
        snapshots = model_snapshots_base(alias, env)
    else:
        snapshots = Path(base)

    ref = snapshots.parent / "refs" / "main"
    revision = None
    if _ref_state(ref, alias, repo):
        try:
            revision = ref.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError) as exc:
            raise RuntimeError(
                f"Whisper model {alias!r} ({repo}) has unreadable ref {ref}; "
                f"expected a 40-hex revision with {_ENCODER}; "
                f"delete or fix {ref}: {exc}"
            ) from exc
        if not _is_valid_revision(revision):
            raise RuntimeError(
                f"Whisper model {alias!r} ({repo}) has invalid revision "
                f"{revision!r} in {ref}; expected a non-zero 40-hex revision and "
                f"{_ENCODER}; delete or fix {ref}"
            )
        candidates = [snapshots / revision]
    else:
        candidates = (
            [path for path in sorted(snapshots.iterdir(), key=lambda path: path.name)
             if path.name != _ZERO_REVISION]
            if snapshots.is_dir() else []
        )

    for candidate in candidates:
        if (candidate / _ENCODER).is_file():
            return str(candidate)

    revisions = ", ".join(path.name for path in candidates) or "<none>"
    raise RuntimeError(
        f"Whisper model {alias!r} ({repo}) not found under {snapshots}; "
        f"checked revision(s) {revisions}, each requiring {_ENCODER} — run "
        f"{_download_hints(alias, repo, snapshots.parent.parent)}"
    )


def pipeline_kwargs() -> dict:
    """Return fresh stateful NPU pipeline construction kwargs."""
    return {
        "NPU_PLATFORM": "NPU4000",
        "word_timestamps": True,
        "CACHE_DIR": NPU_COMPILE_CACHE,
    }


def child_env(env: dict, prepend_library_path) -> dict:
    """Inject the NPU runtime library directory into an environment copy."""
    env["LD_LIBRARY_PATH"] = prepend_library_path(env, [NPU_LIB_DIR])
    return env


def build_model(alias: str, *, pipeline_factory=None, model_base=None):
    path = resolve_model_path(alias, base=model_base)
    if pipeline_factory is None:
        from openvino_genai import WhisperPipeline as pipeline_factory
    return _NpuWhisperAdapter(path, pipeline_factory)


def _load_wav_samples(path: str):
    """wav(16-bit PCM) -> float32 samples for openvino_genai generate()."""
    import wave

    with wave.open(path) as w:
        if w.getsampwidth() != 2:
            raise ValueError(
                f"wav 采样宽度 {w.getsampwidth()} 字节 ≠ 2(int16);"
                "先转成 16kHz mono 16-bit(arecord -f S16_LE 即是)"
            )
        if w.getframerate() != 16000 or w.getnchannels() != 1:
            print(
                f"[voice-input] warn: wav 非 16kHz mono(实际 {w.getframerate()}Hz "
                f"{w.getnchannels()}ch),whisper 内部会重采样",
                file=sys.stderr,
            )
        data = w.readframes(w.getnframes())

    import numpy as np

    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


class _NpuWhisperAdapter:
    """Adapt openvino_genai WhisperPipeline to the faster-whisper call shape."""

    def __init__(self, model_dir: str, pipeline_factory):
        self._pipe = pipeline_factory(model_dir, device="NPU",
                                      **pipeline_kwargs())

    def transcribe(self, wav, language="zh", initial_prompt=None, hotwords=None,
                   **_ignored):
        gen_kwargs = {}
        if initial_prompt:
            gen_kwargs["initial_prompt"] = initial_prompt
        if hotwords:
            gen_kwargs["hotwords"] = hotwords
        samples = _load_wav_samples(wav)
        result = self._pipe.generate(samples, language=language, **gen_kwargs)
        text = self._extract_text(result)
        segments = [SimpleNamespace(text=text)] if text else []
        return segments, SimpleNamespace(language=language)

    @staticmethod
    def _extract_text(result) -> str:
        """Accept generate results shaped as str, .text, or a .texts list."""
        if isinstance(result, str):
            return result.strip()
        for attr in ("text", "texts"):
            value = getattr(result, attr, None)
            if isinstance(value, str):
                return value.strip()
            if isinstance(value, list):
                return " ".join(str(x) for x in value).strip()
        return str(result).strip()
