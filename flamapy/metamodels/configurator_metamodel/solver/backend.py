from typing import Any, Optional, Protocol, runtime_checkable

# The lowest and the highest value of a number, None where there is no limit.
Bounds = tuple[Optional[float], Optional[float]]


@runtime_checkable
class SolverBackend(Protocol):
    """What a solver has to answer to drive a configuration session.

    Every method takes the current partial configuration as ``{feature_name: value}``.
    ``False`` means deselected and anything else selected; the features that are left out are
    undecided.
    """

    def is_consistent(self, decisions: dict[str, Any]) -> bool:
        """Whether some product of the model has these decisions."""
        ...

    def propagate(self, decisions: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The features that every product with these decisions has, or has not.

        Returns ``{feature_name: bool}`` without the decisions themselves, or ``None`` if no
        product has the decisions.
        """
        ...

    def solution(self, decisions: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Some product with these decisions, as a value for every feature, or ``None``."""
        ...

    def bounds(self, feature_name: str) -> Bounds:
        """The limits that the model sets to the value of a numerical feature."""
        ...
