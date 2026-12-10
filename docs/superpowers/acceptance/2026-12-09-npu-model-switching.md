# NPU model switching acceptance record

- Date: 2026-12-09
- Branch: `issue-58-npu-model-switching`
- Implementation HEAD under test: `5e9829d346047baca6b03a27a385b11c48b101e9`
- Final fix wave base: `d2f9b94742e6725e55913f02c1a6dff77abdf352`
- Baseline: `c64860c56283bc237770da703c55c737d75917bd`

All unittest commands below were run separately with `VOICE_INPUT_ENGINE` and `VOICE_INPUT_MODEL` explicitly unset. No real-NPU `TestEndToEnd` body was run; unittest discovered it and recorded its declared skip.

## Acceptance matrix

| ID | What it verifies | Exact command run | Result | Notes |
|---|---|---|---|---|
| A1 | Model registry, exact alias/repository mappings, NPU/CUDA defaults, unknown-alias failure | `env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_engine test_npu_engine test_download_npu_model` | **pass** — exit 0; `Ran 109 tests in 2.108s`; `OK` | Includes `test_npu_engine.TestModelRegistry`; no skips. |
| A2 | Offline snapshot resolution, absolute cache-root enforcement, `refs/main` precedence and broken-ref rejection, actionable missing-model errors | `env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_npu_engine test_download_npu_model test_engine.TestModelPrecheck test_engine.TestOvResolve` | **pass** — exit 0; `Ran 45 tests in 0.874s`; `OK` | Includes relative `HF_HUB_CACHE`/`HF_HOME`/`XDG_CACHE_HOME`/`HOME` rejection, dangling and empty `refs/main` fixtures beside valid snapshots, and fallback `--cache-dir` hints; no skips. |
| A3 | Stateful NPU construction, model selection, cache kwargs, error propagation, facade dispatch | `env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_engine test_npu_engine test_download_npu_model` | **pass** — exit 0; `Ran 109 tests in 2.108s`; `OK` | Includes pipeline construction/error propagation and NPU dispatch/construction tests; no skips. |
| A4 | Shared prompt/call-chain files remain unchanged | `baseRef=c64860c56283bc237770da703c55c737d75917bd; git diff --exit-code "$baseRef" -- voice-ptt.py transcribe_once.py transcribe_worker.py terms.py transcribe_guard.py` | **pass** — exit 0; empty diff | Covers committed and working-tree changes. |
| A5 | CUDA/7700K behavior and protected deployment paths remain unchanged | `env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_engine test_npu_engine test_download_npu_model`<br>`env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_terms test_worker_protocol test_worker_supervisor test_vad_trim`<br>`env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_transcribe_worker.TestWorkerLoop`<br>`env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_transcribe_worker.TestArchiveHook`<br>`env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_transcribe_worker.TestVadWiring test_transcribe_worker.TestCorrectionsWiring test_transcribe_worker.TestPreambleInvalidEngine test_transcribe_worker.TestArgv test_transcribe_worker.TestRealProcessEof test_transcribe_worker.TestEchoGuard`<br>`baseRef=c64860c56283bc237770da703c55c737d75917bd; git diff --exit-code "$baseRef" -- voice-ptt.sh voice-toggle.sh test-mic.sh voice-ptt.py paste.py media_pause.py download-model.sh download-model.py voice_hold.py vad_trim.py archive.py worker_protocol.py worker_supervisor.py` | **pass** — exits 0; `Ran 109 tests in 2.108s` / `OK`; `Ran 161 tests in 6.265s` / `OK (skipped=1)`; `Ran 8 tests in 30.250s` / `OK`; `Ran 7 tests in 35.088s` / `OK`; `Ran 11 tests in 30.232s` / `OK`; protected-file diff empty | The one skip is `test_vad_trim.TestEndToEnd.test_repro_has_no_silence_hallucination`: `needs repro wav + npu deps + VOICE_INPUT_ENGINE=npu`. OpenVINO isolation tests passed in the 105-test group. |
| A6 | NPU downloader aliases, absolute cache-root enforcement, endpoint, exit statuses, offline verification, shell syntax | `env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_npu_engine test_download_npu_model test_engine.TestModelPrecheck test_engine.TestOvResolve`<br>`bash -n download-npu-model.sh && bash -n voice-toggle.sh && bash -n test-mic.sh` | **pass** — exits 0; `Ran 45 tests in 0.874s`; `OK`; shell syntax produced no output | Includes all `test_download_npu_model` integration tests using a fake `hf`; a relative cache root fails before `hf` is called. `download-model.sh` is also covered by A5's empty diff. |
| A7 | NPU/CUDA shell prechecks and actionable errors | `bash -n download-npu-model.sh && bash -n voice-toggle.sh && bash -n test-mic.sh`<br>`env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_npu_engine test_download_npu_model test_engine.TestModelPrecheck test_engine.TestOvResolve` | **pass** — exits 0; shell syntax produced no output; `Ran 45 tests in 0.874s`; `OK` | Includes `test_engine.TestModelPrecheck`; missing-model wrapper output contains both the download script and `venv/bin/hf download ... --cache-dir <root>` fallback; no skips. |
| A8 | Benchmark uses production stateful NPU kwargs and retains existing CLI/report/watchdog contracts | `env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL python3 -m unittest -v test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_vad_trim test_transcribe_guard test_skill_package` | **pass** — exit 0; `Ran 361 tests in 11.309s`; `OK (skipped=8)` | All `test_bench` tests passed. Skip reasons: two real-tokenizer tests (`no tokenizer.json reachable via probe paths`); one end-to-end VAD test (`needs repro wav + npu deps + VOICE_INPUT_ENGINE=npu`); four `TestOptionsFromEnv` tests (`needs faster-whisper for VadOptions`); one `TestSpeechSpans` test (`numpy/faster_whisper not importable`). |
| A9 | Both READMEs and the example unit document aliases, absolute/shared cache roots, explicit fallback cache arguments, venv `hf` repair, restart-based switching/rollback, compile/cache behavior, archive verification, and CUDA-unit isolation | `rg -n 'VOICE_INPUT_MODEL=|download-npu-model.sh|systemctl --user restart voice-hold|--cache-dir|pip install -U huggingface_hub' README.md README.zh-CN.md contrib/voice-hold.service` | **pass** — exit 0 | Output shows the NPU-example/CUDA replacement warnings beside both install flows, `venv/bin/pip install -U huggingface_hub`, and `hf download ... --cache-dir <same root>` in both READMEs. The example unit has equivalent comments and all directives remain byte-identical. |
| U1 | Post-merge OmniBook A → B → A/small configuration round trip with real dictation and archive confirmation | post-merge user test | **pending — post-merge on OmniBook (Task 5)** | Not claimed or simulated by this branch verification. |

