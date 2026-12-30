"""Unit tests for the :class:`Configure` operation.

``Configure`` is the façade that drives an interactive session: navigation
between questions, applying answers, constraint propagation (delegated to the
solver backend), undo, and status reporting.

The solver backend is replaced by a ``MagicMock`` so these tests isolate the
operation's own logic from any real SAT/SMT engine.  End-to-end behaviour with
real solvers lives in ``test_integration.py``.
"""
from unittest.mock import MagicMock

from flamapy.metamodels.fm_metamodel.models.feature_model import FeatureModel, FeatureType
from flamapy.metamodels.configurator_metamodel.operations.session import (
    Session,
    SessionOption,
    OptionStatus,
    SessionQuestion,
)
from flamapy.metamodels.configurator_metamodel.models import ConfiguratorModel, Option, Question
from flamapy.metamodels.configurator_metamodel.operations.configure import Configure

from tests._helpers import alternative, feature, mandatory, optional, or_group


# ---------------------------------------------------------------------------
# Local builders
# ---------------------------------------------------------------------------

def _model_with(*questions: SessionQuestion) -> Session:
    """Wrap pre-built questions in a session with a mock (no-op) backend."""
    session = Session(FeatureModel(questions[0].feature), MagicMock())
    for question in questions:
        session.add_question(question)
    backend = MagicMock()
    backend.propagate.return_value = {}
    backend.is_consistent.return_value = True
    backend.bounds.return_value = (None, None)
    session.solver_backend = backend
    return session


def _configure(session: Session, index: int = 0) -> Configure:
    session.current_question_index = index
    operation = Configure()
    operation._use(session)
    return operation


# ---------------------------------------------------------------------------
# execute / model binding
# ---------------------------------------------------------------------------

def test_each_execute_starts_another_session() -> None:
    model = ConfiguratorModel("Trip", questions=[
        Question("Trip", options=[Option("Guide"), Option("Insurance")])])
    before = model.to_dict()
    operation = Configure()
    assert operation.execute(model) is operation
    assert operation.configurator_model is model
    operation.start()
    assert operation.answer_question({"Guide": True})
    assert operation.get_result() == {"Guide": True, "Insurance": None}
    assert model.to_dict() == before
    operation.execute(model).start()
    assert operation.get_result() == {"Guide": None, "Insurance": None}
    assert not operation.session.history


# ---------------------------------------------------------------------------
# Decisions / configuration snapshots
# ---------------------------------------------------------------------------

def test_get_decisions_only_includes_decided_options(
    mock_configure: Configure, simple_session: Session
) -> None:
    simple_session.solver_backend.propagate.return_value = {"Child1": True}
    mock_configure.answer_question({"TypedFeat": 7})
    # Child1 is selected too, but the user did not decide it.
    assert simple_session.options_by_name["Child1"].status is OptionStatus.SELECTED
    assert mock_configure._get_decisions() == {"TypedFeat": 7}


def test_get_decisions_maps_deselected_to_false(
    mock_configure: Configure, simple_session: Session
) -> None:
    mock_configure.answer_question({"Child1": False})
    assert mock_configure._get_decisions() == {"Child1": False}


def test_get_result_includes_undecided_as_none(
    mock_configure: Configure, simple_session: Session
) -> None:
    simple_session.set_state("Child1", True)
    result = mock_configure.get_result()
    assert result["Child1"] is True
    assert result["TypedFeat"] is None  # undecided surfaces as None


# ---------------------------------------------------------------------------
# answer_question
# ---------------------------------------------------------------------------

def test_answer_question_success(
    mock_configure: Configure, simple_session: Session
) -> None:
    assert mock_configure.answer_question({"TypedFeat": 42}) is True
    option = simple_session.options_by_name["TypedFeat"]
    assert option.value == 42
    assert option.status is OptionStatus.SELECTED


def test_answer_question_records_history_before_applying(
    mock_configure: Configure, simple_session: Session
) -> None:
    mock_configure.answer_question({"TypedFeat": 42})
    # The snapshot was taken before the change, when there was no answer.
    assert simple_session.history[-1].answers == [None]


