import os
import re
import tempfile
from collections import Counter
from dataclasses import replace
from typing import Any, Dict, List, Optional, Sequence

from flamapy.core.exceptions import FlamaException
from flamapy.core.models.ast import AST, ASTOperation, Node, NodeType
from flamapy.core.transformations.model_to_model import ModelToModel
from flamapy.metamodels.configurator_metamodel.models import (
    ConfiguratorModel,
    ConfiguratorConstraint,
    Option,
    Profile,
    Question,
)
from flamapy.metamodels.configurator_metamodel.models.attributes import get_names_of_terms
from flamapy.metamodels.configurator_metamodel.transformation.fm_to_configurator import (
    is_always_there,
)
from flamapy.metamodels.fm_metamodel.models.feature_model import (
    Attribute,
    Cardinality,
    Constraint,
    Feature,
    FeatureModel,
    FeatureType,
    Relation,
)
from flamapy.metamodels.fm_metamodel.transformations.uvl_reader import UVLReader
from flamapy.metamodels.fm_metamodel.transformations.uvl_writer import UVLWriter


class ConfiguratorToFm(ModelToModel):
    """The feature model of a configurator: to save it in UVL, and to analyse it.

    Args:
        is_to_save: Whether to refuse the names with dots, which UVL cannot read. The features of
            the imported models have them.
    """

    @staticmethod
    def get_source_extension() -> str:
        return 'configurator_metamodel'

    @staticmethod
    def get_destination_extension() -> str:
        return 'fm'

    def __init__(self, source_model: ConfiguratorModel, is_to_save: bool = True) -> None:
        self.source_model = source_model
        self.is_to_save = is_to_save
        self._constraints: List[AST] = []
        self._names: List[str] = []

    def transform(self) -> FeatureModel:
        model = self.source_model
        self._constraints, self._names = [], []
        root = self._create_feature(model.name, {
            'option': model.label, 'desc': model.description,
            **model.attributes, **_write_profiles(model.profiles)},
            cardinality=model.cardinality)
        self._add_questions(root, model.questions)
        repeated = [name for name, times in Counter(self._names).items() if times > 1]
        if repeated:
            raise FlamaException(f'These names are repeated: {", ".join(repeated)}.')

        self._constraints += _create_constraints(root, model.constraints)
        known = {*self._names, *(attribute.name for feature in FeatureModel(root).get_features()
                                 for attribute in feature.get_attributes())}
        unknown = {name for ast in self._constraints for name in get_names_of_terms(ast.root)
                   if name not in known and '.' not in name}
        if unknown:
            raise FlamaException('Some constraints or conditions name options that do not exist: '
                                 f'{", ".join(sorted(unknown))}.')
        return FeatureModel(root, [Constraint(f'Constraint {index}', ast)
                                   for index, ast in enumerate(self._constraints)])

    def _add_questions(self, feature: Feature, questions: List[Question]) -> None:
        self._add_relations(feature, questions)
        _sort_children(feature, questions)

    def _add_relations(self, feature: Feature, questions: List[Question]) -> None:
        for question in questions:
            if question.name == feature.name:
                _add_title(feature, question)
                self._add_options(feature, question)
                self._add_relations(feature, question.questions)
                continue
            child = self._create_feature(question.name, {
                'question': question.title, 'option': question.label,
                'desc': question.description, **question.attributes,
                'hidden': question.shown_if is not None
                or question.attributes.get('hidden') or None}, cardinality=question.cardinality)
            feature.add_relation(Relation(feature, [child], int(question.shown_if is None), 1))
            if question.shown_if is not None:
                self._add_condition(feature, question)
            self._add_questions(child, [
                replace(question, name=question.name, shown_if=None, questions=[]),
                *question.questions])

    def _add_condition(self, parent: Feature, question: Question) -> None:
        assert question.shown_if is not None
        if not parent.is_root():
            raise FlamaException(f"The question '{question.name}' depends on the option that has "
                                 'it, so it cannot have another condition.')
        names = question.shown_if.options
        if not names or question.name in names:
            raise FlamaException(f"The question '{question.name}' needs other options in its "
                                 'condition.')
        condition = _create_term(names[0])
        for name in names[1:]:
            condition = Node(ASTOperation.AND if question.shown_if.needs_all else ASTOperation.OR,
                             condition, _create_term(name))
        self._constraints.append(AST(
            Node(ASTOperation.EQUIVALENCE, _create_term(question.name), condition)))

    def _add_options(self, feature: Feature, question: Question) -> None:
        children = [self._create_feature(
            option.name, {'option': option.label, 'desc': option.description,
                          **option.attributes}, option.type, option.cardinality)
            for option in question.options]
        if question.is_group:
            maximum = len(children) if question.maximum is None else question.maximum
            if not 0 <= question.minimum <= maximum or question.minimum > len(children):
                raise FlamaException(f"The question '{question.name}' has {len(children)} options, "
                                     f'and asks for {question.minimum} to {maximum}.')
            feature.add_relation(Relation(feature, children, question.minimum, maximum))
        else:
            for option, child in zip(question.options, children):
                feature.add_relation(Relation(feature, [child], int(option.is_required), 1))
        for option, child in zip(question.options, children):
            self._add_limits(child, option)
            self._add_questions(child, option.questions)

    def _add_limits(self, feature: Feature, option: Option) -> None:
        if not feature.is_numerical():
            return
        if option.minimum is not None and option.maximum is not None \
                and option.minimum > option.maximum:
            raise FlamaException(f"The minimum of '{option.name}' is greater than its maximum.")
        for operation, value in ((ASTOperation.GREATER_EQUALS, option.minimum),
                                 (ASTOperation.LOWER_EQUALS, option.maximum)):
            if value is None:
                continue
            limit = Node(operation, _create_term(option.name),
                         Node(value, node_type=NodeType.LITERAL))
            # Without the condition, the limit would force the number to be there.
            self._constraints.append(AST(limit if is_always_there(feature) else Node(
                ASTOperation.IMPLIES, _create_term(option.name), limit)))

    def _create_feature(self, name: str, attributes: Dict[str, Any],
                        feature_type: str = 'boolean',
                        cardinality: Optional[Sequence[int]] = None) -> Feature:
        if not name.strip() or re.search(r'[".\r\n]' if self.is_to_save else r'["\r\n]', name):
            raise FlamaException(f"'{name}' cannot be a name: it needs some text, without dots "
                                 'or double quotes.')
        self._names.append(name)
        feature = Feature(name, feature_type=FeatureType(feature_type.capitalize()),
                          is_abstract=bool(attributes.get('abstract')),
                          feature_cardinality=Cardinality(*(cardinality or (1, 1))))
        for key, value in attributes.items():
            if key == 'abstract' or (value in (None, '') and not _is_nested(key, attributes)):
                continue
            feature.add_attribute(Attribute(key, default_value=_clean(value)))
        return feature


