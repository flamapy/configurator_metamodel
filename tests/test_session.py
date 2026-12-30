"""Behaviour of a whole configuration session, with the real solvers.

They follow the usability criteria for configurators of Lubos et al. (VARIABILITY 2026): only
relevant questions, no invalid results, answers that can be changed, and explanations.
"""
import random
import re
from itertools import product
from typing import Any, Optional

import pytest

from flamapy.core.exceptions import FlamaException
from flamapy.metamodels.configurator_metamodel.operations import Configure, OrderPolicy, Session
from flamapy.metamodels.configurator_metamodel.solver import needs_z3
from flamapy.metamodels.configurator_metamodel.transformation import FmToConfigurator
from flamapy.metamodels.fm_metamodel.transformations import UVLReader

from tests._helpers import ChildrenFirst
from tests.conftest import HAS_Z3, PIZZAS_TYPED_UVL, PIZZAS_UVL, requires_z3

SOLVERS = ["pysat", pytest.param("z3", marks=requires_z3)]


class First(OrderPolicy):
    """Asks first about these features, and then follows the model."""

    def __init__(self, *names: str) -> None:
        self.names = names

    def arrange(self, session: Session) -> list[int]:
        names = [question.name for question in session.questions]
        return sorted(range(len(names)), key=lambda index: (
            self.names.index(names[index]) if names[index] in self.names else len(self.names)))


class Shuffled(OrderPolicy):
    def __init__(self, seed: int) -> None:
        self.seed = seed

    def arrange(self, session: Session) -> list[int]:
        return random.Random(self.seed).sample(
            range(len(session.questions)), len(session.questions))


@pytest.fixture
def session(tmp_path: Any) -> Any:
    def create(uvl: str, solver: str = "pysat",
               order: Optional[OrderPolicy] = None, profile: Optional[str] = None) -> Configure:
        path = tmp_path / "model.uvl"
        path.write_text(uvl)
        operation = Configure(order, profile, solver).execute(
            FmToConfigurator(UVLReader(str(path)).transform()).transform())
        operation.start()
        return operation
    return create


def _question(operation: Configure) -> Optional[str]:
    return None if operation.is_finished() else operation.get_current_question().name


def _names(options: list[dict[str, Any]]) -> list[str]:
    return [option["name"] for option in options]


NESTED = """features
    Root
        optional
            A
            B
                alternative
                    B1
                        optional
                            B11
                    B2
                    B3
            C
"""

CLASH = """features
    R
        optional
            A
            B
            C
        mandatory
            M
                alternative
                    M1
                    M2
            N
                or
                    N1
                    N2
constraints
    A => !B
    C => M2
    N1 => M1
"""


# --- Only relevant questions (flamapy.conf#2) --------------------------------------------

@pytest.mark.parametrize("solver", SOLVERS)
def test_children_are_asked_only_after_selecting_their_parent(session: Any, solver: str) -> None:
    operation = session(NESTED, solver)
    assert _question(operation) == "Root"
    assert operation.answer_question({"A": True})
    assert operation.is_finished()  # nothing about the children of B
    assert operation.get_summary() == {
        "isComplete": True, "undecided": ["B", "C", "B1", "B2", "B3", "B11"], "isValidAsIs": True}

    operation = session(NESTED, solver)
    operation.answer_question({"B": True})
    operation.next_question()
    assert _question(operation) == "B"
    operation.answer_question({"B2": True})
    assert operation.is_finished()  # and nothing about the children of B1


def test_questions_before_their_parent_can_be_skipped(session: Any) -> None:
    operation = session(NESTED.replace("alternative", "optional"), order=ChildrenFirst())
    assert _question(operation) == "B1"
    while not operation.is_finished():
        assert operation.answer_question({})
        operation.next_question()
    assert not any(operation.get_result().values())


# --- Order of the questions --------------------------------------------------------------

KERNEL = """features
    Kernel
        mandatory
            Arch
                alternative
                    X86
                    ARM
        optional
            Security
                optional
                    LSM
                        alternative
                            SELinux
                            AppArmor
                    Lockdown
constraints
    SELinux => X86
"""


