import logging
from typing import Any, Optional

from pysat.solvers import Solver

from flamapy.metamodels.configurator_metamodel.solver.backend import Bounds
from flamapy.metamodels.pysat_metamodel.models.pysat_model import PySATModel

LOGGER = logging.getLogger(__name__)

_DEFAULT_SOLVER = 'glucose3'


class PySATBackend:
    """Solver backend powered by PySAT (glucose3 SAT solver).

    Supports boolean feature selection.  Typed features (INTEGER, REAL, STRING)
    are tracked as boolean selected/deselected; their concrete values are not
    propagated since CNF has no notion of typed arithmetic.
    """

    def __init__(self, pysat_model: PySATModel) -> None:
        self._model = pysat_model
        self._solver: Solver = Solver(name=_DEFAULT_SOLVER)
        for clause in pysat_model.get_all_clauses():
            self._solver.add_clause(clause)
        self._top_variable = pysat_model.top_variable()

    def is_consistent(self, decisions: dict[str, Any]) -> bool:
        return bool(self._solver.solve(assumptions=self._build_assumptions(decisions)))

    def propagate(self, decisions: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Backbone of the model under the decisions.

        Unit propagation alone would be faster, but it misses consequences and even
        contradictions, which the user would only find some questions later.
        """
        assumptions = self._build_assumptions(decisions)
        if not self._solver.solve(assumptions=assumptions):
            return None

        features = self._model.features
        candidates = {lit for lit in self._solver.get_model() if abs(lit) in features}
        while candidates:
            # Ask for a product without one of the candidates, which discards some of them. The
            # selector switches the clause off afterwards.
            self._top_variable += 1
            selector = self._top_variable
            self._solver.add_clause([-lit for lit in candidates] + [selector])
            found = self._solver.solve(assumptions=[*assumptions, -selector])
            if found:
                candidates &= set(self._solver.get_model())
            self._solver.add_clause([selector])
            if not found:
                break

        return {features[abs(lit)]: lit > 0
                for lit in sorted(candidates, key=abs)
                if features[abs(lit)] not in decisions}

    def solution(self, decisions: dict[str, Any]) -> Optional[dict[str, Any]]:
        if not self.is_consistent(decisions):
            return None
        features = self._model.features
        selected = {features[abs(lit)]: lit > 0
                    for lit in self._solver.get_model() if abs(lit) in features}
        return {**selected, **decisions}

    def bounds(self, feature_name: str) -> Bounds:
        """No limits: the values are not part of a CNF."""
        return None, None

    def _build_assumptions(self, decisions: dict[str, Any]) -> list[int]:
        """Translate ``{name: value}`` decisions into SAT literals."""
        assumptions: list[int] = []
        for name, value in decisions.items():
            var = self._model.variables.get(name)
            if var is None:
                LOGGER.debug("Feature '%s' not in PySAT variables — skipped.", name)
                continue
            assumptions.append(-var if value is False else var)
        return assumptions
