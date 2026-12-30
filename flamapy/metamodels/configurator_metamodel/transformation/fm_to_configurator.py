from typing import Any, Dict, List, Optional

from flamapy.core.models.ast import ASTOperation, Node
from flamapy.core.transformations.model_to_model import ModelToModel
from flamapy.metamodels.configurator_metamodel.models import (
    Condition,
    ConfiguratorModel,
    ConfiguratorConstraint,
    Option,
    Question,
    get_attributes,
    read_profiles,
    sort_siblings,
)
from flamapy.metamodels.configurator_metamodel.models.attributes import get_text
from flamapy.metamodels.fm_metamodel.models.feature_model import (
    Constraint,
    Feature,
    FeatureModel,
    Relation,
)
from flamapy.metamodels.fm_metamodel.transformations.uvl_writer import UVLWriter

# They are in other fields, or they say the same as the place in the configurator.
_OWN_ATTRIBUTES = {'option', 'desc', 'order'}
_LIMITS = {ASTOperation.GREATER_EQUALS: 'minimum', ASTOperation.LOWER_EQUALS: 'maximum'}
_IMPLICATIONS = {ASTOperation.IMPLIES, ASTOperation.REQUIRES}


class FmToConfigurator(ModelToModel):
    """The questions, options and constraints of a feature model.

    Each feature with children gives one question for its mandatory and optional children, and one
    more for each of its groups. The attribute ``order`` sorts the children of a feature. After
    that, it is not in the attributes: the configurator already has that order.
    """

    @staticmethod
    def get_source_extension() -> str:
        return 'fm'

    @staticmethod
    def get_destination_extension() -> str:
        return 'configurator_metamodel'

    def __init__(self, source_model: FeatureModel) -> None:
        self.source_model = source_model.resolve_imports()
        self._constraints: List[Constraint] = []
        self._options: Dict[str, Option] = {}

    def transform(self) -> ConfiguratorModel:
        features = self.source_model.get_features()
        root = self.source_model.root
        self._constraints = list(self.source_model.get_constraints())
        self._options = {}

        questions = self._read_questions(root)
        for constraint in list(self._constraints):
            if self._read_limit(constraint.ast.root):
                self._constraints.remove(constraint)
        attributes = get_attributes(root)
        return ConfiguratorModel(
            root.name, get_text(attributes, 'option'), get_text(attributes, 'desc'),
            {name: value for name, value in self._get_others(root, questions).items()
             if name.partition('.')[0] != 'profiles'},
            questions, [_read_constraint(constraint) for constraint in self._constraints],
            list(read_profiles(root, features).values()), _get_cardinality(root))

    def _read_questions(self, feature: Feature) -> List[Question]:
        """The questions about the feature, and then the ones that always come with it."""
        title = get_text(get_attributes(feature), 'question')
        singles: Optional[Question] = None
        questions: List[Question] = []
        always: Dict[Feature, Question] = {}
        for relation in feature.get_relations():
            if relation.is_group():
                questions.append(self._read_group(feature, relation, title))
                continue
            if singles is None:
                singles = Question(feature.name, title)
                questions.append(singles)
            child = relation.children[0]
            question = self._read_question(child, relation.is_mandatory())
            if question is None:
                singles.options.append(self._read_option(child, relation.is_mandatory()))
            else:
                always[child] = question
        if singles is not None:
            options = {option.name: option for option in singles.options}
            singles.options = [options[child.name] for child in sort_siblings(
                [child for child in feature.get_children() if child.name in options])]
        result = [question for question in questions if question.options]
        result += [always[child] for child in sort_siblings(list(always))]
        _set_order(feature, result)
        return result

    def _read_group(self, feature: Feature, relation: Relation,
                    title: Optional[str]) -> Question:
        has_limit = 0 <= relation.card_max < len(relation.children)
        return Question(
            feature.name, title, is_group=True, minimum=relation.card_min,
            maximum=relation.card_max if has_limit else None,
            options=[self._read_option(child) for child in sort_siblings(relation.children)])

    def _read_question(self, feature: Feature, is_mandatory: bool) -> Optional[Question]:
        """The feature as a question, if there is nothing to choose before asking it."""
        if not feature.is_boolean() or not feature.get_relations():
            return None
        shown_if = None if is_mandatory else self._read_condition(feature)
        if not is_mandatory and shown_if is None:
            return None
        questions = self._read_questions(feature)
        has_own = questions[0].name == feature.name
        question = questions.pop(0) if has_own else Question(feature.name)
        attributes = get_attributes(feature)
        question.label = get_text(attributes, 'option')
        question.description = get_text(attributes, 'desc')
        question.attributes = self._get_others(feature, [question] if has_own else [])
        question.questions = questions
        question.shown_if = shown_if
        question.cardinality = _get_cardinality(feature)
        if shown_if is not None:
            del question.attributes['hidden']
        return question

    def _read_condition(self, feature: Feature) -> Optional[Condition]:
        """A hidden question of the root that is there when, and only when, some options are."""
        parent = feature.get_parent()
        if parent is None or not parent.is_root() \
                or get_attributes(feature).get('hidden') is not True:
            return None
        for constraint in self._constraints:
            root = constraint.ast.root
            if root.data is not ASTOperation.EQUIVALENCE or root.left.data != feature.name:
                continue
            for operation in (ASTOperation.OR, ASTOperation.AND):
                names = _get_operands(root.right, operation)
                if names and feature.name not in names:
                    self._constraints.remove(constraint)
                    return Condition(names, operation is ASTOperation.AND
                                               and len(names) > 1)
        return None

    def _read_option(self, feature: Feature, is_required: bool = False) -> Option:
        attributes = get_attributes(feature)
        questions = self._read_questions(feature)
        option = Option(
            feature.name, get_text(attributes, 'option'), get_text(attributes, 'desc'),
            feature.feature_type.value.lower(), is_required,
            attributes=self._get_others(feature, questions), questions=questions,
            cardinality=_get_cardinality(feature))
        self._options[feature.name] = option
        return option

    def _get_others(self, feature: Feature, questions: List[Question]) -> Dict[str, Any]:
        """The attributes that the configurator has no other place for."""
        own = set(_OWN_ATTRIBUTES)
        if questions and questions[0].name == feature.name:
            own.add('question')
        others = {name: value for name, value in get_attributes(feature).items()
                  if name not in own}
        return {**others, 'abstract': True} if feature.is_abstract else others

    def _read_limit(self, root: Node) -> bool:
        """Read a constraint such as ``N >= 1``, or ``N => N >= 1`` if N is not always there."""
        guard = None
        if root.data in _IMPLICATIONS:
            guard, root = root.left.data, root.right
        if root.data not in _LIMITS or not root.left.is_feature():
            return False
        option = self._options.get(root.left.data)
        value = root.right.data
        if option is None or option.type not in {'integer', 'real'} \
                or isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        feature = self.source_model.get_feature_by_name(option.name)
        if guard != (None if is_always_there(feature) else option.name) \
                or getattr(option, _LIMITS[root.data]) is not None:
            return False
        setattr(option, _LIMITS[root.data], value)
        return True