def test_a_policy_decides_the_order_and_not_the_result(session: Any) -> None:
    wanted = {"X86", "Security", "LSM", "SELinux"}
    asked, results = [], []
    for order in (None, First("LSM", "Security")):
        operation = session(KERNEL, order=order)
        asked.append([])
        while not operation.is_finished():
            asked[-1].append(_question(operation))
            names = _names(operation.get_current_status()["possibleOptions"])
            assert operation.answer_question({name: True for name in names if name in wanted})
            operation.next_question()
        results.append(operation.get_result())
    # SELinux settles Security and X86, so there is nothing to ask about Kernel and Arch.
    assert asked == [["Kernel", "Arch", "Security", "LSM"], ["LSM", "Security"]]
    assert results[0] == results[1]


def test_answering_before_the_parent_selects_it(session: Any) -> None:
    operation = session(KERNEL, order=First("LSM"))
    assert operation.answer_question({"AppArmor": True})
    result = operation.get_result()
    assert result["LSM"] is result["Security"] is True
    # It was given first, so it stays when the user leaves its parent out later.
    operation.go_to(0)
    assert operation.answer_question({})
    assert operation.get_result()["AppArmor"] is True


def test_a_group_before_its_parent_can_be_skipped(session: Any) -> None:
    """It comes back only if the parent is selected later."""
    order = First("LSM", "Security")
    operation = session(KERNEL, order=order)
    asked = []
    while not operation.is_finished() and len(asked) < 10:
        asked.append(_question(operation))
        assert operation.answer_question({"X86": True} if asked[-1] == "Arch" else {})
        operation.next_question()
    assert asked == ["LSM", "Security", "Kernel", "Arch"]

    operation = session(KERNEL, order=order)
    operation.answer_question({})
    operation.next_question()
    operation.answer_question({"LSM": True})
    assert operation.get_pending_questions()[0] == operation.session.question_of(
        "SELinux")
    assert not operation.finish()


def test_the_answer_given_first_stays(session: Any) -> None:
    """Whatever the place of its question is."""
    operation = session(KERNEL, order=First("LSM"))
    operation.answer_question({"AppArmor": True})
    operation.answer_question({"ARM": True})
    operation.answer_question({"SELinux": True})  # a change of the first answer
    assert operation.feedback.removed == {"ARM": True}
    assert operation.get_result()["X86"] is True

    operation = session(KERNEL)
    operation.answer_question({"Security": True, "LSM": True, "SELinux": True})
    assert not operation.answer_question({"ARM": True})
    assert operation.feedback.conflict == {"SELinux": True, "ARM": True}
    assert operation.get_result()["SELinux"] is True


# --- Profiles ----------------------------------------------------------------------------

PROFILES = """features
    Kernel {profiles {
            security {first ['security'], last ['embedded'], skip ['debug'],
                      values {Lockdown true, Trace false}},
            embedded {first ['Size', 'embedded']},
            strict {values {SELinux true, ARM true}}}}
        mandatory
            Arch
                alternative
                    X86
                    ARM
            Size {topics ['embedded']}
                alternative
                    Small
                    Large
        optional
            Security {topics ['security']}
                optional
                    LSM
                        alternative
                            SELinux
                            AppArmor
                    Lockdown
            Debug {topics ['debug']}
                or
                    Trace
                    Log
            Net
                or
                    Wifi
                    Wired
constraints
    SELinux => X86
    Lockdown => !Trace
"""


def _run(operation: Configure, wanted: set[str]) -> list[str]:
    """Choose what is wanted in each question, and return the questions."""
    asked: list[str] = []
    while not operation.is_finished():
        assert len(asked) < 20, asked
        asked.append(operation.get_current_question().name)
        names = _names(operation.get_current_status()["possibleOptions"])
        assert operation.answer_question({name: True for name in names if name in wanted})
        operation.next_question()
    return asked


def test_profiles_ask_in_their_order_and_reach_the_same_configuration(session: Any) -> None:
    wanted = {"X86", "Large", "Security", "LSM", "AppArmor", "Lockdown", "Net", "Wifi"}
    asked, results = {}, []
    for profile in (None, "security", "embedded"):
        operation = session(PROFILES, profile=profile)
        asked[profile] = _run(operation, wanted)
        operation.complete()
        results.append(operation.get_result())
    assert asked == {
        None: ["Kernel", "Arch", "Size", "Security", "LSM", "Net"],
        "security": ["Security", "LSM", "Kernel", "Arch", "Net", "Size"],
        "embedded": ["Size", "Kernel", "Arch", "Security", "LSM", "Net"],
    }
    assert results[0] == results[1] == results[2]


