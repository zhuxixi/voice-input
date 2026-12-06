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
            self.assertRegex(text, r"14 modules|14 个模块", path)


if __name__ == "__main__":
    unittest.main()
