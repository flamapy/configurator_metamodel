import copy
import logging
import math
from typing import Any, Optional

import z3

from flamapy.core.exceptions import FlamaException
from flamapy.metamodels.configurator_metamodel.solver.backend import Bounds
from flamapy.metamodels.fm_metamodel.models.feature_model import FeatureType
from flamapy.metamodels.z3_metamodel.models.z3_model import FeatureInfo, Z3Model
from flamapy.metamodels.z3_metamodel.operations.z3_feature_bounds import variable_bounds_logic

LOGGER = logging.getLogger(__name__)


class Z3Backend:
    """Solver backend powered by Z3 SMT solver.

    Supports all UVL feature types: BOOLEAN, INTEGER, REAL, STRING.

    Propagation finds the features that are *forced* by the decisions, including the values
    given to typed features.  Concrete values are not propagated — the user must supply them
    when the question is reached.
    """

    def __init__(self, z3_model: Z3Model) -> None:
        self._z3_model = z3_model
        self._solver = z3.Solver(ctx=z3_model.ctx)
        self._solver.add(z3_model.constraints)
        self._bounds: dict[str, Bounds] = {}
        # Building an expression takes longer than most checks, and sessions repeat them.
        self._assumptions: dict[tuple[str, type, Any], list[Any]] = {}

    def is_consistent(self, decisions: dict[str, Any]) -> bool:
        return self._has_solution(*self._build_assumptions(decisions))

    def propagate(self, decisions: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Backbone of the model under the decisions.

        A first product gives a value to every undecided feature. Then, each feature is asked
        for the opposite value. (One question about all the features at once is faster in SAT,
        but much slower here, and so is discarding features with the products found.)
        """
        assumptions = self._build_assumptions(decisions)
        if not self._has_solution(*assumptions):
            return None

        product = {name: self._is_selected(info)
                   for name, info in self._z3_model.features.items() if name not in decisions}
        return {name: selected for name, selected in product.items()
                if not self._has_solution(*assumptions,
                                    *self._build_assumptions({name: not selected}))}

    def solution(self, decisions: dict[str, Any]) -> Optional[dict[str, Any]]:
        if not self.is_consistent(decisions):
            return None
        result: dict[str, Any] = {}
        for name, info in self._z3_model.features.items():
            selected = self._is_selected(info)
            result[name] = self._value(info) if selected and info.val is not None else selected
        return result

    def bounds(self, feature_name: str) -> Bounds:
        if feature_name not in self._bounds:
            info = self._z3_model.features[feature_name]
            # Only the products that have the feature: without it, its value is 0.
            selected = copy.copy(self._z3_model)
            selected.constraints = [*self._z3_model.constraints, info.sel]
            # With products of variables, Z3 can search forever. The bounds only help the user,
            # so without an answer after some work (not time, to be repeatable) there are none.
            self._set_work_limit(20_000 + 200 * len(selected.constraints))
            try:
                found = variable_bounds_logic(selected, feature_name)
            except FlamaException:
                LOGGER.debug("The bounds of '%s' are too hard to find.", feature_name)
                found = {}
            finally:
                self._set_work_limit(0)
            self._bounds[feature_name] = (_limit(found.get('min')), _limit(found.get('max')))
        return self._bounds[feature_name]

    def _set_work_limit(self, limit: int) -> None:
        """For the next solvers of the context of the model. 0 is no limit."""
        z3.Z3_update_param_value(self._z3_model.ctx.ref(), 'rlimit', str(limit))

    def _has_solution(self, *assumptions: Any) -> bool:
        status = self._solver.check(*assumptions)
        if status == z3.unknown:  # taken as a no, it would rule out valid configurations
            raise FlamaException('Z3 could not decide whether the constraints of the model can '
                                 f'hold together ({self._solver.reason_unknown()}).')
        return bool(status == z3.sat)

    def _is_selected(self, info: FeatureInfo) -> bool:
        return z3.is_true(self._solver.model().evaluate(info.sel, model_completion=True))

    def _value(self, info: FeatureInfo) -> Any:
        value = self._solver.model().evaluate(info.val, model_completion=True)
        if info.ftype == FeatureType.INTEGER:
            return value.as_long()
        if info.ftype == FeatureType.REAL:
            return float(value.as_decimal(Z3Model.DEFAULT_PRECISION).rstrip('?'))
        return value.as_string()

    def _build_assumptions(self, decisions: dict[str, Any]) -> list[Any]:
        """Translate ``{name: value}`` decisions into Z3 Boolean expressions."""
        assumptions: list[Any] = []
        for name, value in decisions.items():
            info = self._z3_model.features.get(name)
            if info is None:
                LOGGER.debug("Feature '%s' not in Z3 model — skipped.", name)
                continue
            key = (name, type(value), value)  # the type, because 1 == True
            if key not in self._assumptions:
                self._assumptions[key] = Z3Model.create_feature_constraints(
                    value, info, self._z3_model.ctx)
            assumptions.extend(self._assumptions[key])
        return assumptions


def _limit(value: Any) -> Optional[float]:
    """A bound of the analysis, which also says 'UNSAT' or infinity when there is none."""
    is_number = isinstance(value, (int, float)) and math.isfinite(value)
    return value if is_number else None