def test_a_profile_does_not_ask_what_it_skips(session: Any) -> None:
    operation = session(PROFILES, profile="security")
    operation.go_to(0)
    status = operation.get_current_status()
    assert set(_names(status["possibleOptions"] + status["lockedOptions"])) == {"Security", "Net"}
    assert operation.get_result()["Trace"] is False


def test_the_values_of_a_profile_can_be_changed(session: Any) -> None:
    operation = session(PROFILES, profile="security")
    assert operation.get_result()["Lockdown"] is True
    assert not operation.session.history  # there is nothing to undo
    status = operation.get_current_status()
    assert (status["currentQuestion"], status["isAnswered"]) == ("Security", True)
    assert [option["value"] for option in status["possibleOptions"]] == [None, True]
    assert operation.answer_question({"LSM": True})
    assert operation.get_result()["Lockdown"] is None
    assert operation.get_result()["Trace"] is False  # it is not asked, so it stays
    assert operation.undo_answer()
    assert operation.get_result()["Lockdown"] is True


def test_what_a_profile_decides_without_asking_stays(session: Any) -> None:
    operation = session(PROFILES, profile="security")
    assert operation.answer_question({})  # Security, without Lockdown: Trace is possible again
    assert operation.get_result()["Lockdown"] is None
    assert operation.get_result()["Trace"] is False
    assert operation.load({"Net": True, "Wired": True, "Debug": True, "Trace": True}) == {
        "Trace": True}
    result = operation.get_result()
    assert (result["Wired"], result["Debug"], result["Trace"]) == (True, True, False)


def test_the_closest_list_wins(session: Any) -> None:
    """Debug is skipped, but not Trace, which goes first."""
    uvl = PROFILES.replace("first ['security']", "first ['Trace']").replace(", Trace false", "")
    operation = session(uvl.replace("Lockdown => !Trace", "Trace => Debug"), profile="security")
    operation.answer_question({})
    asked = _run(operation, {"X86", "Large", "Trace"})
    assert "Security" in asked
    model = operation.session
    assert model.questions[operation._sequence[0]].name == "Debug"


@pytest.mark.parametrize("solver", SOLVERS)
def test_a_skipped_choice_is_left_to_complete(session: Any, solver: str) -> None:
    uvl = PROFILES.replace("skip ['debug']", "skip ['debug', 'Arch']")
    operation = session(uvl, solver, profile="security")
    assert "Arch" not in _run(operation, {"Large"})
    assert not operation.get_summary()["isValidAsIs"]
    assert operation.complete()
    result = operation.get_result()
    assert result["X86"] is not result["ARM"]
    assert operation.get_summary()["isValidAsIs"]


def test_a_value_does_not_count_as_asking_the_user(session: Any) -> None:
    """The profile gives a value in the question about LSM, and LSM still goes first."""
    uvl = PROFILES.replace("first ['security']", "first ['LSM']")
    operation = session(uvl, profile="security")
    assert _question(operation) == "LSM"
    operation.answer_question({"AppArmor": True})
    # The first answer to a question with values is newer than the ones before it.
    assert operation.answer_question({"Lockdown": True})
    assert operation.get_result()["AppArmor"] is True


def test_the_values_that_do_not_fit_are_reported(session: Any) -> None:
    operation = session(PROFILES, profile="strict")
    assert operation.get_result()["ARM"] is True
    fresh = Configure(profile="strict").execute(FmToConfigurator(
        operation.session.feature_model).transform())
    assert fresh.start() == {"SELinux": True}


def test_an_unknown_profile_is_an_error(session: Any) -> None:
    with pytest.raises(FlamaException, match="no profile 'secure'.*security, embedded, strict"):
        session(PROFILES, profile="secure")


# --- Hidden features ---------------------------------------------------------------------

TRIP = """features
    Trip
        mandatory
            Kind
                alternative
                    Beach
                    City
                    Mountain
        optional
            Tour {hidden, question 'Which tour?'}
                alternative
                    Bus
                    Walk
            Insurance
constraints
    Tour <=> (Beach | City)
"""


