import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock as _mock
from unittest import mock

import terms
from terms import DEFAULT_TERMS_PATH, load_terms, build_prompt, build_transcribe_kwargs


class TestLoadTerms(unittest.TestCase):
    def test_missing_file_returns_empty_no_raise(self):
        # 文件不存在 -> 空配置,不抛
        cfg = load_terms("/nonexistent/path/terms.json")
        self.assertEqual(cfg, {"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []})

    def test_invalid_json_returns_empty_no_raise(self):
        # JSON 错 -> 空配置,不抛
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write("{not valid json")
            path = f.name
        try:
            cfg = load_terms(path)
            self.assertEqual(cfg, {"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []})
        finally:
            os.unlink(path)

    def test_valid_json_sets_defaults(self):
        # 只给 terms,缺 hotwords -> setdefault 补 None
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"terms": ["zima", "jfox"]}, f)
            path = f.name
        try:
            cfg = load_terms(path)
            self.assertEqual(cfg, {"terms": ["zima", "jfox"], "hotwords": None, "corrections": {}, "pinned_terms": []})
        finally:
            os.unlink(path)

    def test_default_path_points_to_xdg_config(self):
        self.assertEqual(
            DEFAULT_TERMS_PATH,
            os.path.expanduser("~/.config/voice-input/terms.json"),
        )


class TestBuildPrompt(unittest.TestCase):
    def test_empty_terms_returns_none(self):
        self.assertIsNone(build_prompt([]))

    def test_normal_terms_embeds_in_chinese_sentence(self):
        prompt = build_prompt(["zima", "jfox"])
        self.assertIn("zima", prompt)
        self.assertIn("jfox", prompt)
        self.assertIn("术语", prompt)  # 中文包装句


class TestFillTerms(unittest.TestCase):
    def test_empty_terms(self):
        self.assertEqual(terms.fill_terms([]), ([], None, False))
        self.assertIsNone(terms.build_prompt([]))

    def test_no_word_cap_with_generous_counter(self):
        many = [f"term{i}" for i in range(42)]
        kept, tokens, estimated = terms.fill_terms(many, token_count=lambda s: 10)
        self.assertEqual(len(kept), 42)     # 无 30 上限
        self.assertFalse(estimated)

    def test_budget_truncates(self):
        words = [f"w{i}" for i in range(30)]
        # 每加一个词 +10 token,预算 200 -> 前 20 个可行
        kept, tokens, _ = terms.fill_terms(
            words, token_count=lambda s: s.count("、") * 10 + 10)
        self.assertEqual(len(kept), 20)
        self.assertLessEqual(tokens, terms.MAX_PROMPT_TOKENS)

    def test_first_term_kept_even_when_over_budget(self):
        with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            kept, _, _ = terms.fill_terms(["超长词"], token_count=lambda s: 9999)
        self.assertEqual(kept, ["超长词"])
        self.assertIn("token budget", err.getvalue())

    def test_single_over_budget_term_still_warns(self):
        with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            kept, tokens, _ = terms.fill_terms(["超长词"], token_count=lambda s: 9999)
        self.assertEqual(kept, ["超长词"])
        self.assertIn("token budget", err.getvalue())

    def test_none_counter_uses_estimate(self):
        many = [f"词汇{i:02d}" for i in range(40)]
        # warned-once 是进程级状态;先前测试可能已翻转它,故重置后再断言提示
        with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
            with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                kept, tokens, estimated = terms.fill_terms(many, token_count=None)
        self.assertTrue(estimated)
        self.assertIsNotNone(tokens)
        self.assertGreater(len(kept), 0)
        self.assertIn("no word cap", err.getvalue())

    def test_estimate_warning_only_once(self):
        with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
            with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                terms.fill_terms(["a"], token_count=None)
                terms.fill_terms(["b"], token_count=None)
        self.assertEqual(err.getvalue().count("no word cap"), 1)

    def test_non_list_terms_degrades(self):
        self.assertIsNone(terms.build_prompt("zima"))
        self.assertEqual(terms.fill_terms("zima"), ([], None, False))


class TestBuildTranscribeKwargs(unittest.TestCase):
    def test_hotwords_none_returns_empty(self):
        # hotwords=None/缺失 -> 空 dict(不传 hotwords,等价现状)
        self.assertEqual(build_transcribe_kwargs({"hotwords": None}), {})
        self.assertEqual(build_transcribe_kwargs({}), {})

    def test_hotwords_empty_list_returns_empty(self):
        self.assertEqual(build_transcribe_kwargs({"hotwords": []}), {})

    def test_hotwords_present_returns_kwarg(self):
        # faster-whisper hotwords 是 Optional[str],list 须 join 成空格分隔字符串
        kw = build_transcribe_kwargs({"hotwords": ["zima", "jfox"]})
        self.assertEqual(kw, {"hotwords": "zima jfox"})

    def test_hotwords_str_passed_through(self):
        self.assertEqual(build_transcribe_kwargs({"hotwords": "zima jfox"}), {"hotwords": "zima jfox"})

    def test_hotwords_int_not_passed(self):
        # 非 list/str 真值(int)不传,避免 faster-whisper .strip() 崩
        self.assertEqual(build_transcribe_kwargs({"hotwords": 123}), {})

    def test_hotwords_dict_not_passed(self):
        self.assertEqual(build_transcribe_kwargs({"hotwords": {"a": "b"}}), {})

    def test_hotwords_bool_not_passed(self):
        self.assertEqual(build_transcribe_kwargs({"hotwords": True}), {})

    def test_hotwords_list_nonstr_joined(self):
        # list 非 str 元素 join 成 str(不崩)
        self.assertEqual(build_transcribe_kwargs({"hotwords": [1, 2]}), {"hotwords": "1 2"})

    def test_hotwords_all_blank_list_not_passed(self):
        # 全空白元素 list(["",""] / [" "," "])join 得空格串,strip 后不传
        self.assertEqual(build_transcribe_kwargs({"hotwords": ["", ""]}), {})
        self.assertEqual(build_transcribe_kwargs({"hotwords": [" ", " "]}), {})


class TestLoadTermsRobustness(unittest.TestCase):
    """malformed config 安全降级(spec §3.5:任何配置问题不得阻断转写)。"""

    def _with_content(self, content_bytes):
        with tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False) as f:
            f.write(content_bytes)
            return f.name

    def test_non_dict_json_degrades(self):
        # JSON 顶层非 dict(裸数组) -> load_terms 降级空配置
        path = self._with_content(b"[1,2,3]")
        try:
            self.assertEqual(load_terms(path), {"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []})
        finally:
            os.unlink(path)

    def test_non_utf8_degrades(self):
        # 非 UTF-8 字节 -> UnicodeDecodeError 被兜底 -> 降级
        path = self._with_content(b"\xff\xfe\x00{")
        try:
            self.assertEqual(load_terms(path), {"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []})
        finally:
            os.unlink(path)

    def test_terms_field_non_list_build_prompt_none(self):
        # terms 字段非 list(string/int/dict) -> build_prompt 守卫返回 None
        self.assertIsNone(build_prompt("zima"))
        self.assertIsNone(build_prompt(123))
        self.assertIsNone(build_prompt({"a": 1}))

    def test_terms_list_of_nonstr_does_not_crash(self):
        # terms=[1,2](int 元素) -> 不崩,isinstance(list) 通过后 join 成 "1、2"
        result = build_prompt([1, 2])
        self.assertIsNotNone(result)
        self.assertIn("1", result)



class TestApplyCorrections(unittest.TestCase):
    """#33 A1-A4:确定性替换(re.sub 单趟,stdout 无依赖)。"""

    def test_chinese_key_substring(self):
        self.assertEqual(terms.apply_corrections("我看一下批诏的状态", {"批诏": "pjob"}),
                         "我看一下pjob的状态")

    def test_missing_or_none_corrections_identity(self):
        self.assertEqual(terms.apply_corrections("abc", None), "abc")
        self.assertEqual(terms.apply_corrections("abc", {}), "abc")
        self.assertEqual(terms.apply_corrections("", {"a": "b"}), "")

    def test_ascii_word_case_insensitive_no_substring_damage(self):
        out = terms.apply_corrections("跑一下SQL和sqlite查询", {"sql": "skill"})
        self.assertEqual(out, "跑一下skill和sqlite查询")

    def test_longest_key_first(self):
        out = terms.apply_corrections("GitHub issue", {"GitHub": "GH", "GitHub issue": "GI"})
        self.assertEqual(out, "GI")

    def test_no_chaining(self):  # A3b:替换结果不被另一键二次命中
        out = terms.apply_corrections("a b", {"a": "b", "b": "c"})
        self.assertEqual(out, "b c")

    def test_empty_value_deletes(self):
        self.assertEqual(terms.apply_corrections("x字幕by索兰娅y", {"字幕by索兰娅": ""}), "xy")

    def test_ascii_with_punct_matches_literal(self):
        self.assertEqual(terms.apply_corrections("写c++代码", {"c++": "C++"}), "写C++代码")

    def test_casefold_conflict_last_wins(self):
        out = terms.apply_corrections("SQL", {"sql": "a", "SQL": "b"})
        self.assertEqual(out, "b")

    def test_invalid_entries_skipped_with_warning(self):
        with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            out = terms.apply_corrections("ok", {"": "x", 1: "y", "k": 2})
        self.assertEqual(out, "ok")
        self.assertIn("corrections", err.getvalue())

    def test_compound_keys_literal_and_case_insensitive(self):  # #53 A1
        # ASCII+space and ASCII+CJK keys are bare literals (no word boundary),
        # matched case-insensitively, longest key first.
        self.assertEqual(
            terms.apply_corrections("走cloud code的流程", {"Cloud Code": "Claude Code"}),
            "走Claude Code的流程")
        self.assertEqual(
            terms.apply_corrections("创建github艺术",
                                    {"GitHub艺术": "GitHub issue", "github": "GitHub"}),
            "创建GitHub issue")

    def test_cjk_bare_key_has_no_boundary(self):  # #53 A1 guarantee boundary
        # Bare CJK keys are literal substrings: 艺术家 -> issue家. Pinned on
        # purpose so adding a boundary guard later is a conscious change.
        self.assertEqual(terms.apply_corrections("艺术家", {"艺术": "issue"}), "issue家")


class TestTokenBudget(unittest.TestCase):
    """#33 A5-A6:词粒度预算截断(fake counter,不依赖 tokenizer)。"""

    WORDS = [f"词{i}" for i in range(60)]

    def test_budget_keeps_all_when_fits(self):
        p = terms.build_prompt(self.WORDS[:10], token_count=lambda s: 100)
        for w in self.WORDS[:10]:
            self.assertIn(w, p)

    def test_budget_stops_at_word_boundary(self):
        calls = {"n": 0}

        def fake(s):
            calls["n"] += 1
            return 150 if calls["n"] <= 12 else 999

        p = terms.build_prompt(self.WORDS, token_count=fake)
        kept = [w for w in self.WORDS if w in p]
        self.assertEqual(len(kept), 12)
        self.assertEqual(kept, self.WORDS[:12])

    def test_min_one_term_even_if_over_budget(self):
        p = terms.build_prompt(["超长词"], token_count=lambda s: 9999)
        self.assertIn("超长词", p)

    def test_empty_terms_still_none(self):
        self.assertIsNone(terms.build_prompt([], token_count=lambda s: 5))


class TestEstimateTokens(unittest.TestCase):
    def test_empty_string_is_base_cost(self):
        self.assertEqual(terms.estimate_tokens(""), terms.EST_BASE)

    def test_cjk_costs_more_than_ascii(self):
        self.assertGreater(terms.estimate_tokens("终端"),
                           terms.estimate_tokens("ok"))

    def test_never_underestimates_real_counts(self):
        # 冻结 fixture：文本 -> 真实 whisper tokenizer 计数（2026-12-05 实测，small-int8-ov 的 tokenizer.json）
        FIXTURE = [
            ("这个中端很慢,命令组色了", 17),
            ("我现在需要给DTH加一个新的快捷键", 18),
            ("你临时做一个zima的pi-job看一下去跑一个结论出来", 23),
            ("帮我看一下这个模型的providor", 15),
            ("下一步要怎么做?你看一下我使用GitHub e-shot driver的工作流", 25),
        ]
        for text, actual in FIXTURE:
            est = terms.estimate_tokens(text)
            self.assertGreaterEqual(est, actual, msg=text)
            self.assertLessEqual(est / actual, 4.0, msg=text)


class TestProbeCache(unittest.TestCase):
    """#33 A6:探测结果进程内缓存(含失败),二次调用不重探。"""

    def test_probe_cached_including_failure(self):
        calls = {"n": 0}

        def fake_probe():
            calls["n"] += 1
            return None

        fresh = {"probed": False, "counter": None, "warned": False}
        with _mock.patch.object(terms, "_TOKENIZER_STATE", fresh), \
                _mock.patch.object(terms, "_probe_counter", fake_probe):
            self.assertIsNone(terms._token_count("x"))
            self.assertIsNone(terms._token_count("y"))
        self.assertEqual(calls["n"], 1)


class TestLoadTermsCorrections(unittest.TestCase):
    """#33 A7:corrections 键解析(缺失 -> {},合法 -> 原样)。"""

    def test_missing_key_defaults_to_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"terms": ["a"]}')
            cfg = terms.load_terms(p)
        self.assertEqual(cfg["corrections"], {})

    def test_corrections_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"corrections": {"sql": "skill"}}')
            cfg = terms.load_terms(p)
        self.assertEqual(cfg["corrections"], {"sql": "skill"})



def _fresh_state():
    return {"probed": False, "counter": None, "warned": False,
            "reason": "", "path": None, "engine": "", "model": ""}


def _probe_available():
    """venv-only:任一探测路径命中 tokenizer.json 且 tokenizers 可导入。"""
    try:
        with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
            return terms._probe_counter() is not None
    except Exception:
        return False


@unittest.skipUnless(_probe_available(), "no tokenizer.json reachable via probe paths")
class TestRealTokenizer(unittest.TestCase):
    """#33 A10:真实 tokenizer 计数(system python 下无 tokenizers -> skip)。"""

    # 复刻 2026-10-21 实测现役词表构成(30 词,~147 token)
    FIXTURE = ["zima", "jfox", "Claude", "Claude Code", "Kimi", "DeepSeek",
               "GitHub", "GitHub issue", "issue", "Boktionary", "Wiktionary",
               "vocabo", "pjob", "pi-coding-agent", "pi", "pi-agent board",
               "nvim", "skill", "spec", "review", "session", "智谱", "飞书",
               "永久笔记", "根因", "待确认项", "clear report", "workflow",
               "闪屏", "OpenVINO"]

    def test_real_fixture_within_budget_no_truncation(self):
        with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
            p = terms.build_prompt(self.FIXTURE)
            n = terms._token_count(p)
        for w in self.FIXTURE:
            self.assertIn(w, p)
        self.assertGreater(n, 100)                  # 区间合理性,不逐字对齐 og.Tokenizer
        self.assertLessEqual(n, terms.MAX_PROMPT_TOKENS)

    def test_real_60_cjk_words_truncated(self):
        words = [f"词汇编号{i:02d}" for i in range(60)]
        with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
            with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                p = terms.build_prompt(words)
            n = terms._token_count(p)
        kept = [w for w in words if w in p]
        self.assertLess(len(kept), 60)
        self.assertGreater(len(kept), 0)
        self.assertEqual(kept, words[:len(kept)])   # 词边界 + 保持顺序
        self.assertLessEqual(n, terms.MAX_PROMPT_TOKENS)
        self.assertIn("token budget", err.getvalue())



class TestCorrectionsWiring(unittest.TestCase):
    """#33 A9: voice-ptt 静态接线(GTK 依赖,不做端到端;功能接线由 test_engine 覆盖)。"""

    def test_voice_ptt_uses_corrections_and_raw_final_archive(self):
        root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root, "voice-ptt.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("apply_corrections_counted(", src)
        self.assertIn("archive_recording(wav, raw_text, final_text)", src)

    def test_voice_ptt_uses_transcribe_guarded(self):  # #53 D7 / A3
        root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root, "voice-ptt.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("from transcribe_guard import transcribe_guarded", src)
        self.assertIn("transcribe_guarded(", src)
        for kw in ("prompt=prompt", "extra_kw=extra_kw", "terms=terms_list", "log="):
            self.assertIn(kw, src)
        # #59: the guard still needs the term list itself, and that list is now effective_terms(cfg)
        self.assertIn("terms_list = effective_terms(cfg)", src)
        self.assertNotIn('terms_list = cfg.get("terms", [])', src)
        for name in ("transcribe_once.py", "transcribe_worker.py"):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                other = f.read()
            self.assertIn("terms_list = effective_terms(cfg)", other, name)
            self.assertNotIn('terms_list = cfg.get("terms", [])', other, name)




class TestReviewHardening(unittest.TestCase):
    """CR nits #5/#6: boundary, warn-once, worker log string, probe path resolution."""

    def test_boundary_200_inclusive(self):
        # fake counter that reports exactly 200 for any prompt -> all kept (<=)
        p = terms.build_prompt(["甲", "乙"], token_count=lambda s: terms.MAX_PROMPT_TOKENS)
        self.assertIn("甲", p); self.assertIn("乙", p)

    def test_warn_once_on_fallback(self):
        import io as _io
        state = {"probed": True, "counter": None, "warned": False}
        with _mock.patch.object(terms, "_TOKENIZER_STATE", state):
            with _mock.patch("sys.stderr", new_callable=_io.StringIO) as err:
                terms.build_prompt(["a"], token_count=None)
                terms.build_prompt(["b"], token_count=None)
        self.assertEqual(err.getvalue().count("tokenizer unavailable"), 1)

    def test_truncation_log_line(self):
        import io as _io
        calls = {"n": 0}
        def fake(s):
            calls["n"] += 1
            return 100 if calls["n"] <= 3 else 999
        with _mock.patch("sys.stderr", new_callable=_io.StringIO) as err:
            terms.build_prompt(["w%d" % i for i in range(10)], token_count=fake)
        self.assertIn("terms: kept", err.getvalue())

    def test_worker_log_string(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "transcribe_worker.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("corrections: {n_fixed} replaced", src)

    def test_probe_path_resolution(self):
        import sys as _sys, types
        import engine as real_engine
        fake_engine = types.ModuleType("engine")
        fake_engine.ENV_MODEL = "VOICE_INPUT_MODEL"
        fake_engine.engine_name = lambda env: env.get("VOICE_INPUT_ENGINE", "cuda")
        fake_engine.default_model = lambda name: "small-int8-ov" if name == "npu" else "large-v3"
        fake_engine.configured_model = real_engine.configured_model
        fake_engine.ov_snapshots_base = lambda m: f"/fake/ov/{m}"
        fake_engine.snapshots_base = lambda m: f"/fake/ct2/{m}"
        fake_tokenizers = types.ModuleType("tokenizers")
        loaded = []
        class _Tok:
            @staticmethod
            def from_file(path):
                loaded.append(path)
                return types.SimpleNamespace(
                    encode=lambda t: types.SimpleNamespace(ids=[0] * 5))
        fake_tokenizers.Tokenizer = _Tok
        candidate_calls = []
        def fake_candidates(bases, hub_root):
            candidate_calls.append((bases, hub_root))
            return [os.path.join(bases[0], "rev1", "tokenizer.json")] if bases and bases[0] else []
        mods = {"engine": fake_engine, "tokenizers": fake_tokenizers}
        statuses = []
        def probe(env):
            state = _fresh_state()
            with _mock.patch.dict(_sys.modules, mods), \
                 _mock.patch.object(terms, "tokenizer_candidates", fake_candidates), \
                 _mock.patch.object(terms, "_TOKENIZER_STATE", state), \
                 _mock.patch.dict(os.environ, env, clear=False):
                if "VOICE_INPUT_MODEL" not in env:
                    os.environ.pop("VOICE_INPUT_MODEL", None)
                c = terms._probe_counter()
                statuses.append(terms.probe_status())
                return c
        counter = probe({"VOICE_INPUT_ENGINE": "cuda"})
        self.assertIsNotNone(counter)
        self.assertEqual(counter("x"), 5)          # 返回可用的 counter
        # from_file 被调用一次,且打在首个候选上
        self.assertEqual(loaded, ["/fake/ct2/large-v3/rev1/tokenizer.json"])
        # 候选经 tokenizer_candidates 获得:配置模型 base 优先;
        # hub_root = dirnamex2(base)(真实 base 是 .../models--X/snapshots,上两级即 hub 根)
        self.assertEqual(candidate_calls[0], (["/fake/ct2/large-v3"], "/fake"))
        probe({"VOICE_INPUT_ENGINE": "cuda", "VOICE_INPUT_MODEL": "small"})
        self.assertEqual(candidate_calls[1][0], ["/fake/ct2/small"])
        probe({"VOICE_INPUT_ENGINE": "npu"})
        self.assertEqual(candidate_calls[2][0], ["/fake/ov/small-int8-ov"])
        # Whitespace-only VOICE_INPUT_MODEL falls back to the engine default
        probe({"VOICE_INPUT_ENGINE": "cuda", "VOICE_INPUT_MODEL": " \t"})
        self.assertEqual(candidate_calls[3][0], ["/fake/ct2/large-v3"])
        self.assertEqual(statuses[3]["model"], "large-v3")
        probe({"VOICE_INPUT_ENGINE": "npu", "VOICE_INPUT_MODEL": " \t"})
        self.assertEqual(candidate_calls[4][0], ["/fake/ov/small-int8-ov"])
        self.assertEqual(statuses[4]["model"], "small-int8-ov")


class TestPromptEcho(unittest.TestCase):
    """#43 A6: hotword prompt-echo detection (pure text, no audio)."""

    TERMS = ["Zima", "DeepSeek", "GitHub", "Kimi"]

    def test_loop_of_nineteen(self):
        text = "、".join(self.TERMS * 19)
        self.assertTrue(terms.looks_like_prompt_echo(text, self.TERMS))

    def test_genuine_enumeration_once(self):
        self.assertFalse(terms.looks_like_prompt_echo(
            "Zima、DeepSeek、GitHub、Kimi", self.TERMS))

    def test_normal_sentence_with_hotwords(self):
        self.assertFalse(terms.looks_like_prompt_echo(
            "帮我看一下 GitHub 上那个 issue 的根因，还有 Zima 的 PR", self.TERMS))

    def test_single_term_repeated_twice_is_not_echo(self):
        self.assertFalse(terms.looks_like_prompt_echo(
            "GitHub 上的 GitHub 仓库", self.TERMS))

    def test_single_term_repeated_four_times(self):
        self.assertTrue(terms.looks_like_prompt_echo(
            "GitHub GitHub GitHub GitHub 看一下", self.TERMS))

    def test_two_terms_twice_in_short_text(self):
        self.assertTrue(terms.looks_like_prompt_echo(
            "Zima Kimi Zima Kimi", self.TERMS))

    def test_periodic_sequence(self):
        self.assertTrue(terms.looks_like_prompt_echo(
            "、".join(self.TERMS * 2), self.TERMS))

    def test_ascii_terms_respect_word_boundaries(self):
        # "AI" must not match email/said/detail/again (#43 review P1-1)
        self.assertFalse(terms.looks_like_prompt_echo(
            "我发了 email，said 一句，detail 很长，again", ["AI"]))
        self.assertTrue(terms.looks_like_prompt_echo(
            "AI AI AI AI 又是 AI", ["AI"]))

    def test_long_periodic_sequence_only_rule_c(self):
        # 3 rounds of 4 terms: max count 3 (<4) and len > 60 -> only rule (c) fires
        text = "、".join(self.TERMS * 3) + "，" + "这是一段正常长度的中文补充说明用来超过长度上限"
        self.assertTrue(terms.looks_like_prompt_echo(text, self.TERMS))

    def test_hotword_dominated(self):
        self.assertTrue(terms.hotword_dominated("、".join(self.TERMS * 19), self.TERMS))
        self.assertFalse(terms.hotword_dominated(
            "DeepSeek 的 API 多少钱，DeepSeek 和 Kimi 比怎么样，"
            "DeepSeek 的模型多大，DeepSeek 上下文多长", self.TERMS))

    def test_empty_inputs(self):
        self.assertFalse(terms.looks_like_prompt_echo("", self.TERMS))
        self.assertFalse(terms.looks_like_prompt_echo("Zima Zima Zima Zima", []))
        self.assertFalse(terms.looks_like_prompt_echo("随便说点什么", self.TERMS))


class TestProbeFailover(unittest.TestCase):
    def _install(self, from_file):
        import types
        import engine as real_engine
        fake_engine = types.ModuleType("engine")
        fake_engine.ENV_MODEL = "VOICE_INPUT_MODEL"
        fake_engine.engine_name = lambda env: "npu"
        fake_engine.default_model = lambda name: "small-int8-ov"
        fake_engine.configured_model = real_engine.configured_model
        fake_engine.ov_snapshots_base = lambda m: f"/fake/ov/{m}"
        fake_engine.snapshots_base = lambda m: f"/fake/ct2/{m}"
        fake_tok = types.ModuleType("tokenizers")
        fake_tok.Tokenizer = type("Tokenizer", (), {"from_file": staticmethod(from_file)})
        return _mock.patch.dict(sys.modules, {"engine": fake_engine, "tokenizers": fake_tok})

    def test_first_candidate_failure_falls_to_second(self):
        seen = []

        class Tok:
            def encode(self, text):
                return type("R", (), {"ids": [1, 2, 3]})()

        def from_file(path):
            seen.append(path)
            if len(seen) == 1:
                raise ValueError("corrupt")
            return Tok()

        with self._install(from_file):
            with _mock.patch.object(terms, "tokenizer_candidates",
                                    return_value=["/a/tokenizer.json", "/b/tokenizer.json"]):
                with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
                    counter = terms._probe_counter()
                    self.assertIsNotNone(counter)
                    self.assertEqual(counter("x"), 3)
                    self.assertEqual(terms.probe_status()["ok"], True)
        self.assertEqual(len(seen), 2)

    def test_all_candidates_fail_returns_none_with_reason(self):
        def from_file(path):
            raise ValueError("corrupt")

        with self._install(from_file):
            with _mock.patch.object(terms, "tokenizer_candidates",
                                    return_value=["/a/tokenizer.json"]):
                with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
                    self.assertIsNone(terms._probe_counter())
                    st = terms.probe_status()
        self.assertFalse(st["ok"])
        self.assertIn("corrupt", st["reason"])

    def test_no_candidates_records_hub_reason(self):
        with self._install(lambda p: None):
            with _mock.patch.object(terms, "tokenizer_candidates", return_value=[]):
                with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
                    terms._probe_counter()
                    st = terms.probe_status()
        self.assertFalse(st["ok"])
        self.assertIn("tokenizer.json", st["reason"])

    def test_fail_probe_clears_outcome_fields(self):
        with _mock.patch.object(terms, "_TOKENIZER_STATE", dict(
                terms._TOKENIZER_STATE, probed=False, counter=None, path="/x/tokenizer.json",
                engine="npu", model="small-int8-ov")):
            terms._fail_probe("boom")
            st = terms.probe_status()
        self.assertFalse(st["ok"])
        self.assertIsNone(st["path"])
        self.assertEqual(st["engine"], "")
        self.assertEqual(st["model"], "")

    def test_probe_status_triggers_probe_when_unprobed(self):
        state = _fresh_state()
        state["counter"] = lambda t: 1     # 预置可用 counter,probed=False
        with _mock.patch.object(terms, "_TOKENIZER_STATE", state):
            st = terms.probe_status()
        self.assertTrue(st["ok"])
        self.assertTrue(state["probed"])


class TestTokenizerCandidates(unittest.TestCase):
    def _mk(self, root, rel):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
        return os.path.abspath(p)

    def test_configured_base_first_then_sorted_hub(self):
        with tempfile.TemporaryDirectory() as d:
            hub = os.path.join(d, "hub")
            configured = os.path.join(hub, "models--Systran--faster-whisper-small", "snapshots")
            mine = self._mk(configured, "aaa/tokenizer.json")
            other_b = self._mk(hub, "models--OpenVINO--whisper-small/snapshots/zzz/tokenizer.json")
            other_a = self._mk(hub, "models--Systran--faster-whisper-large-v3/snapshots/yyy/tokenizer.json")
            got = terms.tokenizer_candidates([configured], hub)
            self.assertEqual(got[0], mine)                 # 配置模型优先
            self.assertEqual(got[1:], sorted([other_a, other_b]))  # 其余按 sorted

    def test_dedup_keeps_first(self):
        with tempfile.TemporaryDirectory() as d:
            hub = os.path.join(d, "hub")
            configured = os.path.join(hub, "models--Systran--faster-whisper-small", "snapshots")
            mine = self._mk(configured, "aaa/tokenizer.json")
            got = terms.tokenizer_candidates([configured, configured], hub)
            self.assertEqual(got, [mine])

    def test_missing_dirs_return_empty(self):
        self.assertEqual(terms.tokenizer_candidates(["/nope"], "/nope-too"), [])


class TestDocsAndConstants(unittest.TestCase):
    REPO = os.path.dirname(os.path.abspath(__file__))

    def _read(self, name):
        with open(os.path.join(self.REPO, name), encoding="utf-8") as f:
            return f.read()

    def test_no_legacy_cap_constant(self):
        for name in ("terms.py", "README.md", "README.zh-CN.md"):
            self.assertNotIn("FALLBACK_TERM_CAP", self._read(name), msg=name)
            self.assertNotIn("terms[:30]", self._read(name), msg=name)

    def test_readme_testing_command_lists_manage_terms(self):
        for name in ("README.md", "README.zh-CN.md"):
            self.assertIn("test_manage_terms", self._read(name), msg=name)


class TestMergePool(unittest.TestCase):
    """#59 A1: pinned_terms_of / merge_pool are pure, order-preserving, never raise."""

    def test_pinned_first_then_terms_casefold_dedup(self):
        cfg = {"pinned_terms": ["Zima", "jfox"], "terms": ["zima", "Claude", "JFOX", "Claude Code"]}
        self.assertEqual(terms.merge_pool(cfg), ["Zima", "jfox", "Claude", "Claude Code"])

    def test_pinned_non_list_or_missing_is_empty(self):
        self.assertEqual(terms.pinned_terms_of({"pinned_terms": "zima"}), [])
        self.assertEqual(terms.pinned_terms_of({}), [])
        self.assertEqual(terms.merge_pool({"terms": ["a", "A"]}), ["a"])

    def test_non_str_and_blank_elements_are_dropped(self):
        cfg = {"pinned_terms": ["  ", None, 3], "terms": [" x ", "", "y"]}
        self.assertEqual(terms.pinned_terms_of(cfg), ["3"])
        self.assertEqual(terms.merge_pool(cfg), ["3", "x", "y"])

    def test_non_dict_cfg_gives_empty(self):
        self.assertEqual(terms.merge_pool(None), [])
        self.assertEqual(terms.merge_pool(["zima"]), [])

    def test_load_terms_defaults_pinned_terms(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"terms": ["a"]}')
            cfg = terms.load_terms(p)
        self.assertEqual(cfg["pinned_terms"], [])


class TestLoadActiveTerms(unittest.TestCase):
    """#59 A2: valid -> list; seven invalid shapes -> None; warn once per process; never raises."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="vi-active-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        terms._ACTIVE_TERMS_STATE["warned"] = False
        self.addCleanup(terms._ACTIVE_TERMS_STATE.__setitem__, "warned", False)

    def _write(self, content, binary=False):
        p = os.path.join(self._tmp, "active-terms.json")
        with open(p, "wb" if binary else "w", encoding=None if binary else "utf-8") as f:
            f.write(content)
        return p

    def _valid(self):
        return json.dumps({"version": 1, "terms": ["zima", "JFOX", "jfox ", "jfox"]})

    def test_valid_returns_stripped_deduped_list(self):
        self.assertEqual(terms.load_active_terms(self._write(self._valid())), ["zima", "JFOX"])

    def test_missing_file_is_silent_none(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(terms.load_active_terms(os.path.join(self._tmp, "nope.json")))
        self.assertEqual(err.getvalue(), "")

    def test_invalid_shapes_return_none(self):
        bad = ["{ not json", "[1, 2]", json.dumps({"version": 2, "terms": ["a"]}),
               json.dumps({"terms": ["a"]}), json.dumps({"version": 1, "terms": []}),
               json.dumps({"version": 1, "terms": ["  "]}), json.dumps({"version": 1, "terms": "a"}),
               json.dumps({"version": 1, "terms": ["a", 3]})]
        for content in bad:
            with self.subTest(content=content):
                # warn-once is per process; reset so each shape is checked for its own warning line
                terms._ACTIVE_TERMS_STATE["warned"] = False
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertIsNone(terms.load_active_terms(self._write(content)))
                self.assertIn("active-terms.json invalid", err.getvalue())

    def test_non_utf8_returns_none(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(terms.load_active_terms(self._write(b"\xff\xfe{", binary=True)))
        self.assertIn("active-terms.json invalid", err.getvalue())

    def test_warns_once_per_process(self):
        p = self._write("{ not json")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            terms.load_active_terms(p)
            terms.load_active_terms(p)
        self.assertEqual(err.getvalue().count("active-terms.json invalid"), 1)

    def test_default_path_is_module_attribute_read_at_call_time(self):
        p = self._write(self._valid())
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", p):
            self.assertEqual(terms.load_active_terms(), ["zima", "JFOX"])

    def test_empty_string_path_is_not_default(self):
        # explicit "" is a path, not "no path": must not fall back to the default file
        p = self._write(self._valid())
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", p):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertIsNone(terms.load_active_terms(""))
        self.assertEqual(err.getvalue(), "")


class TestEffectiveTerms(unittest.TestCase):
    """#59 A3: active words (still in pool) first, rest of pool appended; fallbacks never raise."""

    def setUp(self):
        terms._ACTIVE_TERMS_STATE["warned"] = False
        self.addCleanup(terms._ACTIVE_TERMS_STATE.__setitem__, "warned", False)
        self.cfg = {"terms": ["a", "b", "c", "d"], "pinned_terms": [], "hotwords": None, "corrections": {}}

    def test_active_order_then_rest_of_pool(self):
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: ["c", "a"]),
                         ["c", "a", "b", "d"])

    def test_pinned_lifted_at_read_time(self):
        self.cfg["pinned_terms"] = ["d"]
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: ["c", "a"]),
                         ["d", "c", "a", "b"])

    def test_stale_active_word_is_dropped_and_rest_appended(self):  # Review Focus 1
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: ["gone", "D"]),
                         ["D", "a", "b", "c"])

    def test_none_active_gives_pool_with_pinned_first(self):
        self.cfg["pinned_terms"] = ["d"]
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: None), ["d", "a", "b", "c"])

    def test_loader_exception_degrades_to_terms_list(self):
        def boom():
            raise RuntimeError("x")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(terms.effective_terms(self.cfg, active_loader=boom), ["a", "b", "c", "d"])
        self.assertIn("effective_terms failed", err.getvalue())

    def test_degraded_terms_json_with_active_file_gives_no_prompt(self):  # Review Focus 5
        with contextlib.redirect_stderr(io.StringIO()):
            degraded = terms.load_terms("/nonexistent/path/terms.json")
        self.assertEqual(terms.effective_terms(degraded, active_loader=lambda: ["zima"]), [])

    def test_invalid_file_warns_once_via_default_loader(self):
        tmp = tempfile.mkdtemp(prefix="vi-eff-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        p = os.path.join(tmp, "active-terms.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{ broken")
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", p):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                first = terms.effective_terms(self.cfg)
                second = terms.effective_terms(self.cfg)
        self.assertEqual(first, ["a", "b", "c", "d"])
        self.assertEqual(second, first)
        self.assertEqual(err.getvalue().count("active-terms.json invalid"), 1)


if __name__ == "__main__":
    unittest.main()
