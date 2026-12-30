import logging
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from flamapy.metamodels.configurator_metamodel.models import (
    ConfiguratorModel,
    get_attributes,
    sort_siblings,
)
from flamapy.metamodels.configurator_metamodel.models.attributes import get_names, get_text
from flamapy.metamodels.configurator_metamodel.solver import SolverBackend, create_backend
from flamapy.metamodels.configurator_metamodel.transformation import ConfiguratorToFm
from flamapy.metamodels.fm_metamodel.models.feature_model import (
    Feature,
    FeatureModel,
    FeatureType,
    Relation,
)
from flamapy.metamodels.fm_metamodel.operations.fm_core_features import FMCoreFeatures

LOGGER = logging.getLogger(__name__)

OptionStatus = Enum('OptionStatus', 'SELECTED DESELECTED UNDECIDED')


class Origin(Enum):
    """Who decided an option."""

    USER = 'user'
    PROPAGATED = 'propagated'  # it follows from the model and the decisions of the user
    COMPLETED = 'completed'    # the solver chose it when the user asked to complete


class SessionOption:
    """An option of a question, and what is decided about it: a feature of the model."""

    def __init__(self, feature: Feature) -> None:
        self.name = feature.name
        self.status = OptionStatus.UNDECIDED
        self.value: Any = None
        self.origin: Optional[Origin] = None
        self.feature = feature

        attributes = get_attributes(feature)
        self.label = get_text(attributes, 'option') or feature.name
        self.description = get_text(attributes, 'desc')
        self.topics = get_names(attributes.get('topics'))
        # Whether the user never sees it, because it follows from the constraints.
        self.is_hidden = attributes.get('hidden') is True

    @property
    def is_typed(self) -> bool:
        """Whether the option takes a value besides being selected."""
        return self.feature.feature_type is not FeatureType.BOOLEAN

    @property
    def is_structural(self) -> bool:
        """Whether there is nothing to ask: a mandatory feature comes with its parent."""
        return bool(self.feature.is_mandatory()) and not self.is_typed

    @property
    def is_asked(self) -> bool:
        """Whether the user can choose it."""
        return not self.is_structural and not self.is_hidden

    @property
    def needs_number(self) -> bool:
        """Whether it is a selected number that still has no value (a text can be empty)."""
        return (self.status is OptionStatus.SELECTED and self.value is True
                and self.feature.is_numerical())

    def __str__(self) -> str:
        return f'{self.name}: {self.status} ({self.value})'


class SessionQuestion:
    """A question and its answer.

    A question contains the options (child features) the user must choose from: the children of
    a group, when *relation* is given, or the ones that are decided one by one.
    """

    def __init__(self, feature: Feature, relation: Optional[Relation] = None) -> None:
        self.name = feature.name
        self.options: List[SessionOption] = []
        self.feature = feature
        self.relation = relation

        attributes = get_attributes(feature)
        self.label = get_text(attributes, 'option') or feature.name
        self.title = get_text(attributes, 'question') or self.label
        self.description = get_text(attributes, 'desc')
        self.topics = get_names(attributes.get('topics'))

        # What the user answered, None before that. It is empty if they chose nothing.
        self.answer: Optional[Dict[str, Any]] = None
        # When it was answered first (1, 2, ...), which changing the answer keeps. The earlier
        # answers stay when some no longer fit together.
        self.turn: Optional[int] = None
        # Whether nothing had selected the parent when it was answered: the answer does it.
        self.selects_parent = False
        # Whether the answer comes from the profile, and the user has not answered yet.
        self.is_preset = False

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

    def add_option(self, option: SessionOption) -> None:
        """Add an option to this question."""
        self.options.append(option)

    def __str__(self) -> str:
        return f'{self.name}: {self.options}'


class Session:
    """What ``Configure`` knows while somebody answers: the questions with their answers and the
    state of their options, the solver, and how to undo the changes.

    The questions are in the order of the model. The operation decides in which order to ask them.
    """

    def __init__(self, feature_model: FeatureModel, solver_backend: SolverBackend) -> None:
        self.feature_model = feature_model
        self.solver_backend = solver_backend

        self.questions: List[SessionQuestion] = []
        self.options_by_name: Dict[str, SessionOption] = {}
        self.current_question_index = -1
        # What the session was before each change.
        self.history: List[Any] = []
        # The features of every product, and the ones that the solver chose to complete.
        self.core_features: List[str] = []
        self.completion: Dict[str, Any] = {}
        self._question_of: Dict[str, int] = {}

    def add_question(self, question: SessionQuestion) -> None:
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


def create_session(model: ConfiguratorModel, solver: str) -> Session:
    """A session without answers. *solver* is as in ``Configure``."""
    feature_model = ConfiguratorToFm(model, is_to_save=False).transform()
    session = Session(feature_model, create_backend(feature_model, solver))
    for feature in _traverse(feature_model.root):
        for question in _create_questions(feature):
            session.add_question(question)
    operation = FMCoreFeatures()
    operation.execute(feature_model)
    session.set_core_features([feature.name for feature in operation.get_result()])
    return session


def _traverse(feature: Feature) -> List[Feature]:
    """The features in the order of their questions: each one before its children."""
    result = [feature]
    for child in sort_siblings(feature.get_children()):
        result.extend(_traverse(child))
    return result


def _create_questions(feature: Feature) -> List[SessionQuestion]:
    """One question for the children that are decided one by one, and one for each group."""
    questions: List[SessionQuestion] = []
    singles = SessionQuestion(feature)
    children: List[Tuple[SessionQuestion, List[Feature]]] = [(singles, [])]
    for relation in feature.get_relations():
        if relation.is_group():
            question = SessionQuestion(feature, relation)
            questions.append(question)
            children.append((question, relation.children))
        else:
            if singles not in questions:
                questions.append(singles)
            children[0][1].extend(relation.children)
    for question, features in children:
        for child in sort_siblings(features):
            question.add_option(SessionOption(child))
    return questions