@pytest.mark.parametrize("solver", SOLVERS)
def test_a_hidden_feature_follows_from_the_constraints(session: Any, solver: str) -> None:
    operation = session(TRIP, solver)
    status = operation.get_current_status()
    assert _names(status["possibleOptions"] + status["lockedOptions"]) == ["Insurance"]
    operation.answer_question({"Insurance": True})
    operation.next_question()
    operation.answer_question({"City": True})
    assert operation.feedback.effects == []
    operation.next_question()
    assert operation.get_current_status()["title"] == "Which tour?"
    operation.answer_question({"Walk": True})
    assert operation.is_finished()
    assert [step["selected"] for step in operation.get_progress()] == [
        ["Insurance"], ["City"], ["Walk"]]

    operation.go_to(1)
    assert operation.answer_question({"Mountain": True})  # nothing about the tour now
    assert operation.feedback.removed == {"Walk": True}
    assert operation.is_finished()
    assert operation.get_result()["Tour"] is False


def test_a_question_of_a_hidden_feature_never_goes_before_what_decides_it(session: Any) -> None:
    """Answering it would choose, without saying so, the options that it depends on."""
    uvl = """features
    Trip
        mandatory
            Kind
                or
                    Beach
                    City
        optional
            Tour {hidden}
                alternative
                    Bus
                    Walk
constraints
    Tour <=> City
"""
    operation = session(uvl, order=First("Tour"))
    assert _question(operation) == "Kind"
    assert operation.answer_question({"Beach": True})
    assert not operation.next_question()
    assert operation.go_to(operation.session.question_of("City"))
    assert operation.answer_question({"City": True})
    assert operation.next_question()
    assert _question(operation) == "Tour"


def test_hidden_features_are_not_decisions_after_loading(session: Any) -> None:
    first = session(TRIP)
    first.answer_question({"City": True})
    first.complete()
    result = first.get_result()
    assert result["Tour"] is True

    second = session(TRIP)
    assert second.load(result) == {}
    assert second.get_result() == result
    second.go_to(second.session.question_of("City"))
    assert second.answer_question({"Mountain": True})
    assert second.load({"Mountain": True, "Tour": True}) == {"Tour": True}


def test_a_group_with_hidden_options_can_be_answered(session: Any) -> None:
    uvl = ("features\n    R\n        alternative\n            A\n            B {hidden}\n"
           "        optional\n            C\nconstraints\n    C => B\n")
    operation = session(uvl)
    while not operation.is_finished():
        assert "B" not in _names(operation.get_current_status()["possibleOptions"])
        names = _names(operation.get_current_status()["possibleOptions"])
        assert operation.answer_question({name: True for name in names if name == "C"} or
                                         {names[0]: True})
        operation.next_question()
    assert operation.get_summary()["isComplete"]


@requires_z3
def test_a_hidden_number_is_calculated(session: Any) -> None:
    operation = session("features\n    R\n        mandatory\n            Integer Users\n"
                        "            Integer Licenses {hidden}\nconstraints\n"
                        "    Users > 0\n    Licenses == Users * 2\n", "z3")
    assert _names(operation.get_current_status()["possibleOptions"]) == ["Users"]
    assert operation.answer_question({"Users": 3})
    assert operation.is_finished()
    assert not operation.get_summary()["isValidAsIs"]  # it has no value yet
    assert operation.complete()
    assert operation.get_result() == {"Users": 3, "Licenses": 6}
    assert operation.get_summary()["isValidAsIs"]
    assert not operation.complete()


# --- Groups ------------------------------------------------------------------------------

GROUPS = """features
    Phone
        mandatory
            Screen
                alternative
                    LCD
                    OLED
                optional
                    Notch
        [1..2]
            Red
            Blue
            Green
"""


