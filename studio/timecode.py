"""Chinese and Arabic numerals in natural-language time references."""
import re

CN = "零一二三四五六七八九"
NUM = r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百]+)"


def number(value):
    value = str(value).replace("两", "二")
    if re.fullmatch(r"\d+(\.\d+)?", value):
        return float(value)
    total = digit = 0
    for c in value:
        if c in CN:
            digit = CN.index(c)
        elif c in "十百":
            total += (digit or 1) * (10 if c == "十" else 100)
            digit = 0
    return total + digit
