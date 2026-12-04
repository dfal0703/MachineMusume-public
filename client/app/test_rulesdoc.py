"""client/app/rulesdoc.py (코드 규칙 탭이 쓰는 절 나누기와 예제 추출) 시험. 표준 라이브러리만 쓴다. 실행: python -m unittest discover -s client/app -t ."""
import os
import re
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from client.app.rulesdoc import EXAMPLE_MARKER, rules_example, split_rules_sections, strip_markers  # noqa: E402

DOC = os.path.join(_ROOT, "client", "training", "model_code_rules.txt")


def real_doc():
    with open(DOC, encoding="utf-8") as f:
        return f.read()


class SplitTests(unittest.TestCase):
    def test_제목마다_나누고_첫_덩어리는_개요다(self):
        text = "# 제목\n\n소개\n\n## 0. 첫째\n\n내용 가\n\n## 1. 둘째\n\n내용 나\n"
        s = split_rules_sections(text)
        self.assertEqual([x["title"] for x in s], ["개요", "0. 첫째", "1. 둘째"])
        self.assertTrue(s[0]["body"].startswith("# 제목"))
        self.assertTrue(s[1]["body"].startswith("## 0. 첫째"), "절의 제목 줄도 본문에 들어 있어 화면에 제목으로 그려진다")
        self.assertIn("내용 나", s[2]["body"])
        self.assertNotIn("내용 나", s[1]["body"])

    def test_코드_블록_안의_제목_모양_줄은_나누지_않는다(self):
        text = "## 가\n\n```python\n## 이것은 주석\nx = 1\n```\n\n## 나\n\n끝\n"
        s = split_rules_sections(text)
        self.assertEqual([x["title"] for x in s], ["가", "나"])
        self.assertIn("## 이것은 주석", s[0]["body"])

    def test_세_번째_수준_제목은_나누지_않는다(self):
        s = split_rules_sections("## 가\n\n### 가-1\n\n내용\n")
        self.assertEqual(len(s), 1)
        self.assertIn("### 가-1", s[0]["body"])

    def test_표식은_화면에서_빠진다(self):
        s = split_rules_sections("## 가\n\n<!-- test:full-example -->\n```python\nx = 1\n```\n")
        self.assertNotIn("<!--", s[0]["body"])
        self.assertIn("x = 1", s[0]["body"])

    def test_빈_글과_제목만_있는_글(self):
        self.assertEqual(split_rules_sections(""), [])
        self.assertEqual([x["title"] for x in split_rules_sections("## 하나\n")], ["하나"])

    def test_strip_markers(self):
        self.assertEqual(strip_markers("a<!-- x -->b"), "ab")
        self.assertEqual(strip_markers("a<!-- x -->\nb"), "ab")
        self.assertEqual(strip_markers("a<!-- 닫히지 않음"), "a<!-- 닫히지 않음", "닫히지 않은 주석은 글을 잃지 않게 그대로 둔다")
        self.assertEqual(strip_markers("표식 없음"), "표식 없음")


class RealDocTests(unittest.TestCase):
    def test_실제_문서는_개요와_열두_절이다(self):
        sections = split_rules_sections(real_doc())
        titles = [s["title"] for s in sections]
        self.assertEqual(titles[0], "개요")
        self.assertEqual(len(sections), 13, titles)           # 개요 + 0절부터 11절
        for n, title in enumerate(titles[1:]):
            self.assertTrue(title.startswith(f"{n}. "), f"{n}번째 절의 이름이 번호로 시작하지 않는다: {title!r}")
        self.assertIn("한눈에 보는 규칙", titles[1])
        self.assertIn("완성된 예", titles[11])                      # 10절

    def test_모든_절에_내용이_있고_표식이_없다(self):
        for s in split_rules_sections(real_doc()):
            self.assertGreater(len(s["body"]), 60, s["title"])
            self.assertNotIn("<!--", s["body"])

    def test_절을_이으면_원문과_같다(self):
        """나누면서 글을 잃지 않는다 (표식만 빠진다)."""
        joined = "\n".join(s["body"] for s in split_rules_sections(real_doc()))
        original = re.sub(r"\n{2,}", "\n", strip_markers(real_doc()).strip())
        self.assertEqual(re.sub(r"\n{2,}", "\n", joined.strip()), original)


class ExampleTests(unittest.TestCase):
    def test_표식_뒤의_첫_파이썬_블록을_꺼낸다(self):
        text = "앞\n```python\nno = 1\n```\n" + EXAMPLE_MARKER + "\n```python\nprint('예')\nx = 2\n```\n뒤\n```python\nlater = 3\n```\n"
        self.assertEqual(rules_example(text), "print('예')\nx = 2\n")

    def test_표식이_없거나_블록이_없으면_빈_글(self):
        self.assertEqual(rules_example("```python\nx\n```"), "")
        self.assertEqual(rules_example(EXAMPLE_MARKER + "\n글뿐"), "")
        self.assertEqual(rules_example(EXAMPLE_MARKER + "\n```python\n닫히지 않음"), "")
        self.assertEqual(rules_example(""), "")

    def test_실제_문서의_예는_완성된_학습_코드다(self):
        code = rules_example(real_doc())
        for needle in ("TrainingGround", "bundle.pack_mlp", "store.save_bundle", "prepare_uploads", "EPISODES ="):
            self.assertIn(needle, code)
        compile(code, "예", "exec")                  # 문법이 맞다 (실제로 돌려 보는 것은 client/training/test_rules_doc.py)


if __name__ == "__main__":
    unittest.main()