@pytest.mark.parametrize("solver", SOLVERS)
def test_each_group_is_a_question_with_its_limits(session: Any, solver: str) -> None:
    operation = session(GROUPS, solver)
    status = operation.get_current_status()
    assert (status["currentQuestionType"], status["minimum"], status["maximum"]) == (
        "cardinality", 1, 2)

    assert not operation.answer_question({})
    assert operation.feedback.problem == "too_few"
    assert not operation.answer_question({"Red": True, "Blue": True, "Green": True})
    assert operation.feedback.problem == "too_many"
    assert not any(operation.get_result()[name] for name in ("Red", "Blue", "Green"))
    assert operation.answer_question({"Red": True, "Blue": True})

    operation.next_question()
    assert operation.get_current_question_type() == "alternative"
    assert _names(operation.get_current_status()["possibleOptions"]) == ["LCD", "OLED"]
    operation.answer_question({"LCD": True})
    operation.next_question()
    assert operation.get_current_question_type() == "optional"
    assert _names(operation.get_current_status()["possibleOptions"]) == ["Notch"]


# --- Undecided options -------------------------------------------------------------------

def test_options_that_are_not_chosen_stay_undecided_until_the_solver_decides(session: Any) -> None:
    operation = session(CLASH)
    operation.answer_question({"A": True})
    result = operation.get_result()
    assert result["B"] is False      # the solver excludes it: A => !B
    assert result["C"] is None       # nothing decides it
    configuration = operation.get_configuration()
    assert configuration.is_user_decision("A")
    assert configuration.get_provenance("B") == "propagated"


def test_a_configuration_can_need_completion(session: Any) -> None:
    operation = session("features\n    R\n        optional\n            A\n            B\n"
                        "            C\nconstraints\n    A => (B | C)\n")
    operation.answer_question({"A": True})
    summary = operation.get_summary()
    assert summary["isComplete"] and not summary["isValidAsIs"]
    assert operation.complete()
    assert operation.get_summary() == {"isComplete": True, "undecided": [], "isValidAsIs": True}
    assert not operation.complete()


# --- Explanations ------------------------------------------------------------------------

@pytest.mark.parametrize("solver", SOLVERS)
def test_effects_say_what_was_forced_and_why(session: Any, solver: str) -> None:
    operation = session(CLASH, solver)
    operation.answer_question({"C": True})
    effects = {effect["name"]: effect for effect in operation.feedback.effects}
    assert effects["M2"] == {"name": "M2", "value": True, "reasons": {"C": True}}
    assert effects["N1"]["value"] is False
    assert effects["N2"]["reasons"] == {"C": True}
    assert operation.explain("M1") == {"C": True}
    assert operation.explain("A") == {}


def test_forced_options_are_shown_with_their_reasons(session: Any) -> None:
    operation = session("features\n    R\n        optional\n            A\n        mandatory\n"
                        "            M\n                or\n                    M1\n"
                        "                    M2\n                    M3\nconstraints\n"
                        "    A => !M1\n")
    operation.answer_question({"A": True})
    operation.next_question()
    status = operation.get_current_status()
    assert _names(status["possibleOptions"]) == ["M2", "M3"]
    assert [(option["name"], option["value"], option["reasons"])
            for option in status["lockedOptions"]] == [("M1", False, {"A": True})]


@pytest.mark.parametrize("solver", SOLVERS)
def test_a_conflict_names_the_decisions_and_how_to_solve_it(session: Any, solver: str) -> None:
    operation = session(CLASH, solver)
    assert not operation.answer_question({"A": True, "B": True, "C": True})
    assert operation.feedback.problem == "conflict"
    assert operation.feedback.conflict == {"A": True, "B": True}
    assert operation.feedback.repairs == [{"A": True}, {"B": True}]


def test_a_repair_can_take_back_an_earlier_decision(session: Any) -> None:
    operation = session(CLASH)
    operation.answer_question({"C": True})
    assert not operation.go_to(1)  # C => M2 leaves nothing to ask about M
    assert not operation.answer_question({"M1": True})
    assert operation.feedback.conflict == {"C": True, "M1": True}
    assert operation.feedback.repairs == [{"C": True}, {"M1": True}]
    assert operation.answer_question({"M1": True}, retract=["C"])
    assert operation.get_result()["C"] is False  # C => M2, and M1 leaves M2 out
    assert operation.get_result()["M1"] is True


# --- Changing answers --------------------------------------------------------------------

