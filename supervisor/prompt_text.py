"""Encode page text inside blocks sent to an instance."""
import json
import re


def one_line(value):
    return json.dumps(value, ensure_ascii=False).translate(
        str.maketrans({ch: f"\\u{ord(ch):04x}" for ch in "\x85\u2028\u2029"}))


def fenced(text):
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    return f"{fence}\n{text}\n{fence}"