def test_answer_question_applies_implied_features(
    mock_configure: Configure, simple_session: Session
) -> None:
    """Features returned by the backend are applied to the model."""
    simple_session.solver_backend.propagate.return_value = {"Child1": True}
    mock_configure.answer_question({"TypedFeat": 5})
    assert simple_session.options_by_name["Child1"].status is OptionStatus.SELECTED


def test_answer_question_contradiction_rolls_back(
    mock_configure: Configure, simple_session: Session
) -> None:
    """An UNSAT answer (backend returns None) is reverted and reports False."""
    mock_configure.answer_question({"TypedFeat": 10})
    simple_session.solver_backend.is_consistent.return_value = False

    success = mock_configure.answer_question({"TypedFeat": 99})

    assert success is False
    assert simple_session.options_by_name["TypedFeat"].value == 10


def test_answer_question_on_last_question_advances_to_finished(
    mock_configure: Configure, simple_session: Session
) -> None:
    """Answering the final question moves the index past the end."""
    assert mock_configure.is_last_question()
    mock_configure.answer_question({"TypedFeat": 1})
    assert mock_configure.is_finished()


def test_answer_question_marks_parent_feature_selected() -> None:
    """When the current question's parent is itself an option, it is selected."""
    root = feature("Topping")
    child = feature("Salami")
    optional(root, child)
    question = SessionQuestion(root)
    question.add_option(SessionOption(child))

    model = _model_with(question)
    # Topping is an option of a later question, so nobody has decided it yet.
    pizza = feature("Pizza")
    optional(pizza, root)
    later = SessionQuestion(pizza)
    later.add_option(SessionOption(root))
    model.add_question(later)
    operation = _configure(model, index=0)

    operation.answer_question({"Salami": True})

    assert model.options_by_name["Topping"].status is OptionStatus.SELECTED


# ---------------------------------------------------------------------------
# undo_answer
# ---------------------------------------------------------------------------

def test_undo_restores_previous_configuration(
    mock_configure: Configure, simple_session: Session
) -> None:
    mock_configure.answer_question({"TypedFeat": 10})
    mock_configure.answer_question({"TypedFeat": 99})

    assert mock_configure.undo_answer() is True
    assert simple_session.options_by_name["TypedFeat"].value == 10


def test_undo_with_empty_history_returns_false(mock_configure: Configure) -> None:
    assert mock_configure.undo_answer() is False


# ---------------------------------------------------------------------------
# Navigation helpers
# ---------------------------------------------------------------------------

def test_is_first_question(mock_configure: Configure, simple_session: Session) -> None:
    simple_session.current_question_index = 0
    assert mock_configure.is_first_question()


def test_is_last_question(mock_configure: Configure, simple_session: Session) -> None:
    simple_session.current_question_index = len(simple_session.questions) - 1
    assert mock_configure.is_last_question()


def test_is_finished(mock_configure: Configure, simple_session: Session) -> None:
    simple_session.current_question_index = len(simple_session.questions)
    assert mock_configure.is_finished()


def test_next_question_skips_fully_resolved_questions() -> None:
    """A question whose options are already decided must be skipped."""
    # Q0: single boolean option, already selected -> no remaining choice.
    root0 = feature("Group0")
    child0 = feature("A")
    optional(root0, child0)
    q0 = SessionQuestion(root0)
    q0.add_option(SessionOption(child0))

    # Q1: single optional boolean option, undecided -> needs an answer.
    root1 = feature("Group1")
    child1 = feature("B")
    optional(root1, child1)
    q1 = SessionQuestion(root1)
    q1.add_option(SessionOption(child1))

    model = _model_with(q0, q1)
    model.set_state("A", True)  # resolve Q0's only option
    operation = _configure(model, index=-1)

    assert operation.next_question() is True
    assert model.current_question_index == 1  # skipped Q0


def test_next_question_returns_false_at_last_question() -> None:
    root = feature("Group")
    child = feature("A")
    optional(root, child)
    question = SessionQuestion(root)
    question.add_option(SessionOption(child))

    model = _model_with(question)
    operation = _configure(model, index=0)
    operation.answer_question({"A": True})

    assert operation.next_question() is False
    assert operation.is_finished()


