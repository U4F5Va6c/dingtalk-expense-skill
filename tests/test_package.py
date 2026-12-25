"""发布包结构检查，不代表 Agent 的实际行为。"""
import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "dingtalk-expense"
LINK = re.compile(r"\[[^\]]*\]\(([^\s)]+)\)")


def local_links(path):
    for link in LINK.findall(path.read_text(encoding="utf-8")):
        target = urlsplit(link)
        if not target.scheme and target.path:
            yield (path.parent / unquote(target.path)).resolve()


class PackageTests(unittest.TestCase):
    def test_entry_metadata(self):
        meta = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[1]
        self.assertRegex(meta, r"(?m)^name: dingtalk-expense$")
        self.assertRegex(meta, r"(?m)^description: .+")

    def test_links_resolve_and_references_are_routed(self):
        for path in ROOT.rglob("*.md"):
            for target in local_links(path):
                with self.subTest(file=path.name, target=target.name):
                    self.assertTrue(target.exists())
                    self.assertTrue(target.is_relative_to(SKILL if path.is_relative_to(SKILL) else ROOT))
        self.assertLessEqual({p.resolve() for p in SKILL.glob("references/*.md")}, set(local_links(SKILL / "SKILL.md")))

    def test_no_personal_data(self):
        # 仓库公开：不能出现机器路径、税号、手机号、钉钉组织或表单 ID
        private = re.compile(r"/Users/\w|/home/\w|(?<![A-Z\d])9[1-3]\d{6}[A-Z\d]{10}(?![A-Z\d])|(?<!\d)1[3-9]\d{9}(?!\d)|ding[0-9a-f]{20}|PROC-[0-9A-F]{8}")
        for path in ROOT.rglob("*"):
            if path.suffix in {".md", ".py", ".yaml", ".yml"} and path != Path(__file__).resolve():
                with self.subTest(file=path.name):
                    self.assertIsNone(private.search(path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
