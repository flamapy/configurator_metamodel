from collections.abc import Iterator
from contextlib import contextmanager

from flamapy.core.models.language_level import MajorLevel
from flamapy.metamodels.configurator_metamodel.models.attributes import get_names_of_terms
from flamapy.metamodels.configurator_metamodel.solver.backend import SolverBackend
from flamapy.metamodels.configurator_metamodel.solver.pysat_backend import PySATBackend
from flamapy.metamodels.fm_metamodel.models.feature_model import FeatureModel
from flamapy.metamodels.fm_metamodel.operations.fm_language_level import get_major_level

_FOR_THE_USER = {'question', 'option', 'desc', 'topics', 'profiles'}


def needs_z3(feature_model: FeatureModel) -> bool:
    """Whether the model says more than SAT can: typed features or arithmetic constraints."""
    return get_major_level(feature_model) is not MajorLevel.BOOLEAN


def create_backend(feature_model: FeatureModel, solver: str) -> SolverBackend:
    """The backend 'pysat' or 'z3', or with 'auto' the one that the model needs."""
    if solver == 'auto':
        solver = 'z3' if needs_z3(feature_model) else 'pysat'
    # Imported here so that the optional flamapy-z3 is only needed by who uses it.
    if solver == 'z3':
        from flamapy.metamodels.configurator_metamodel.solver.z3_backend import (  # noqa: PLC0415
            Z3Backend)
        from flamapy.metamodels.z3_metamodel.transformations.fm_to_z3 import (  # noqa: PLC0415
            FmToZ3)
        with _without_texts(feature_model):
            return Z3Backend(FmToZ3(feature_model).transform())
    from flamapy.metamodels.pysat_metamodel.transformations.fm_to_pysat import (  # noqa: PLC0415
        FmToPysat)
    return PySATBackend(FmToPysat(feature_model).transform())


@contextmanager
def _without_texts(feature_model: FeatureModel) -> Iterator[None]:
    """Leave out of the features, for a while, the attributes that are only for the user.

    Z3 would get a constraint for each one, and in Safari the long texts overflow its stack. The
    ones that a constraint names stay.
    """
    named = {name for constraint in feature_model.get_constraints()
             for name in get_names_of_terms(constraint.ast.root)}
    attributes = {feature: feature.get_attributes() for feature in feature_model.get_features()}
    try:
        for feature, all_of_them in attributes.items():
            feature.set_attributes([
                attribute for attribute in all_of_them
                if attribute.name.partition('.')[0] not in _FOR_THE_USER
                or not named.isdisjoint({attribute.name, f'{feature.name}.{attribute.name}'})])
        yield
    finally:
        for feature, all_of_them in attributes.items():
            feature.set_attributes(all_of_them)
