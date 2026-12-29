from typing import Any

from flamapy.core.transformations.model_to_model import ModelToModel
from flamapy.metamodels.configurator_metamodel.models.configurator_model import (
    ConfiguratorModel,
    Option,
    Question,
)
from flamapy.metamodels.fm_metamodel.models.feature_model import Feature, FeatureModel
from flamapy.metamodels.fm_metamodel.operations.fm_core_features import FMCoreFeatures
from flamapy.metamodels.fm_metamodel.operations.fm_language_level import get_major_level
from flamapy.core.models.language_level import MajorLevel


class FmToConfigurator(ModelToModel):
    """Transform a FeatureModel into a ConfiguratorModel.

    Each feature with children gives one question for its mandatory and optional children, and
    one more for each of its groups.  The questions follow an in-order traversal of the feature
    tree; see :class:`FmToConfiguratorPreOrder` for the parents first.

    Args:
        source_model: The feature model to transform.
        solver: Which backend to use — ``'pysat'`` (default), ``'z3'`` or ``'auto'``.
                Models with typed features (INTEGER, REAL, STRING) or arithmetic cross-tree
                constraints need ``'z3'``; ``'auto'`` uses it only for them.
    """

    @staticmethod
    def get_source_extension() -> str:
        return 'fm'

    @staticmethod
    def get_destination_extension() -> str:
        return 'configurator_metamodel'

    def __init__(self, source_model: FeatureModel, solver: str = 'pysat') -> None:
        self.source_model = source_model
        self.destination_model = ConfiguratorModel()
        self.destination_model.feature_model = source_model
        self.destination_model.solver_backend = _create_backend(source_model, solver)

    def transform(self) -> ConfiguratorModel:
        """Build and return the ConfiguratorModel."""
        for feature in self._traverse(self.source_model.root):
            for question in _create_questions(feature):
                self.destination_model.add_question(question)

        operation = FMCoreFeatures()
        operation.execute(self.source_model)
        self.destination_model.set_core_features(
            [feature.name for feature in operation.get_result()])
        return self.destination_model

    def _traverse(self, feature: Feature) -> list[Feature]:
        """The features in the order of their questions: here, after the first child."""
        children = feature.get_children()
        if not children:
            return [feature]
        result = [*self._traverse(children[0]), feature]
        for child in children[1:]:
            result.extend(self._traverse(child))
        return result


def needs_z3(feature_model: FeatureModel) -> bool:
    """Whether the model says more than SAT can: typed features or arithmetic constraints."""
    return get_major_level(feature_model) is not MajorLevel.BOOLEAN


def _create_backend(feature_model: FeatureModel, solver: str) -> Any:
    if solver == 'auto':
        solver = 'z3' if needs_z3(feature_model) else 'pysat'
    # Imported here so that the optional flamapy-z3 is only needed by who uses it.
    if solver == 'z3':
        from flamapy.metamodels.configurator_metamodel.solver.z3_backend import (  # noqa: PLC0415
            Z3Backend)
        from flamapy.metamodels.z3_metamodel.transformations.fm_to_z3 import (  # noqa: PLC0415
            FmToZ3)
        return Z3Backend(FmToZ3(feature_model).transform())
    from flamapy.metamodels.configurator_metamodel.solver.pysat_backend import (  # noqa: PLC0415
        PySATBackend)
    from flamapy.metamodels.pysat_metamodel.transformations.fm_to_pysat import (  # noqa: PLC0415
        FmToPysat)
    return PySATBackend(FmToPysat(feature_model).transform())


def _create_questions(feature: Feature) -> list[Question]:
    """One question for the children that are decided one by one, and one for each group."""
    questions: list[Question] = []
    singles = Question(feature)
    for relation in feature.get_relations():
        if relation.is_group():
            question = Question(feature, relation)
            questions.append(question)
        else:
            question = singles
            if not singles.options:
                questions.append(singles)
        for child in relation.children:
            question.add_option(Option(child))
    return questions
