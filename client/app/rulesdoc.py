"""모델 파이썬 코드 작성 규칙(client/training/model_code_rules.txt)을 화면에 보여 주기 좋게 나눈다. **표준 라이브러리만 쓴다**(Qt, numpy 가 없어도 시험할 수 있다).

- `split_rules_sections(text)`: `## ` 제목마다 나눈 절 목록. 코드 규칙 탭의 왼쪽 목록과 오른쪽 내용이 된다.
- `rules_example(text)`: 문서의 **완성된 예**(파이썬 코드). [완성된 예 코드 복사] 단추가 쓴다.
"""
EXAMPLE_MARKER = "<!-- test:full-example -->"       # 문서의 완성된 예 바로 앞에 둔 표식 (client/training/test_rules_doc.py 가 이 예를 실제로 돌려 본다)


def strip_markers(text):
    """화면에 보이면 안 되는 표식(HTML 주석)을 뺀다."""
    out, i = [], 0
    while True:
        j = text.find("<!--", i)
        if j < 0:
            out.append(text[i:])
            break
        k = text.find("-->", j)
        if k < 0:
            out.append(text[i:])
            break
        out.append(text[i:j])
        i = k + 3
        if text[i:i + 1] == "\n":
            i += 1
    return "".join(out)


def split_rules_sections(text):
    """규칙 문서를 `## ` 제목마다 나눈다: [{"title": "0. 한눈에 보는 규칙", "body": "## 0. ...\n..."}, ...].
    첫 덩어리(첫 `## ` 앞: 제목과 소개)는 "개요"다. 코드 블록(```) 안의 줄은 제목으로 보지 않는다. 표식(HTML 주석)은 뺀다."""
    text = strip_markers(text)
    sections, title, lines, fenced = [], "개요", [], False

    def flush():
        body = "\n".join(lines).strip("\n")
        if body.strip():
            sections.append({"title": title, "body": body})

    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            flush()
            title, lines = line[3:].strip(), [line]
        else:
            lines.append(line)
    flush()
    return sections


def rules_example(text):
    """규칙 문서의 완성된 예(표식 바로 뒤의 첫 파이썬 코드 블록). 없으면 빈 글."""
    i = text.find(EXAMPLE_MARKER)
    if i < 0:
        return ""
    start = text.find("```python\n", i)
    if start < 0:
        return ""
    start += len("```python\n")
    end = text.find("```", start)
    return text[start:end] if end >= 0 else ""