def _add_title(feature: Feature, question: Question) -> None:
    title = _clean(question.title)
    if title and all(attribute.name != 'question' for attribute in feature.get_attributes()):
        feature.add_attribute(Attribute('question', default_value=title))


def _sort_children(feature: Feature, questions: List[Question]) -> None:
    """Put the children in the order to ask about them, if it is not the one of the lists."""
    order = {item.name: item.order for question in questions
             for item in (question.options if question.name == feature.name else [question])
             if item.order is not None}
    if not order:
        return
    # What has no order goes with the one before it.
    last = -1
    places: Dict[str, int] = {}
    for relation in feature.get_relations():
        for child in relation.children:
            last = order.get(child.name, last)
            places[child.name] = last
    relations = sorted(feature.relations, key=lambda relation: min(
        places[child.name] for child in relation.children))
    if _get_sequence(relations, questions) == _get_sequence(feature.relations, questions):
        feature.relations = relations
    children = feature.get_children()
    wanted = sorted(children, key=lambda child: places[child.name])
    if [child.name for child in children] != [child.name for child in wanted]:
        # The places of the relations cannot say it.
        for index, child in enumerate(wanted):
            child.add_attribute(Attribute('order', default_value=index))


def _get_sequence(relations: List[Relation], questions: List[Question]) -> List[int]:
    """In which order these relations ask the questions, which are about the same feature."""
    question_of = {option.name: index for index, question in enumerate(questions)
                   for option in question.options if question.name == relations[0].parent.name}
    return list(dict.fromkeys(question_of[relation.children[0].name] for relation in relations
                              if relation.children[0].name in question_of))


