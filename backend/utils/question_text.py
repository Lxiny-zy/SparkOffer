"""Question identity for exact repeat checks, never a prefix or a topic match."""


def question_text_key(text: str) -> str:
    return " ".join(text.split()).casefold() if isinstance(text, str) else ""