@pytest.mark.parametrize("solver", SOLVERS)
def test_changing_an_answer_keeps_the_later_ones_that_fit(session: Any, solver: str) -> None:
    operation = session(CLASH, solver)
    operation.answer_question({"A": True})
    operation.next_question()
    operation.answer_question({"M1": True})
    operation.next_question()
    operation.answer_question({"N1": True, "N2": True})
    assert operation.is_finished()

    assert operation.go_to(0)
    status = operation.get_current_status()
    assert {option["name"]: option["value"] for option in status["possibleOptions"]} == {
        "A": True, "B": None, "C": None}
    assert operation.answer_question({"B": True, "C": True})
    # C => M2 leaves M1 out, and N1 with it. N2 still fits.
    assert operation.feedback.removed == {"M1": True, "N1": True}
    result = operation.get_result()
    assert (result["A"], result["B"], result["M2"], result["N1"], result["N2"]) == (
        False, True, True, False, True)

    assert operation.undo_answer()
    result = operation.get_result()
    assert (result["A"], result["M1"], result["N1"], result["N2"]) == (True, True, True, True)


def test_unselecting_a_feature_takes_back_the_answers_about_its_children(session: Any) -> None:
    operation = session(NESTED)
    operation.answer_question({"B": True})
    operation.next_question()
    operation.answer_question({"B1": True})
    operation.next_question()
    operation.answer_question({"B11": True})
    operation.go_to(0)
    assert operation.answer_question({"A": True})
    assert operation.feedback.removed == {"B1": True, "B11": True}
    assert [name for name, value in operation.get_result().items() if value] == ["A"]


def test_confirming_an_answer_keeps_the_ones_about_its_children(session: Any) -> None:
    operation = session(NESTED)
    operation.answer_question({"B": True})
    operation.next_question()
    operation.answer_question({"B1": True})
    operation.go_to(0)
    assert operation.answer_question({"A": True, "B": True})
    assert operation.feedback.removed == {}
    assert operation.get_result()["B1"] is True


def test_going_back_does_not_lose_answers(session: Any) -> None:
    operation = session(CLASH)
    operation.answer_question({"A": True})
    operation.next_question()
    operation.answer_question({"M1": True})
    operation.next_question()
    assert operation.previous_question() and operation.previous_question()
    assert not operation.previous_question()
    assert operation.get_result()["M1"] is True


def test_finish_needs_every_answer(session: Any) -> None:
    operation = session(NESTED)
    assert not operation.finish()
    operation.answer_question({"B": True})
    assert not operation.finish()
    operation.next_question()
    operation.answer_question({"B2": True})
    operation.go_to(0)
    assert operation.finish() and operation.is_finished()


def test_a_rejected_answer_changes_nothing(session: Any) -> None:
    operation = session(CLASH)
    operation.answer_question({"A": True})
    before = operation.get_result()
    assert not operation.answer_question({"M1": True, "M2": True})
    assert operation.get_result() == before
    assert operation.undo_answer() and not operation.undo_answer()


# --- Progress, completing and loading ----------------------------------------------------

def test_progress_follows_the_answers(session: Any) -> None:
    operation = session(NESTED)
    assert [step["question"] for step in operation.get_progress()] == ["Root"]
    operation.answer_question({"B": True})
    operation.next_question()
    steps = operation.get_progress()
    assert [(step["question"], step["isAnswered"], step["isCurrent"]) for step in steps] == [
        ("Root", True, False), ("B", False, True)]
    assert steps[0]["selected"] == ["B"]


@pytest.mark.parametrize("solver", SOLVERS)
def test_complete_respects_the_decisions_and_the_defaults(session: Any, solver: str) -> None:
    operation = session("features\n    R\n        optional\n            A\n        mandatory\n"
                        "            M\n                alternative\n                    M1\n"
                        "                    M2 {default true}\n            N\n"
                        "                or\n                    N1\n                    N2\n",
                        solver)
    assert operation.complete()
    assert operation.is_finished()
    assert operation.get_result() == {
        "A": False, "M": True, "N": True, "M1": False, "M2": True, "N1": True, "N2": False}
    # It can still be changed.
    operation.go_to(1)
    assert operation.answer_question({"M1": True})
    assert operation.get_result()["M2"] is False


