"""Small BM25 implementation shared by offline experiments and production RAG."""

import math
import re
from collections import Counter

LEXICAL_TOKENIZER_VERSION = "v2"

_IDENTIFIER_RE = re.compile(
    r"(?<![a-z0-9_])(?:"
    r"-[a-z0-9_]+(?:(?:::|[.:-])[a-z0-9_]+)*"
    r"|@?[a-z_][a-z0-9_]*(?:(?:::|[.:-])[a-z0-9_]+)*(?:\+\+)?"
    r"|\d+(?:(?:::|[.:-])\d+)*"
    r")",
    re.IGNORECASE,
)
_IDENTIFIER_PART_RE = re.compile(r"[a-z0-9_]+", re.IGNORECASE)


def tokens(text: str) -> list[str]:
    """Tokenize prose without losing code identifiers or punctuation-bearing names.

    Keep a whole exact-match token (for example ``-XX:MaxTenuringThreshold``,
    ``std::vector``, ``C++`` or ``@Transactional``) and also its useful parts.
    This lets a query match the exact symbol while retaining reasonable recall
    when a document spells it with surrounding prose or markup.
    """
    folded = text.casefold()
    result: list[str] = []
    for match in _IDENTIFIER_RE.finditer(folded):
        identifier = match.group(0)
        result.append(identifier)
        result.extend(
            part
            for part in _IDENTIFIER_PART_RE.findall(identifier)
            if part != identifier
        )
    for run in re.findall(r"[\u4e00-\u9fff]+", folded):
        result.extend(run[index : index + 2] for index in range(max(1, len(run) - 1)))
    return result


class BM25:
    def __init__(self, chunks: list[str]):
        self.documents = [Counter(tokens(chunk)) for chunk in chunks]
        self.lengths = [sum(document.values()) for document in self.documents]
        self.avg_length = sum(self.lengths) / max(1, len(chunks))
        self.df = Counter(token for document in self.documents for token in document)

    def search(
        self,
        query,
        top_k=10,
        *,
        min_score: float = 0.0,
        excluded_indices: set[int] | frozenset[int] | None = None,
    ):
        if top_k <= 0:
            return []
        query_tokens = set(tokens(query))
        if not query_tokens:
            return []
        scores = []
        n = len(self.documents)
        for index, (document, length) in enumerate(zip(self.documents, self.lengths)):
            if excluded_indices and index in excluded_indices:
                continue
            score = 0.0
            for token in query_tokens:
                frequency = document.get(token, 0)
                if not frequency:
                    continue
                inverse = math.log(
                    1 + (n - self.df[token] + 0.5) / (self.df[token] + 0.5)
                )
                score += (
                    inverse
                    * frequency
                    * 2.2
                    / (
                        frequency
                        + 1.2 * (0.25 + 0.75 * length / max(1, self.avg_length))
                    )
                )
            if score > 0 and score >= min_score:
                scores.append((index, score))
        return sorted(scores, key=lambda item: (-item[1], item[0]))[:top_k]


def rrf(*rankings, top_k=10):
    scores = Counter()
    for ranking in rankings:
        for rank, item in enumerate(dict.fromkeys(ranking), 1):
            scores[item] += 1 / (60 + rank)
    return sorted(scores, key=lambda item: (-scores[item], item))[:top_k]
