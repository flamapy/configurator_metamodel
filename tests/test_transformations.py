"""Unit tests for the FeatureModel -> ConfiguratorModel transformer.

These tests use the real ``Pizzas.uvl`` model and assert the question ordering
(each feature before its children), the structural invariants, and the
pre-selection of core features.
"""
from pathlib import Path

import pytest

from flamapy.core.discover import DiscoverMetamodels
from flamapy.core.exceptions import FlamaException
from flamapy.metamodels.configurator_metamodel.models import Profile
from flamapy.metamodels.fm_metamodel.models.feature_model import FeatureModel
from flamapy.metamodels.fm_metamodel.transformations import UVLReader
from flamapy.metamodels.configurator_metamodel.operations import Configure, OptionStatus, Session
from flamapy.metamodels.configurator_metamodel.solver.pysat_backend import PySATBackend
from flamapy.metamodels.configurator_metamodel.transformation.fm_to_configurator import (
    FmToConfigurator,
)
from flamapy.metamodels.configurator_metamodel.transformation.fm_to_configurator_pre_order import (
    FmToConfiguratorPreOrder,
)

from tests.conftest import PIZZAS_UVL, requires_z3


def _create_session(feature_model: FeatureModel, solver: str = "pysat") -> Session:
    operation = Configure(solver=solver).execute(FmToConfigurator(feature_model).transform())
    assert operation.session is not None
    return operation.session


# ---------------------------------------------------------------------------
# Extension metadata
# ---------------------------------------------------------------------------

def test_extensions() -> None:
    assert FmToConfigurator.get_source_extension() == "fm"
    assert FmToConfigurator.get_destination_extension() == "configurator_metamodel"


def test_pre_order_is_another_name() -> None:
    """The name of 2.x still works, and it is not a second transformation to discover."""
    assert FmToConfiguratorPreOrder is FmToConfigurator
    transformations = DiscoverMetamodels().get_transformations_m2m()
    assert [t for t in transformations
            if t.get_destination_extension() == "configurator_metamodel"] == [FmToConfigurator]


# ---------------------------------------------------------------------------
# Question ordering
# ---------------------------------------------------------------------------

def test_question_ordering() -> None:
    fm = UVLReader(PIZZAS_UVL).transform()
    session = _create_session(fm)
    assert [q.name for q in session.questions] == ["Pizza", "Topping", "Size", "Dough"]


def _read(tmp_path: Path, uvl: str) -> FeatureModel:
    path = tmp_path / "model.uvl"
    path.write_text(uvl)
    return UVLReader(str(path)).transform()


def test_order_sorts_siblings_as_options_and_as_questions(tmp_path: Path) -> None:
    """Whatever their relations are. The ones without a number go last, in the model order."""
    session = _create_session(_read(tmp_path, """features
    Car
        mandatory
            Engine {order 3}
                alternative
                    Diesel {order 2}
                    Electric {order 1.5}
                    Hybrid {order 'first'}
            Colour {order true}
                or
                    Red
                    Blue
        optional
            Extras {order -1}
                optional
                    Sunroof
            Towbar
"""))
    assert [(question.name, [option.name for option in question.options])
            for question in session.questions] == [
        ("Car", ["Extras", "Engine", "Colour", "Towbar"]),
        ("Extras", ["Sunroof"]),
        ("Engine", ["Electric", "Diesel", "Hybrid"]),
        ("Colour", ["Red", "Blue"]),
    ]


# ---------------------------------------------------------------------------
# Texts and topics
# ---------------------------------------------------------------------------

def test_texts_and_topics_come_from_the_attributes(tmp_path: Path) -> None:
    session = _create_session(_read(tmp_path, """features
    Kernel
        mandatory
            Security {question 'How safe?', option 'Safety', desc 'Slower', topics ['a', 'b']}
                alternative
                    High {option 'Very safe', topics 'a'}
                    Low
            Net {option 'Network'}
                or
                    Wifi
                    Wired
"""))
    kernel, security, net = session.questions
    assert (security.title, security.label, security.description, security.topics) == (
        "How safe?", "Safety", "Slower", ["a", "b"])
    assert (net.title, net.label, net.description, net.topics) == ("Network", "Network", None, [])
    assert kernel.title == kernel.label == "Kernel"
    high, low = security.options
    assert (high.label, high.description, high.topics) == ("Very safe", None, ["a"])
    assert (low.label, low.topics) == ("Low", [])