def test_load_a_previous_result(session: Any) -> None:
    first = session(CLASH)
    first.answer_question({"A": True})
    first.complete()
    second = session(CLASH)
    assert second.load(first.get_result()) == {}
    assert second.is_finished()
    assert second.get_result() == first.get_result()


def test_load_reports_what_it_could_not_use(session: Any) -> None:
    operation = session(CLASH)
    assert operation.load({"A": True, "B": True, "Gone": True}) == {"B": True, "Gone": True}
    assert operation.get_result()["A"] is True
    assert _question(operation) == "M"  # it goes on where the configuration ends


# --- Typed features ----------------------------------------------------------------------

@requires_z3
def test_typed_features_have_limits_and_need_valid_values(session: Any) -> None:
    operation = session(open(PIZZAS_TYPED_UVL).read(), "z3")
    option = next(option for option in operation.get_current_status()["possibleOptions"]
                  if option["name"] == "SpicyLevel")
    # Required, because "SpicyLevel >= 1" does not hold without the feature.
    assert (option["lowest"], option["highest"], option["isRequired"]) == (1, 5, True)
    for value, problem in ((9, "conflict"), ("hot", "invalid_value"), (2.5, "invalid_value"),
                           (True, "missing_value")):
        assert not operation.answer_question({"SpicyLevel": value}), value
        assert operation.feedback.problem == problem
    assert operation.answer_question({"SpicyLevel": 3})


@requires_z3
def test_zero_and_empty_text_are_values(session: Any) -> None:
    uvl = ("features\n    R\n        mandatory\n            Integer Count\n"
           "            String Name\n")
    operation = session(uvl, "z3")
    assert not operation.answer_question({})
    assert operation.feedback.problem == "missing_value"
    assert operation.feedback.features == ["Count"]
    assert operation.answer_question({"Count": 0, "Name": ""})
    again = session(uvl, "z3")
    assert again.load(operation.get_result()) == {}
    assert again.get_result() == {"Count": 0, "Name": ""}


@requires_z3
def test_complete_gives_values_to_numbers(session: Any) -> None:
    operation = session("features\n    R\n        mandatory\n            Integer Count\n"
                        "            Integer Size {default 7}\nconstraints\n    Count > 3\n"
                        "    Count < 6\n", "z3")
    assert operation.complete()
    assert operation.get_result()["Count"] in {4, 5}
    assert operation.get_result()["Size"] == 7


def test_needs_z3_only_for_typed_models() -> None:
    assert not needs_z3(UVLReader(PIZZAS_UVL).transform())
    assert needs_z3(UVLReader(PIZZAS_TYPED_UVL).transform())


# --- Random sessions against every product of the model -----------------------------------

def _random_model(rng: random.Random) -> tuple[str, list[str]]:
    """A random tree of at most 9 features, with groups of every kind and some constraints."""
    names = [f"F{index}" for index in range(rng.randint(4, 9))]
    pending = names[1:]
    children: dict[str, list[tuple[str, list[str]]]] = {name: [] for name in names}
    reached = [names[0]]
    while pending:
        parent = rng.choice(reached)
        kind = rng.choice(["mandatory", "optional", "or", "alternative", "[1..2]", "[0..1]"])
        size = 1 if kind in {"mandatory", "optional"} else min(rng.randint(2, 3), len(pending))
        if size == 1:
            kind = rng.choice(["mandatory", "optional"])
        group, pending = pending[:size], pending[size:]
        children[parent].append((kind, group))
        reached.extend(group)

    def lines(name: str, indent: int) -> list[str]:
        result = ["    " * indent + name]
        for kind, group in children[name]:
            result.append("    " * (indent + 1) + kind)
            for child in group:
                result.extend(lines(child, indent + 2))
        return result

    constraints = []
    for _ in range(rng.randint(0, 3)):
        left, right, other = rng.sample(names[1:], 3)
        constraints.append(rng.choice([f"{left} => {right}", f"{left} => !{right}",
                                       f"{left} => ({right} | {other})", f"{left} | {right}"]))
    text = "\n".join(["features", *lines(names[0], 1)])
    if constraints:
        text += "\nconstraints\n" + "\n".join(f"    {item}" for item in constraints)
    return text + "\n", names


