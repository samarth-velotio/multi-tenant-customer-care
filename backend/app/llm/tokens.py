from math import ceil


def estimate_tokens(text: str) -> int:
    """A deliberately high estimate that works for every model, without its tokenizer.

    Models often split digits, punctuation and capitals one by one, so each counts as a token.
    Other languages need more tokens per letter than English. "make smoke" compares this with
    the provider's real counts.
    """
    plain = sum(c.isascii() and (c.islower() or c.isspace()) for c in text)
    singles = sum(c.isascii() for c in text) - plain
    other_bytes = len(text.encode(errors="replace")) - plain - singles
    return singles + ceil(plain / 2.5 + other_bytes / 2)