@requires_z3
def test_z3_does_not_get_the_texts_for_the_user(tmp_path: Path) -> None:
    source = _read(tmp_path, """features
    R {desc 'About R', profiles {p {title 'P', first ['A']}}}
        mandatory
            Integer N {option 'Number', price 5}
            A {desc 'yes', topics ['t']}
constraints
    A.desc == 'yes'
    N > sum(price)
""")
    before = [list(feature.get_attributes()) for feature in source.get_features()]
    session = _create_session(source, "z3")
    assert set(session.solver_backend._z3_model.attributes) == {"desc", "price"}
    assert session.solver_backend.is_consistent({"N": 6})
    assert not session.solver_backend.is_consistent({"N": 5})
    assert [feature.get_attributes() for feature in source.get_features()] == before
    assert session.options_by_name["N"].label == "Number"


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

def _read_profiles(tmp_path: Path, profiles: str) -> dict[str, Profile]:
    profiles_of_the_model = FmToConfigurator(_read(tmp_path, f"""features
    Kernel {{profiles {{{profiles}}}}}
        optional
            Net {{topics ['net', 'io']}}
            "Lock down"
            Integer Cores
""")).transform().profiles
    return {profile.name: profile for profile in profiles_of_the_model}


def test_profiles_are_nested_attributes_of_the_root(tmp_path: Path) -> None:
    profiles = _read_profiles(tmp_path, """
        security {title 'Security engineer', desc 'Safe', first ['Lock down', 'net'], last 'io',
                  skip ['Cores'], values {"Lock down" true, Cores 4}},
        plain {}""")
    assert profiles == {
        "security": Profile(
            "security", "Security engineer", "Safe", first=["Lock down", "net"], last=["io"],
            skip=["Cores"], values={"Lock down": True, "Cores": 4}),
        "plain": Profile("plain", "plain"),
    }


@pytest.mark.parametrize("profile, message", [
    ("first ['Nte']", "does not have: Nte"),
    ("skip ['net', 'topic']", "does not have: topic"),
    ("values {net true}", "does not have: net"),  # a topic has no value
    ("frist ['Net']", "unknown fields: frist"),
])
def test_a_wrong_profile_is_an_error(tmp_path: Path, profile: str, message: str) -> None:
    with pytest.raises(FlamaException, match=message):
        _read_profiles(tmp_path, f"bad {{{profile}}}")


# ---------------------------------------------------------------------------
# Structural invariants
# ---------------------------------------------------------------------------

def test_only_parent_features_become_questions() -> None:
    """Every question corresponds to a feature that actually has children."""
    fm = UVLReader(PIZZAS_UVL).transform()
    session = _create_session(fm)
    for question in session.questions:
        assert question.feature.get_children(), f"{question.name} has no children"
        assert len(question.options) == len(question.feature.get_children())


def test_options_indexed_by_name() -> None:
    fm = UVLReader(PIZZAS_UVL).transform()
    session = _create_session(fm)
    for leaf in ("Salami", "Ham", "Mozzarella", "Normal", "Big", "Neapolitan"):
        assert leaf in session.options_by_name


def test_default_backend_is_pysat() -> None:
    fm = UVLReader(PIZZAS_UVL).transform()
    session = _create_session(fm)  # default solver
    assert isinstance(session.solver_backend, PySATBackend)


# ---------------------------------------------------------------------------
# Core feature pre-selection
# ---------------------------------------------------------------------------

def test_core_boolean_features_are_preselected() -> None:
    """Mandatory features common to every configuration start SELECTED."""
    fm = UVLReader(PIZZAS_UVL).transform()
    session = _create_session(fm)
    for core in ("Topping", "Size", "Dough"):
        assert session.options_by_name[core].status is OptionStatus.SELECTED


def test_non_core_features_remain_undecided() -> None:
    fm = UVLReader(PIZZAS_UVL).transform()
    session = _create_session(fm)
    assert session.options_by_name["CheesyCrust"].status is OptionStatus.UNDECIDED
    assert session.options_by_name["Salami"].status is OptionStatus.UNDECIDED
