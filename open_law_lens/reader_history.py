"""Window-local reader history. No widget, cache or worker ownership."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Generic, TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from .prior_briefs import PriorBrief
    from .fact_patterns import FactPatternDocument


@dataclass(frozen=True, slots=True)
class Position:
    offset: int = 0
    displacement: int = 0


@dataclass(frozen=True, slots=True)
class Enactment:
    data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SavedAnswer:
    answer: dict[str, Any]
    entry: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Brief:
    brief: PriorBrief
    persistent: bool


@dataclass(frozen=True, slots=True)
class CurrentDocument:
    case_name: str
    title: str
    content: str | FactPatternDocument


Key = tuple[str, str]
T = TypeVar('T')


@dataclass(slots=True, eq=False)
class Visit(Generic[T]):
    key: Key
    display: T
    position: Position = Position()


class ReaderHistory(Generic[T]):
    """The cursor moves only on commit. A displaced cursor is a gap *after*
    the last successful visit; a traversal instead steps from its latest target.
    """

    def __init__(self) -> None:
        self.visits: list[Visit[T]] = []
        self.cursor = -1
        self.pending: Visit[T] | None = None
        self.displaced = False
        self.token = 0
        self._gap = False

    @property
    def current(self) -> Visit[T] | None:
        return self.visits[self.cursor] if self.cursor >= 0 else None

    def capture(self, position: Position) -> None:
        if not self.displaced and self.current is not None:
            self.current.position = position

    def begin(self) -> None:
        self.token += 1
        self.pending = None
        self.displaced = True

    def target(self, step: int) -> Visit[T] | None:
        if self.pending is not None:
            index = self.visits.index(self.pending) + step
        elif self.displaced and step == -1:
            index = self.cursor
        else:
            index = self.cursor + step
        return self.visits[index] if 0 <= index < len(self.visits) else None

    def traverse(self, step: int) -> Visit[T] | None:
        visit = self.target(step)
        if visit is not None:
            self.begin()
            self.pending = visit
        return visit

    def commit(self, key: Key, display: T, token: int) -> bool:
        if token != self.token or not key[1]:
            return False
        if self.pending is not None:
            if self.pending.key != key:
                return False
            self.cursor = self.visits.index(self.pending)
            self.pending = None
        elif self.current is not None and self.current.key == key and not self._gap:
            self.current.display = display
        else:
            del self.visits[self.cursor + 1:]
            self.visits.append(Visit(key, display))
            del self.visits[:-50]
            self.cursor = len(self.visits) - 1
        self._gap = self.displaced = False
        return True

    def prune(self, remove: Callable[[Key], bool]) -> None:
        kept = [visit for visit in self.visits if not remove(visit.key)]
        if self.pending is not None and self.pending not in kept:
            self.begin()
        if self.current is not None and self.current not in kept:
            self._gap = self.displaced = True
        self.cursor = sum(v in kept for v in self.visits[:self.cursor + 1]) - 1
        self.visits = kept

    def reset(self) -> None:
        self.begin()
        self.visits.clear()
        self.cursor = -1
        self._gap = self.displaced = False
