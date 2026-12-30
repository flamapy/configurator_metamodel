"""Unit tests for the state of a session.

Covers :class:`Session`, :class:`SessionQuestion`, :class:`SessionOption` and the
:data:`OptionStatus` enumeration defined in
``flamapy.metamodels.configurator_metamodel.operations.session``.

The session is a passive, stateful data structure: it holds questions and
options and exposes ``set_state`` as the single mutation entry point.  These
tests pin down that contract.
"""
from unittest.mock import MagicMock

from flamapy.metamodels.fm_metamodel.models.feature_model import Feature, FeatureModel, FeatureType
from flamapy.metamodels.configurator_metamodel.operations.session import (
    Session,
    SessionOption,
    OptionStatus,
    SessionQuestion,
)


# ---------------------------------------------------------------------------
# OptionStatus enumeration
# ---------------------------------------------------------------------------

def test_option_status_members() -> None:
    """The enum must expose exactly the three documented states."""
    assert {s.name for s in OptionStatus} == {"SELECTED", "DESELECTED", "UNDECIDED"}


# ---------------------------------------------------------------------------
# Option
# ---------------------------------------------------------------------------

def test_option_initial_state() -> None:
    """A fresh option starts UNDECIDED with no value and keeps its feature ref."""
    feat = Feature("Salami", feature_type=FeatureType.BOOLEAN)
    option = SessionOption(feat)
    assert option.name == "Salami"
    assert option.status is OptionStatus.UNDECIDED
    assert option.value is None
    assert option.feature is feat


def test_option_str_contains_name_status_and_value() -> None:
    option = SessionOption(Feature("Big", feature_type=FeatureType.BOOLEAN))
    text = str(option)
    assert "Big" in text
    assert "UNDECIDED" in text


# ---------------------------------------------------------------------------
# Question
# ---------------------------------------------------------------------------

def test_question_initial_state() -> None:
    feat = Feature("Size", feature_type=FeatureType.BOOLEAN)
    question = SessionQuestion(feat)
    assert question.name == "Size"
    assert question.options == []
    assert question.feature is feat


def test_question_add_option_appends() -> None:
    question = SessionQuestion(Feature("Size", feature_type=FeatureType.BOOLEAN))
    opt_a = SessionOption(Feature("Normal", feature_type=FeatureType.BOOLEAN))
    opt_b = SessionOption(Feature("Big", feature_type=FeatureType.BOOLEAN))
    question.add_option(opt_a)
    question.add_option(opt_b)
    assert question.options == [opt_a, opt_b]


def test_question_str_contains_name() -> None:
    assert "Size" in str(SessionQuestion(Feature("Size", feature_type=FeatureType.BOOLEAN)))


# ---------------------------------------------------------------------------
# Session — construction
# ---------------------------------------------------------------------------

def test_initial_session_state() -> None:
    backend = MagicMock()
    session = Session(FeatureModel(Feature("Root")), backend)
    assert session.questions == []
    assert session.options_by_name == {}
    assert session.current_question_index == -1
    assert session.history == []
    assert session.solver_backend is backend


# ---------------------------------------------------------------------------
# Session — add_question / options_by_name index
# ---------------------------------------------------------------------------

def test_add_question_indexes_every_option(simple_session: Session) -> None:
    assert "Child1" in simple_session.options_by_name
    assert "TypedFeat" in simple_session.options_by_name
    assert simple_session.options_by_name["Child1"].feature.name == "Child1"


def test_add_question_appends_to_questions_list() -> None:
    session = Session(FeatureModel(Feature("Root")), MagicMock())
    question = SessionQuestion(Feature("Root", feature_type=FeatureType.BOOLEAN))
    session.add_question(question)
    assert session.questions == [question]


# ---------------------------------------------------------------------------
# Session — set_state semantics
# ---------------------------------------------------------------------------

def test_set_state_true_marks_selected(simple_session: Session) -> None:
    simple_session.set_state("Child1", True)
    option = simple_session.options_by_name["Child1"]
    assert option.status is OptionStatus.SELECTED
    assert option.value is True


def test_set_state_false_marks_deselected(simple_session: Session) -> None:
    simple_session.set_state("Child1", False)
    option = simple_session.options_by_name["Child1"]
    assert option.status is OptionStatus.DESELECTED
    assert option.value is False


def test_set_state_typed_value_marks_selected(simple_session: Session) -> None:
    """A non-bool, non-None value selects the option and stores the value."""
    simple_session.set_state("TypedFeat", 100)
    option = simple_session.options_by_name["TypedFeat"]
    assert option.status is OptionStatus.SELECTED
    assert option.value == 100


def test_set_state_none_resets_to_undecided(simple_session: Session) -> None:
    simple_session.set_state("Child1", True)
    simple_session.set_state("Child1", None)
    option = simple_session.options_by_name["Child1"]
    assert option.status is OptionStatus.UNDECIDED
    assert option.value is None


def test_set_state_overwrites_existing_value(simple_session: Session) -> None:
    """Re-assigning must update the value (needed for undo / re-configuration)."""
    simple_session.set_state("TypedFeat", 100)
    simple_session.set_state("TypedFeat", 50)
    assert simple_session.options_by_name["TypedFeat"].value == 50


def test_set_state_unknown_feature_is_silently_ignored(
    simple_session: Session,
) -> None:
    """Unknown names (e.g. the abstract root) must not raise."""
    simple_session.set_state("NonExistent", True)  # must not raise
    assert "NonExistent" not in simple_session.options_by_name


def test_model_str_renders_questions(simple_session: Session) -> None:
    # __str__ delegates to the questions list repr.
    assert str(simple_session) == str(simple_session.questions)
