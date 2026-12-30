"""A configurator: its questions, options and constraints, as who writes it sees them.

It only describes. What happens when somebody answers is in the operation ``Configure``. A
configurator is saved as a feature model, in UVL: see ``ConfiguratorToFm`` and
``FmToConfigurator``.
"""
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence

from flamapy.core.models.ast import AST
from flamapy.core.models.variability_model import VariabilityModel
from flamapy.metamodels.configurator_metamodel.models.profile import Profile


@dataclass
class Option:
    """Something to choose, or a number or text to give."""

    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    type: str = 'boolean'  # or 'integer', 'real' and 'string'
    # Whether it always goes with its question. Only if the question is not a group.
    is_required: bool = False
    # The limits of a number.
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    attributes: Dict[str, Any] = field(default_factory=dict)
    # What to ask if it is chosen.
    questions: List['Question'] = field(default_factory=list)
    # When to ask its questions, among the others below the same option or question: the lowest
    # first. None: in the order of the lists.
    order: Optional[int] = None
    # The cardinality of the feature, if it is not [1..1]. The sessions do not use it.
    cardinality: Optional[Sequence[int]] = None


@dataclass
class Condition:
    """The options that make a question appear: any of them, or all."""

    options: List[str]
    needs_all: bool = False


@dataclass
class Question:
    """A question with its options.

    Its name is the one of a feature. If it is the name of the option that has the question (or of
    the configurator), the question is about that same feature, which has the other texts.
    """

    name: str
    title: Optional[str] = None
    label: Optional[str] = None
    description: Optional[str] = None
    # Whether the options are a group, with limits. If not, each one is decided apart.
    is_group: bool = False
    minimum: int = 0
    maximum: Optional[int] = None  # None: no limit
    options: List[Option] = field(default_factory=list)
    # Only in the questions of the configurator. The others depend on the option that has them.
    shown_if: Optional[Condition] = None
    attributes: Dict[str, Any] = field(default_factory=dict)
    # What to ask after it, whatever its answer is.
    questions: List['Question'] = field(default_factory=list)
    order: Optional[int] = None  # as in the options
    cardinality: Optional[Sequence[int]] = None


@dataclass(frozen=True)
class ConfiguratorConstraint:
    """'requires' and 'excludes' have two options, and 'other' a text in UVL."""

    kind: str
    source: Optional[str] = None
    target: Optional[str] = None
    text: Optional[str] = None
    # The text once it is read, to not read it again.
    ast: Optional[AST] = field(default=None, compare=False, repr=False)


@dataclass
class ConfiguratorModel(VariabilityModel):
    """A whole configurator."""

    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    attributes: Dict[str, Any] = field(default_factory=dict)
    questions: List[Question] = field(default_factory=list)
    constraints: List[ConfiguratorConstraint] = field(default_factory=list)
    profiles: List[Profile] = field(default_factory=list)
    cardinality: Optional[Sequence[int]] = None

    @staticmethod
    def get_extension() -> str:
        return 'configurator_metamodel'

    def to_dict(self) -> Dict[str, Any]:
        """The model as JSON takes it, for the editors that are not in Python."""
        constraints = [replace(constraint, ast=None) for constraint in self.constraints]
        result = asdict(replace(self, constraints=constraints))
        for constraint in result['constraints']:
            del constraint['ast']
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'ConfiguratorModel':
        return cls(**{
            **data,
            'questions': _read_questions(data),
            'constraints': [
                ConfiguratorConstraint(**item) for item in data.get('constraints', [])],
            'profiles': [Profile(**item) for item in data.get('profiles', [])]})


def _read_questions(data: Dict[str, Any]) -> List[Question]:
    return [Question(**{
        **item,
        'options': [Option(**{**option, 'questions': _read_questions(option)})
                    for option in item.get('options', [])],
        'shown_if': Condition(**item['shown_if']) if item.get('shown_if') else None,
        'questions': _read_questions(item)}) for item in data.get('questions', [])]