def is_always_there(feature: Optional[Feature]) -> bool:
    """Whether it is in every product because of its place in the tree."""
    while feature is not None and feature.is_mandatory():
        feature = feature.get_parent()
    return feature is not None and feature.is_root()


def _set_order(feature: Feature, questions: List[Question]) -> None:
    """Keep the order of the model when it is not the one of the lists: there, the questions below
    the options go before the next questions of the feature."""
    places: Dict[str, Option | Question] = {}
    for question in questions:
        if question.name == feature.name:
            places.update({option.name: option for option in question.options})
        else:
            places[question.name] = question
    # The place of an option without questions only matters in its own group.
    grouped = {child.name for relation in feature.get_relations() if relation.is_group()
               for child in relation.children if not child.get_relations()}
    wanted = [child.name for child in sort_siblings(feature.get_children())]
    if [name for name in wanted if name not in grouped] \
            != [name for name in places if name not in grouped]:
        for index, name in enumerate(wanted):
            places[name].order = index


def _get_cardinality(feature: Feature) -> Optional[List[int]]:
    cardinality = feature.feature_cardinality
    return [cardinality.min, cardinality.max] if feature.is_multifeature() else None


def _get_operands(node: Node, operation: ASTOperation) -> List[str]:
    """The names in A | B | C, empty if there is anything else."""
    if node.is_term():
        return [node.data] if node.is_feature() else []
    if node.data is not operation:
        return []
    left, right = _get_operands(node.left, operation), _get_operands(node.right, operation)
    return left + right if left and right else []


def _read_constraint(constraint: Constraint) -> ConfiguratorConstraint:
    root = constraint.ast.root
    if root.is_binary_op() and root.left.is_term() and root.left.is_feature():
        right, kind = root.right, 'requires'
        if root.data is ASTOperation.EXCLUDES:
            kind = 'excludes'
        elif root.data in _IMPLICATIONS and right.data is ASTOperation.NOT:
            right, kind = right.left, 'excludes'
        if root.data in {*_IMPLICATIONS, ASTOperation.EXCLUDES} \
                and right.is_term() and right.is_feature():
            return ConfiguratorConstraint(kind, root.left.data, right.data)
    return ConfiguratorConstraint('other', text=UVLWriter.serialize_constraint(constraint),
                                  ast=constraint.ast)