def _products(operation: Configure, names: list[str]) -> list[dict[str, bool]]:
    """Every product, by asking about each complete assignment."""
    backend = operation.session.solver_backend
    assignments = (dict(zip(names, values)) for values in product([True, False],
                                                                  repeat=len(names)))
    return [assignment for assignment in assignments if backend.is_consistent(assignment)]


def _check_state(operation: Configure, products: list[dict[str, bool]]) -> None:
    """The decided features are exactly the ones that the decisions of the user imply."""
    decisions = operation._get_decisions()
    matching = [item for item in products
                if all(item[name] == value for name, value in decisions.items())]
    assert matching, f"no product has {decisions}"
    for name, value in operation.get_result().items():
        possible = {item[name] for item in matching}
        assert value == (possible.pop() if len(possible) == 1 else None), name


def _add_profile(uvl: str, names: list[str], rng: random.Random) -> str:
    def some() -> str:
        return ", ".join(f"'{name}'" for name in names if rng.random() < 0.25)
    values = ", ".join(f"{name} {rng.choice(['true', 'false'])}" for name in names[1:]
                       if rng.random() < 0.25)
    return re.sub(r"(?m)^( +F0)$", lambda line: (
        f"{line[1]} {{profiles {{p {{first [{some()}], last [{some()}], skip [{some()}]"
        f"{f', values {{{values}}}' if values else ''}}}}}}}"), uvl, count=1)


@pytest.mark.parametrize("seed", range(150))
def test_random_sessions_with_a_profile_end_in_a_product(session: Any, seed: int) -> None:
    """A profile changes the way, and never what is valid."""
    rng = random.Random(seed)
    uvl, names = _random_model(rng)
    solver = "z3" if HAS_Z3 and seed % 4 == 0 else "pysat"
    products = _products(session(uvl, solver), names)
    if not products:
        pytest.skip("a model without products")
    operation = session(_add_profile(uvl, names, rng), solver, profile="p")
    _check_random_session(operation, products, names, rng)


@pytest.mark.parametrize("order, has_hidden", [
    ("model", False), ("children first", False), ("shuffled", False), ("model", True),
    ("shuffled", True)])
@pytest.mark.parametrize("seed", range(60))
def test_random_sessions_end_in_a_product(
        session: Any, seed: int, order: str, has_hidden: bool) -> None:
    """Whatever the user does, the state agrees with the products of the model and the session
    can be finished (see configurator_metamodel#7)."""
    rng = random.Random(seed)
    uvl, names = _random_model(rng)
    if has_hidden:
        uvl = re.sub(r"(?m)^( +F[1-9]\d*)$",
                     lambda line: line[1] + rng.choice(["", "", " {hidden}"]), uvl)
    solver = "z3" if HAS_Z3 and seed % 4 == 0 else "pysat"
    operation = session(uvl, solver, {
        "children first": ChildrenFirst(), "shuffled": Shuffled(seed)}.get(order))
    products = _products(operation, names)
    if not products:
        pytest.skip("a model without products")
    _check_random_session(operation, products, names, rng)


def _check_random_session(operation: Configure, products: list[dict[str, bool]],
                          names: list[str], rng: random.Random) -> None:
    for _ in range(25):
        if operation.is_finished():
            index = rng.choice([step["index"] for step in operation.get_progress()] or [-1])
            if not operation.go_to(index) if index >= 0 else True:
                break
        status = operation.get_current_status()
        assert status["possibleOptions"], "a question without options"
        chosen = [name for name in _names(status["possibleOptions"]) if rng.random() < 0.5]
        accepted = operation.answer_question(dict.fromkeys(chosen, True))
        if not accepted and operation.feedback.repairs:
            repair = rng.choice(operation.feedback.repairs)
            answer = {name: True for name in chosen if name not in repair}
            accepted = operation.answer_question(answer, retract=[*repair])
            assert accepted or operation.feedback.problem == "too_few"
        _check_state(operation, products)
        action = rng.random()
        if action < 0.1:
            operation.undo_answer()
            _check_state(operation, products)
        elif action < 0.2:
            operation.previous_question()
        elif accepted:
            operation.next_question()

    operation.complete()
    assert operation.is_finished() or not operation.get_pending_questions()
    result = operation.get_result()
    assert None not in result.values()
    assert {names[0]: True, **result} in products