def _is_nested(name: str, attributes: Dict[str, Any]) -> bool:
    return any(other.startswith(f'{name}.') for other in attributes)


def _clean(value: Any) -> Any:
    """A text of UVL has no line breaks, nor the quote that encloses it."""
    if isinstance(value, str):
        return re.sub(r'\s*[\r\n]\s*', ' ', value).replace("'", '’')
    return [_clean(item) for item in value] if isinstance(value, list) else value


def _write_profiles(profiles: List[Profile]) -> Dict[str, Any]:
    """The attributes of the root that ``read_profiles`` reads."""
    result: Dict[str, Any] = {}
    for profile in profiles:
        if not profile.name.strip() or re.search(r'[".\r\n]', profile.name):
            raise FlamaException(f"'{profile.name}' cannot be the name of a profile.")
        path = f'profiles.{profile.name}'
        if path in result:
            raise FlamaException(f"There are two profiles with the name '{profile.name}'.")
        result[path] = True
        fields = {'title': None if profile.title == profile.name else profile.title,
                  'desc': profile.description, 'first': profile.first, 'last': profile.last,
                  'skip': profile.skip,
                  **{f'values.{name}': value for name, value in profile.values.items()}}
        result.update({f'{path}.{name}': value for name, value in fields.items()
                       if value not in (None, '', [])})
    return result


def _create_term(name: str) -> Node:
    return Node(name, node_type=NodeType.FEATURE)


def _create_constraints(root: Feature, constraints: List[ConfiguratorConstraint]) -> List[AST]:
    texts = [' '.join((constraint.text or '').split()) for constraint in constraints
             if constraint.kind == 'other' and constraint.ast is None]
    others = iter(_parse(root, texts))
    result = []
    for constraint in constraints:
        if constraint.kind == 'other':
            result.append(constraint.ast or next(others))
            continue
        if not constraint.source or not constraint.target:
            raise FlamaException('A constraint needs two options.')
        target = _create_term(constraint.target)
        if constraint.kind == 'excludes':
            target = Node(ASTOperation.NOT, target)
        result.append(AST(Node(ASTOperation.IMPLIES, _create_term(constraint.source), target)))
    return result


def _parse(root: Feature, texts: List[str]) -> List[AST]:
    """Read constraints in UVL, and say which one is wrong if there is any."""
    if not all(texts):
        raise FlamaException('A constraint is empty.')
    if not texts:
        return []
    features = UVLWriter(None, FeatureModel(root)).transform()
    asts = _try_to_parse(features, texts)
    if asts is not None:
        return asts
    right, wrong = 0, len(texts)  # the first ones can be read, and not with the next one
    while wrong - right > 1:
        middle = (right + wrong) // 2
        if _try_to_parse(features, texts[:middle]) is None:
            wrong = middle
        else:
            right = middle
    raise FlamaException('This constraint cannot be understood, or names something that does not '
                         f'exist: {texts[right]}')


def _try_to_parse(features: str, texts: List[str]) -> Optional[List[AST]]:
    handle, path = tempfile.mkstemp(suffix='.uvl')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as file:
            file.write('\n'.join([features.rstrip(), 'constraints',
                                  *(f'\t{text}' for text in texts), '']))
        model = UVLReader(path).transform()
    except FlamaException:
        return None
    finally:
        os.remove(path)
    asts = [constraint.ast for constraint in model.get_constraints()]
    return asts if len(asts) == len(texts) else None
