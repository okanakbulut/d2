from array import array
from collections.abc import Iterable, Iterator
from enum import StrEnum
from typing import Self


class Precision(StrEnum):
    """How a vector column holds each number."""

    #: 32 bits, pgvector's ``VECTOR``.
    FULL = "full"
    #: 16 bits, pgvector's ``HALFVEC``.
    HALF = "half"

    @property
    def sql_type(self) -> str:
        return "HALFVEC" if self is Precision.HALF else "VECTOR"


class Vector:
    """The numbers of a vector column: an embedding, say.

    The column is one of pgvector's (:class:`Precision`), so the server needs that extension. A value is sent, and comes back, as
    the text pgvector reads (``[1,0.5]``), so the driver needs nothing registered. The numbers are held as
    32-bit floats, 4 bytes each, and a column of full precision gives them back unchanged.
    """

    __slots__ = ("_numbers",)

    def __init__(self, numbers: Iterable[float]) -> None:
        self._numbers = array("f", numbers)

    @classmethod
    def parse(cls, text: str) -> Self:
        """The vector pgvector writes as ``text``."""
        return cls(float(n) for n in text.strip("[]").split(",") if n)

    def __iter__(self) -> Iterator[float]:
        return iter(self._numbers)

    def __len__(self) -> int:
        return len(self._numbers)

    def __eq__(self, other: object) -> bool:
        return self._numbers == other._numbers if isinstance(other, Vector) else NotImplemented

    def __hash__(self) -> int:
        return hash(tuple(self._numbers))

    def __str__(self) -> str:
        # Nine digits tell any two 32-bit floats apart.
        return f"[{','.join(f'{n:.9g}' for n in self._numbers)}]"

    def __repr__(self) -> str:
        return f"Vector({self})"