def test_previous_question_keeps_the_answers() -> None:
    root0 = feature("Group0")
    child0 = feature("A")
    optional(root0, child0)
    q0 = SessionQuestion(root0)
    q0.add_option(SessionOption(child0))

    root1 = feature("Group1")
    child1 = feature("B")
    optional(root1, child1)
    q1 = SessionQuestion(root1)
    q1.add_option(SessionOption(child1))

    model = _model_with(q0, q1)
    operation = _configure(model, index=0)
    operation.answer_question({"A": True})
    operation.next_question()
    assert model.current_question_index == 1

    assert operation.previous_question() is True
    assert model.current_question_index == 0
    assert model.options_by_name["A"].status is OptionStatus.SELECTED


# ---------------------------------------------------------------------------
# get_possible_options filtering
# ---------------------------------------------------------------------------

def test_get_possible_options_filters_mandatory_boolean() -> None:
    """Mandatory boolean options are hidden; optional and typed ones remain."""
    parent = feature("Parent")
    opt_bool = feature("OptBool")
    mand_bool = feature("MandBool")
    mand_int = feature("MandInt", FeatureType.INTEGER)
    optional(parent, opt_bool)
    mandatory(parent, mand_bool)
    mandatory(parent, mand_int)

    question = SessionQuestion(parent)
    for child in (opt_bool, mand_bool, mand_int):
        question.add_option(SessionOption(child))

    model = _model_with(question)
    operation = _configure(model, index=0)

    names = {opt.name for opt in operation.get_possible_options()}
    assert names == {"OptBool", "MandInt"}
    assert "MandBool" not in names  # mandatory + boolean is auto-selected


def test_get_possible_options_excludes_already_decided() -> None:
    parent = feature("Parent")
    opt_a = feature("A")
    opt_b = feature("B")
    optional(parent, opt_a)
    optional(parent, opt_b)
    question = SessionQuestion(parent)
    question.add_option(SessionOption(opt_a))
    question.add_option(SessionOption(opt_b))

    model = _model_with(question)
    model.solver_backend.propagate.return_value = {"A": True}  # forced -> should drop out
    operation = _configure(model, index=0)

    names = {opt.name for opt in operation.get_possible_options()}
    assert names == {"B"}


# ---------------------------------------------------------------------------
# get_current_question_type
# ---------------------------------------------------------------------------

def test_question_type_alternative() -> None:
    parent = feature("Size")
    relation = alternative(parent, [feature("Normal"), feature("Big")])
    operation = _configure(_model_with(SessionQuestion(parent, relation)), index=0)
    assert operation.get_current_question_type() == "alternative"


def test_question_type_or() -> None:
    parent = feature("Topping")
    relation = or_group(parent, [feature("Salami"), feature("Ham"), feature("Mozzarella")])
    operation = _configure(_model_with(SessionQuestion(parent, relation)), index=0)
    assert operation.get_current_question_type() == "or"


def test_question_type_optional_fallback() -> None:
    parent = feature("Pizza")
    optional(parent, feature("CheesyCrust"))
    operation = _configure(_model_with(SessionQuestion(parent)), index=0)
    assert operation.get_current_question_type() == "optional"


# ---------------------------------------------------------------------------
# get_current_status
# ---------------------------------------------------------------------------

def test_get_current_status_shape(mock_configure: Configure) -> None:
    status = mock_configure.get_current_status()
    for key in (
        "currentQuestion",
        "currentQuestionType",
        "currentQuestionIndex",
        "isLastQuestion",
        "possibleOptions",
    ):
        assert key in status, f"missing key: {key}"
    assert isinstance(status["possibleOptions"], list)


def test_get_current_status_option_entries(mock_configure: Configure) -> None:
    status = mock_configure.get_current_status()
    for entry in status["possibleOptions"]:
        assert {"id", "name", "featureType"} <= set(entry)
        assert isinstance(entry["featureType"], FeatureType)
