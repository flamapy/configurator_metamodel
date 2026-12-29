"""Why some decisions clash, what to change, and why a feature is forced.

The algorithms are the solver-agnostic ones of flamapy-fw. They work on lists of integers, here
the position of each decision, and only ask whether some decisions are consistent, so any
:class:`SolverBackend` can answer.
"""
from typing import Any, Optional

from flamapy.core.reasoning import FastDiag, QuickXPlain
from flamapy.metamodels.configurator_metamodel.solver.backend import SolverBackend

Decisions = dict[str, Any]


class _DecisionChecker:
    """The consistency checker that the algorithms ask, over the decisions of a user."""

    def __init__(self, backend: SolverBackend, decisions: Decisions,
                 background: Optional[Decisions] = None) -> None:
        self._backend = backend
        self._decisions = list(decisions.items())
        self._background = background or {}

    @property
    def positions(self) -> list[int]:
        return list(range(len(self._decisions)))

    def decisions(self, positions: list[int]) -> Decisions:
        return dict(self._decisions[position] for position in sorted(positions))

    def is_consistent(self, set_c: list[int], delta: list[int]) -> bool:
        kept = [position for position in set_c if position not in delta]
        return self._backend.is_consistent({**self.decisions(kept), **self._background})

    def delete(self) -> None:
        """The backend belongs to the session, which goes on."""


def find_conflict(backend: SolverBackend, decisions: Decisions) -> Decisions:
    """A minimal set of decisions that no product has together, empty if there is none."""
    checker = _DecisionChecker(backend, decisions)
    return checker.decisions(QuickXPlain(checker).find_conflict(checker.positions, []))


def find_repairs(backend: SolverBackend, decisions: Decisions,
                 conflict: Decisions) -> list[Decisions]:
    """Alternative sets of decisions to take back so that the others are consistent.

    One decision of the conflict is enough unless there are more conflicts; then, a minimal set
    that solves all of them.
    """
    repairs = [
        {name: value} for name, value in conflict.items()
        if backend.is_consistent({other: decisions[other] for other in decisions if other != name})
    ]
    if repairs or not conflict:
        return repairs
    checker = _DecisionChecker(backend, decisions)
    return [checker.decisions(FastDiag(checker).find_diagnosis(checker.positions, []))]


def find_reasons(backend: SolverBackend, decisions: Decisions, name: str,
                 selected: bool) -> Decisions:
    """A minimal set of decisions that force a feature in or out of the product.

    Empty when the model forces it whatever the decisions are.
    """
    opposite = {name: not selected}
    if not backend.is_consistent(opposite):
        return {}
    others = {other: value for other, value in decisions.items() if other != name}
    checker = _DecisionChecker(backend, others, opposite)
    return checker.decisions(QuickXPlain(checker).find_conflict(checker.positions, []))
