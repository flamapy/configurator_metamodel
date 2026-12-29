import logging
from enum import Enum
from typing import Any, Dict, List, Optional

from flamapy.core.models.variability_model import VariabilityModel
from flamapy.metamodels.fm_metamodel.models.feature_model import (
    Feature,
    FeatureModel,
    FeatureType,
    Relation,
)

LOGGER = logging.getLogger(__name__)

OptionStatus = Enum('OptionStatus', 'SELECTED DESELECTED UNDECIDED')


class Origin(Enum):
    """Who decided an option."""

    USER = 'user'
    PROPAGATED = 'propagated'  # it follows from the model and the decisions of the user
    COMPLETED = 'completed'    # the solver chose it when the user asked to complete


class Option:
    """Represents a selectable option in a configuration question.

    Each option corresponds to a child feature in the feature model.
    """

    def __init__(self, feature: Feature) -> None:
        self.name = feature.name
        self.status = OptionStatus.UNDECIDED
        self.value: Any = None
        self.origin: Optional[Origin] = None
        self.feature = feature

    @property
    def is_typed(self) -> bool:
        """Whether the option takes a value besides being selected."""
        return self.feature.feature_type is not FeatureType.BOOLEAN

    @property
    def is_structural(self) -> bool:
        """Whether there is nothing to ask: a mandatory feature comes with its parent."""
        return bool(self.feature.is_mandatory()) and not self.is_typed

    @property
    def needs_number(self) -> bool:
        """Whether it is a selected number that still has no value (a text can be empty)."""
        return (self.status is OptionStatus.SELECTED and self.value is True
                and self.feature.is_numerical())

    def __str__(self) -> str:
        return f'{self.name}: {self.status} ({self.value})'


class Question:
    """Represents a configuration question derived from a parent feature.

    A question contains the options (child features) the user must choose from: the children of
    a group, when *relation* is given, or the ones that are decided one by one.
    """

    def __init__(self, feature: Feature, relation: Optional[Relation] = None) -> None:
        self.name = feature.name
        self.options: List[Option] = []
        self.feature = feature
        self.relation = relation
        # What the user answered, None before that. It is empty if they chose nothing.
        self.answer: Optional[Dict[str, Any]] = None

    @property
    def type(self) -> str:
        """'alternative', 'or', 'cardinality' (any other group) or 'optional'."""
        if self.relation is None:
            return 'optional'
        if self.relation.is_alternative():
            return 'alternative'
        return 'or' if self.relation.is_or() else 'cardinality'

    @property
    def minimum(self) -> int:
        """How many options have to be selected."""
        return 0 if self.relation is None else self.relation.card_min

    @property
    def maximum(self) -> int:
        """How many options can be selected."""
        if self.relation is None or self.relation.card_max < 0:
            return len(self.options)
        return min(self.relation.card_max, len(self.options))

    def add_option(self, option: Option) -> None:
        """Add an option to this question."""
        self.options.append(option)

    def __str__(self) -> str:
        return f'{self.name}: {self.options}'


class ConfiguratorModel(VariabilityModel):
    """A variability model that drives an interactive configuration session.

    Wraps a FeatureModel and a solver backend to guide users through a sequence
    of questions, enforcing constraints at every step.  The backend is
    solver-agnostic: pass a :class:`PySATBackend` for boolean models or a
    :class:`Z3Backend` for models with typed features (INTEGER, REAL, STRING).
    """

    @staticmethod
    def get_extension() -> str:
        return 'configurator_metamodel'

    def __init__(self) -> None:
        self.feature_model: FeatureModel
        self.solver_backend: Optional[Any] = None  # SolverBackend

        self.questions: List[Question] = []
        self.options_by_name: Dict[str, Option] = {}
        self.current_question_index = -1
        # What the session was before each change, for the undo of Configure.
        self.history: List[Any] = []
        # The features of every product, and the ones that the solver chose to complete.
        self.core_features: List[str] = []
        self.completion: Dict[str, Any] = {}
        self._question_of: Dict[str, int] = {}

    def add_question(self, question: Question) -> None:
        """Register a question and index all of its options by name."""
        for option in question.options:
            self.options_by_name[option.name] = option
            self._question_of[option.name] = len(self.questions)
        self.questions.append(question)

    def question_of(self, feature_name: str) -> Optional[int]:
        """The index of the question that has the feature as an option (the root is in none)."""
        return self._question_of.get(feature_name)

    def set_core_features(self, feature_names: List[str]) -> None:
        """Select the features that are in every product."""
        self.core_features = feature_names
        for name in feature_names:
            self.set_state(name, True, Origin.PROPAGATED)

    def set_state(self, feature_name: str, feature_value: Any,
                  origin: Optional[Origin] = Origin.PROPAGATED) -> None:
        """Update the status and value of an option by feature name.

        Args:
            feature_name: The name of the feature whose option should be updated.
            feature_value: The new value.  ``True``/``False`` set SELECTED/DESELECTED;
                any other non-None value sets SELECTED; ``None`` resets to UNDECIDED.
            origin: Who decided it.
        """
        if feature_name not in self.options_by_name:
            LOGGER.debug(
                "Feature '%s' not found in options (possibly root or hidden feature).",
                feature_name,
            )
            return

        option = self.options_by_name[feature_name]
        option.value = feature_value  # Always update so undo / re-configuration works
        option.origin = None if feature_value is None else origin

        if feature_value is None:
            option.status = OptionStatus.UNDECIDED
        elif feature_value is False:
            option.status = OptionStatus.DESELECTED
        else:
            option.status = OptionStatus.SELECTED

    def __str__(self) -> str:
        return str(self.questions)
