"""Small BM25 baseline for retrieval experiments; no production policy change."""
import math
import re
from collections import Counter


def tokens(text: str) -> list[str]:
    result = re.findall(r"[a-z0-9_]+(?:[.:-][a-z0-9_]+)*", text.casefold())
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        result.extend(run[index:index + 2] for index in range(max(1, len(run) - 1)))
    return result


class BM25:
    def __init__(self, chunks: list[str]):
        self.documents = [Counter(tokens(chunk)) for chunk in chunks]
        self.lengths = [sum(document.values()) for document in self.documents]
        self.avg_length = sum(self.lengths) / max(1, len(chunks))
        self.df = Counter(token for document in self.documents for token in document)

    def search(self, query, top_k=10):
        query_tokens = set(tokens(query))
        scores = []
        n = len(self.documents)
        for index, (document, length) in enumerate(zip(self.documents, self.lengths)):
            score = 0.0
            for token in query_tokens:
                frequency = document.get(token, 0)
                if not frequency:
                    continue
                inverse = math.log(1 + (n - self.df[token] + 0.5) / (self.df[token] + 0.5))
                score += inverse * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / max(1, self.avg_length)))
            if score > 0:
                scores.append((index, score))
        return sorted(scores, key=lambda item: (-item[1], item[0]))[:top_k]


def rrf(*rankings, top_k=10):
    scores = Counter()
    for ranking in rankings:
        for rank, item in enumerate(dict.fromkeys(ranking), 1):
            scores[item] += 1 / (60 + rank)
    return sorted(scores, key=lambda item: (-scores[item], item))[:top_k]
