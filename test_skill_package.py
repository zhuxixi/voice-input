"""Static contract tests for the pi skills package shipped in this repo.

Guards the package manifest (A1), skills/voice-input-terms/SKILL.md frontmatter
(A5), its consistency with the code (A3), script-path reachability without
the legacy ~/.agents/skills location (A4), and README sync (A6). Standard
library only; reads static files, never starts pi or runs contrib/manage_terms.py.

Spec: docs/superpowers/specs/2026-12-06-skill-as-pi-package-design.md
"""
import json
import os
import re
import unittest

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
SKILLS_ROOT = os.path.join(REPO_ROOT, "skills")
SKILL_DIR = os.path.join(SKILLS_ROOT, "voice-input-terms")
SKILL_MD = os.path.join(SKILL_DIR, "SKILL.md")
MANIFEST = os.path.join(REPO_ROOT, "package.json")
READMES = (os.path.join(REPO_ROOT, "README.md"), os.path.join(REPO_ROOT, "README.zh-CN.md"))
STALE_PHRASES = ("30 词上限", "max_terms", "beyond 30")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _frontmatter(text):
    """Return the block between the first two '---' lines ('' if absent).

    Minimal line-based scan on purpose: only 'name' and 'description' are
    inspected later, so no YAML parser is pulled in.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            return "\n".join(lines[1:end])
    return ""


class TestPackageManifest(unittest.TestCase):
    def test_manifest_is_valid_json(self):
        with open(MANIFEST, encoding="utf-8") as f:
            data = json.load(f)
        self.assertIsInstance(data, dict)

    def test_pi_skills_dirs_exist(self):
        with open(MANIFEST, encoding="utf-8") as f:
            data = json.load(f)
        skills = data.get("pi", {}).get("skills")
        self.assertIsInstance(skills, list)
        self.assertTrue(skills, "pi.skills must not be empty")
        for entry in skills:
            self.assertIsInstance(entry, str)
            self.assertTrue(os.path.isdir(os.path.join(REPO_ROOT, entry)), entry)


class TestReadmeSync(unittest.TestCase):
    def test_readmes_list_test_module_and_count(self):
        for path in READMES:
            text = _read(path)
            self.assertIn("test_skill_package", text, path)
            self.assertRegex(text, r"15 modules|15 个模块", path)


class TestSkillMarkdown(unittest.TestCase):
    def test_frontmatter_has_name_and_description(self):
        fm = _frontmatter(_read(SKILL_MD))
        self.assertTrue(fm, "SKILL.md has no '---' frontmatter block")
        # Optional YAML quotes around the name are valid for pi; accept them.
        self.assertRegex(fm, r"""(?m)^name:[ \t]*["']?voice-input-terms["']?[ \t]*$""")
        m = re.search(r"(?m)^description:[ \t]*(.*)$", fm)
        self.assertIsNotNone(m, "frontmatter has no 'description'")
        value = m.group(1).strip()
        if value in ("|", "|-", "|+", ">", ">-", ">+"):
            self.assertTrue(fm[m.end():].strip(), "description block scalar is empty")
        else:
            self.assertTrue(value, "description is empty")

    def test_no_stale_word_cap_phrases(self):
        text = _read(SKILL_MD).lower()
        for stale in STALE_PHRASES:
            self.assertNotIn(stale, text)

    def test_mentions_corrections(self):
        self.assertIn("corrections", _read(SKILL_MD))

    def test_no_legacy_skill_path(self):
        self.assertNotIn("agents/skills/voice-input-terms", _read(SKILL_MD))

    def test_no_machine_absolute_paths(self):
        text = _read(SKILL_MD)
        for prefix in ("/home/", "/Users/", "/root/"):
            self.assertNotIn(prefix, text)

    def test_script_path_resolves(self):
        self.assertIn("../../contrib/manage_terms.py", _read(SKILL_MD))
        script = os.path.normpath(os.path.join(SKILL_DIR, "..", "..", "contrib", "manage_terms.py"))
        self.assertTrue(os.path.isfile(script), script)

    def test_no_bom_or_crlf(self):
        with open(SKILL_MD, "rb") as f:
            raw = f.read()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "SKILL.md starts with a UTF-8 BOM")
        self.assertNotIn(b"\r\n", raw, "SKILL.md contains CRLF line endings")


class TestSkillsTree(unittest.TestCase):
    def test_no_backup_files_under_skills(self):
        self.assertTrue(os.path.isdir(SKILLS_ROOT), SKILLS_ROOT)
        for dirpath, _dirnames, filenames in os.walk(SKILLS_ROOT):
            for name in filenames:
                lowered = name.lower()
                self.assertFalse(
                    lowered.endswith((".bak", ".orig", ".swp")) or ".bak-" in lowered,
                    os.path.join(dirpath, name),
                )


if __name__ == "__main__":
    unittest.main()
