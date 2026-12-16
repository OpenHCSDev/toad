from functools import lru_cache
from typing import Sequence
import re


from toad.client.fuzzy import FuzzySearch


class PathFuzzySearch(FuzzySearch):
    @classmethod
    @lru_cache(maxsize=1024)
    def get_first_letters(cls, candidate: str) -> frozenset[int]:
        return frozenset(
            {
                0,
                *[match.start() + 1 for match in re.finditer(r"/", candidate)],
            }
        )

    def score(self, candidate: str, positions: Sequence[int]) -> float:
        score = super().score(candidate, positions)
        if positions[0] > candidate.rfind("/"):
            score *= 2
        return score