## Follow-up fix after the final scoped re-review

The re-review left one Important finding open (a failed ref lookup, for example an unreadable `refs/` directory, was still treated as "no ref" and could select an older snapshot) and one Minor (the fallback hint interpolated the cache root without shell quoting). Both were fixed in a follow-up commit on top of `d6499b1`:

- `npu_engine._ref_state` now decides presence with `os.lstat`: only `FileNotFoundError` means "no ref"; any other `OSError` raises a `RuntimeError` naming the ref path, repository, required encoder and repair guidance.
- `npu_engine._download_hints` shell-quotes the cache root (`shlex.quote`); plain paths stay unquoted.

Covering tests added: `test_npu_engine.TestSnapshotResolution.test_unreadable_refs_dir_fails_instead_of_scanning_snapshots` (skipped when running as root, where permission bits are not enforced) and `test_npu_engine.TestSnapshotResolution.test_fallback_download_hint_shell_quotes_a_cache_root_with_spaces`. Re-run on the follow-up commit: focused A2/A6/A7 group `Ran 45 tests` / `OK`; engine + NPU engine + downloader + benchmark + terms `Ran 209 tests` / `OK`; core group `Ran 361 tests` / `OK (skipped=8)`. The three models installed in the real Hugging Face cache still resolve through the changed code. U1 remains pending.

## Protected-file checks

Both checks compare against `c64860c56283bc237770da703c55c737d75917bd`, include committed and uncommitted changes, exited 0, and produced no diff output:

```bash
baseRef=c64860c56283bc237770da703c55c737d75917bd
git diff --exit-code "$baseRef" -- voice-ptt.py transcribe_once.py transcribe_worker.py terms.py transcribe_guard.py
git diff --exit-code "$baseRef" -- voice-ptt.sh voice-toggle.sh test-mic.sh voice-ptt.py paste.py media_pause.py download-model.sh download-model.py voice_hold.py vad_trim.py archive.py worker_protocol.py worker_supervisor.py
```

## Shell and diff checks

| Command | Exit | Result |
|---|---:|---|
| `bash -n download-npu-model.sh && bash -n voice-toggle.sh && bash -n test-mic.sh` | 0 | pass; no output |
| `git diff --check c64860c56283bc237770da703c55c737d75917bd` | 2 | Two pre-existing hits in the approved design document: line 6 (`Issue: https://github.com/zhuxixi/voice-input/issues/58  `) and line 7 (`状态：设计草稿，待交叉复核和用户批准  `). These are Markdown hard line breaks introduced by approved-design commit `187eb41`, not this change. Controller ruling: preserve the approved file byte-for-byte and record the result honestly. |
| `git diff --check c64860c56283bc237770da703c55c737d75917bd -- . ':(exclude)docs/superpowers/specs/2026-12-09-npu-model-switching-design.md'` | 0 | pass; no whitespace errors outside the preserved approved design file |
| `git diff --check HEAD -- README.md README.zh-CN.md contrib/voice-hold.service docs/superpowers/acceptance/2026-12-09-npu-model-switching.md` | 0 | pass; no output |

## Regression totals

| Group | Tests | Result |
|---|---:|---|
| Core/system Python (includes benchmark) | 361 | `OK (skipped=8)`; 11.246s |
| Engine + NPU engine + downloader | 111 | `OK`; 2.108s (this follow-up also re-ran the group with benchmark + terms: 209 tests OK) |
| Terms + protocol + supervisor + VAD | 161 | `OK (skipped=1)` |
| Worker loop | 8 | `OK` |
| Worker archive hook | 7 | `OK` |
| Worker VAD/corrections/preamble/argv/EOF/echo guard | 11 | `OK` |

The groups overlap by design; their counts must not be summed into a unique-test total. The final fix wave reran the first two groups; the other rows retain their earlier full-branch results. U1 remains pending for the post-merge OmniBook round trip.
