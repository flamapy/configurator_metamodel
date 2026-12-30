import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from flamapy.core.exceptions import FlamaException
from flamapy.core.models import VariabilityModel
from flamapy.core.operations.abstract_operation import Operation
from flamapy.metamodels.configuration_metamodel.models.configuration import Configuration
from flamapy.metamodels.configurator_metamodel.models import (
    ConfiguratorModel,
    Profile,
    get_attributes,
)
from flamapy.metamodels.configurator_metamodel.operations.order import (
    ModelOrder,
    OrderPolicy,
    ProfileOrder,
)
from flamapy.metamodels.configurator_metamodel.operations.session import (
    OptionStatus,
    Origin,
    Session,
    SessionOption,
    SessionQuestion,
    create_session,
)
from flamapy.metamodels.configurator_metamodel.solver import SolverBackend
from flamapy.metamodels.configurator_metamodel.solver.reasoning import (
    Decisions,
    find_conflict,
    find_reasons,
    find_repairs,
)
from flamapy.metamodels.fm_metamodel.models.feature_model import FeatureType

LOGGER = logging.getLogger(__name__)

# Finding why a feature is forced takes several calls to the solver. Beyond these, the
# consequences of an answer come without reasons, and `explain` gives them one by one.
MAX_EXPLAINED = 25


@dataclass
class Feedback:
    """What the last change did, or why it was rejected."""

    # Why it was rejected: 'conflict', 'too_few', 'too_many', 'missing_value', 'invalid_value'.
    # None if it was accepted.
    problem: Optional[str] = None
    # The features that the problem is about.
    features: List[str] = field(default_factory=list)
    # For a conflict: decisions that no product has together, and the alternatives to solve it.
    conflict: Decisions = field(default_factory=dict)
    repairs: List[Decisions] = field(default_factory=list)
    # The features of other questions that became decided: {'name', 'value', 'reasons'}.
    effects: List[Dict[str, Any]] = field(default_factory=list)
    # The answers that were taken back because they no longer fit.
    removed: Decisions = field(default_factory=dict)


@dataclass
class _Snapshot:
    index: int
    answers: List[Optional[Decisions]]
    turns: List[Optional[int]]
    selects_parent: List[bool]
    is_preset: List[bool]
    completion: Decisions


class Configure(Operation):
    """Interactive configuration operation for a ConfiguratorModel.

    Guides the user through a sequence of questions derived from the feature
    model, propagating constraints after every answer and supporting undo.

    The answers of the user are the only state. The rest follows from them: each answer is
    checked with the solver, which also gives the features that become forced. What nobody
    has decided is left undecided, until the user or ``complete`` decides it.

    The model does not change: everything about the answers is in the ``session`` of the operation,
    and each ``execute`` starts another one.

    Args:
        order: What to ask next. By default, the order of the model.
        profile: The name of a profile of the model. What it does not put first or last goes in
            the order of *order*.
        solver: Which backend to use: ``'pysat'`` (default), ``'z3'`` or ``'auto'``. Models with
            typed features (INTEGER, REAL, STRING) or arithmetic constraints need ``'z3'``;
            ``'auto'`` uses it only for them.
    """

    def __init__(self, order: Optional[OrderPolicy] = None,
                 profile: Optional[str] = None, solver: str = 'pysat') -> None:
        self.order: OrderPolicy = order or ModelOrder()
        self.profile_name = profile
        self.solver = solver
        self._skipped: set[str] = set()  # the options that the profile does not ask about
        self._sequence: List[int] = []  # the indexes of the questions, in the order to ask them
        self.result: int = 0
        self.configurator_model: Optional[ConfiguratorModel] = None
        self.session: Optional[Session] = None
        self.feedback = Feedback()

    # ------------------------------------------------------------------
    # Flamapy Operation interface
    # ------------------------------------------------------------------

    def get_result(self) -> Dict[str, Any]:
        """Return the current configuration as a ``{feature_name: value}`` dict."""
        return self._get_configuration()

    def execute(self, model: VariabilityModel) -> 'Configure':
        """Prepare a session for *model*, with its solver."""
        assert isinstance(model, ConfiguratorModel)
        self.configurator_model = model
        profile = self._profile  # before the solver, which takes longer
        self._use(create_session(model, self.solver), profile)
        return self

    def _use(self, session: Session, profile: Optional[Profile] = None) -> None:
        self.session = session
        self.feedback = Feedback()
        order = self.order if profile is None else ProfileOrder(profile, self.order)
        self._sequence = order.arrange(session)
        self._skipped = set() if profile is None else {
            name for name, option in session.options_by_name.items()
            if (place := profile.find(option.feature)) is not None and place[0] == 'skip'}

    def get_configuration(self) -> Configuration:
        """The decided features, and whether the user or the propagation decided each one."""
        options = [option for question in self._session.questions for option in question.options
                   if option.status is not OptionStatus.UNDECIDED]
        configuration = Configuration({option.name: option.value for option in options})
        for option in options:
            source = 'user' if option.origin is Origin.USER else 'propagated'
            configuration.set_provenance(option.name, source)
        return configuration

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @property
    def _session(self) -> Session:
        assert self.session is not None, "The operation has no model: call execute first."
        return self.session

    @property
    def _profile(self) -> Optional[Profile]:
        if self.profile_name is None or self.configurator_model is None:
            return None
        profiles = {profile.name: profile for profile in self.configurator_model.profiles}
        if self.profile_name not in profiles:
            raise FlamaException(f"The model has no profile '{self.profile_name}'. It has: "
                                 f"{', '.join(profiles) or 'none'}.")
        return profiles[self.profile_name]

    @property
    def _backend(self) -> SolverBackend:
        return self._session.solver_backend

    def _get_decisions(self, questions: Optional[Iterable[SessionQuestion]] = None) -> Decisions:
        """What the user decided in these questions (all of them by default)."""
        result: Decisions = {}
        parents: Decisions = {}
        for question in self._session.questions if questions is None else questions:
            answer = question.answer or {}
            result.update(answer)
            # Leaving out what is not asked says nothing about the parent.
            if question.selects_parent and any(
                    value is not False or self._is_asked(self._session.options_by_name[name])
                    for name, value in answer.items()):
                parents[question.name] = True
        return {**parents, **result}

    def _get_configuration(self) -> Dict[str, Any]:
        """Snapshot the current configuration as a plain dictionary."""
        return {option.name: None if option.status is OptionStatus.UNDECIDED else option.value
                for question in self._session.questions for option in question.options}

    def _refresh(self) -> None:
        """Derive the state of every option from the answers."""
        decisions = self._get_decisions()
        implied = self._backend.propagate(decisions) or {}
        implied = {**dict.fromkeys(self._session.core_features, True), **implied}
        for name in self._session.options_by_name:
            if name in decisions:
                self._session.set_state(name, decisions[name], Origin.USER)
            elif name in implied:
                self._session.set_state(name, implied[name], Origin.PROPAGATED)
            else:
                self._session.set_state(name, self._session.completion.get(name), Origin.COMPLETED)
        for name, value in self._session.completion.items():  # the values of forced features
            option = self._session.options_by_name[name]
            if option.is_typed and option.value is True and value is not False:
                self._session.set_state(name, value, Origin.COMPLETED)

    # ------------------------------------------------------------------
    # Which questions to ask
    # ------------------------------------------------------------------

    def _is_asked(self, option: SessionOption) -> bool:
        """Whether the user can choose the option in this session."""
        return option.is_asked and option.name not in self._skipped

    def _get_unasked(self, answer: Optional[Decisions]) -> Decisions:
        """The part of an answer that the profile gave, and the user cannot see."""
        return {name: value for name, value in (answer or {}).items() if name in self._skipped}

    def _parent_status(self, question: SessionQuestion) -> OptionStatus:
        option = self._session.options_by_name.get(question.name)
        return OptionStatus.SELECTED if option is None else option.status  # None is the root

    def _is_relevant(self, question: SessionQuestion) -> bool:
        """Whether the parent of the question is selected, or it goes before asking about it."""
        status = self._parent_status(question)
        if status is not OptionStatus.UNDECIDED:
            return status is OptionStatus.SELECTED
        option = self._option_that_selects(question.name)
        if option.is_hidden:  # it follows from other answers, and never from this one
            return False
        source = self._question_of(option)
        return ((source.answer is None or source.is_preset) and self._goes_before(question, source)
                and self._is_relevant(source))

    def _option_that_selects(self, feature_name: str) -> SessionOption:
        """The option to choose a feature. A mandatory one is chosen with its parent."""
        option = self._session.options_by_name[feature_name]
        while option.is_structural and not option.feature.get_parent().is_root():
            option = self._session.options_by_name[option.feature.get_parent().name]
        return option

    def _question_of(self, option: SessionOption) -> SessionQuestion:
        index = self._session.question_of(option.name)
        assert index is not None, "Every option is in a question."
        return self._session.questions[index]

    def _goes_before(self, question: SessionQuestion, other: SessionQuestion) -> bool:
        first = next(index for index in self._sequence
                     if self._session.questions[index] in {question, other})
        return self._session.questions[first] is question

    def _is_open(self, question: SessionQuestion) -> bool:
        """Whether there is something to ask, or that was asked and can be changed."""
        return self._is_relevant(question) and any(
            self._is_asked(option) and (
                option.name in (question.answer or {})
                or option.needs_number
                or (option.status is not OptionStatus.DESELECTED and option.is_typed)
                or option.origin in {None, Origin.COMPLETED})
            for option in question.options)

    def _missing(self, question: SessionQuestion) -> int:
        """How many options have to be selected yet: none until the parent is selected."""
        if self._parent_status(question) is not OptionStatus.SELECTED:
            return 0
        selected = sum(option.status is OptionStatus.SELECTED for option in question.options)
        return max(question.minimum - selected, 0)

    def _is_answered(self, question: SessionQuestion) -> bool:
        """Whether it has an answer. What the user cannot see in it does not count."""
        return question.answer is not None and (
            not question.is_preset or question.answer != self._get_unasked(question.answer))

    def _is_settled(self, question: SessionQuestion) -> bool:
        return (self._is_answered(question) and self._missing(question) == 0
                and not self._get_without_value(question))

    def _get_without_value(self, question: SessionQuestion) -> List[str]:
        """The numbers that the user has to give yet."""
        return [option.name for option in question.options
                if option.needs_number and self._is_asked(option)]

    def _find_open(self, indexes: Iterable[int], pending: bool = False) -> Optional[int]:
        """The first open question, or the first one that also has no complete answer."""
        for index in indexes:
            question = self._session.questions[index]
            if self._is_open(question) and not (pending and self._is_settled(question)):
                return index
        return None

    def get_pending_questions(self) -> List[int]:
        """The indexes of the questions that still need an answer, in the order to ask them."""
        return [index for index in self._sequence
                if self._is_open(self._session.questions[index])
                and not self._is_settled(self._session.questions[index])]

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------

    def _before(self) -> List[int]:
        """The questions before the current one, in the order to ask them."""
        current = self._session.current_question_index
        if current < 0:
            return []
        return self._sequence if self.is_finished() \
            else self._sequence[:self._sequence.index(current)]

    def _after(self) -> List[int]:
        """The questions after the current one, in the order to ask them."""
        before = self._before()
        return self._sequence[len(before) + (self._session.current_question_index >= 0):]

    def start(self) -> Decisions:
        """Begin the configuration session by advancing to the first question.

        Returns:
            The values of the profile that could not be used, because the model does not allow
            them with the others.
        """
        profile = self._profile
        unused = {} if profile is None else self._give_values(profile.values)
        self._refresh()
        self.next_question()
        return unused

    def _give_values(self, values: Decisions) -> Decisions:
        """Answer with the values of a profile, as far as they fit. Returns the others."""
        unused: Decisions = {}
        for index in self._sequence:
            question = self._session.questions[index]
            answer: Decisions = {}
            for option in question.options:
                if option.name not in values:
                    continue
                value = values[option.name]
                if _is_valid_value(option, value) and self._backend.is_consistent(
                        {**self._get_decisions(), **answer, option.name: value}):
                    answer[option.name] = value
                else:
                    unused[option.name] = value
            if answer:
                question.selects_parent = any(map(_is_chosen, answer.values())) \
                    and self._needs_parent(question)
                question.answer = answer
                question.is_preset = True
                self._give_turns([index])
        return unused

    def get_current_question(self) -> SessionQuestion:
        """Return the question at the current index."""
        return self._session.questions[self._session.current_question_index]

    def next_question(self) -> bool:
        """Advance to the next question that has something to decide.

        After the last one, it goes back to the ones that were skipped or need another answer.

        Returns:
            ``True`` if a new question was found, ``False`` if the session is complete.
        """
        index = self._find_open(self._after())
        if index is None:
            index = self._find_open(self._sequence, pending=True)
        self._session.current_question_index = (
            len(self._session.questions) if index is None else index)
        return index is not None

    def previous_question(self) -> bool:
        """Go back to the previous question, keeping all the answers.

        Returns:
            ``True`` if a previous question was found, ``False`` if already at the start.
        """
        index = self._find_open(reversed(self._before()))
        if index is None:
            return False
        self._session.current_question_index = index
        return True

    def go_to(self, index: int) -> bool:
        """Go to a question, answered or not.

        Returns:
            ``False`` if there is nothing to decide in it.
        """
        if self._find_open([index]) is None:
            return False
        self._session.current_question_index = index
        return True

    def finish(self) -> bool:
        """Go to the end, past the answered questions.

        Returns:
            ``False`` if some question still needs an answer.
        """
        if self.get_pending_questions():
            return False
        self._session.current_question_index = len(self._session.questions)
        return True

    def is_first_question(self) -> bool:
        """Return True if there is no question before the current one."""
        return self._find_open(self._before()) is None

    def is_last_question(self) -> bool:
        """Return True if there is no question after the current one."""
        return not self.is_finished() and self._find_open(self._after()) is None

    def is_finished(self) -> bool:
        """Return True if all questions have been answered."""
        return (
            len(self._session.questions)
            == self._session.current_question_index
        )

    # ------------------------------------------------------------------
    # Answering and undoing
    # ------------------------------------------------------------------

    def answer_question(self, answer: Dict[str, Any], retract: Iterable[str] = ()) -> bool:
        """Apply *answer* to the model and propagate constraints.

        A new answer has to fit all the others. Changing an answer keeps the ones that were
        given before it, and takes back what no longer fits in the ones given after it.

        Args:
            answer: Mapping from option name to its chosen value. It replaces the previous
                answer to the current question, or to the questions of its options.
            retract: Decisions to take back to make room for the answer (see
                ``Feedback.repairs``).

        Returns:
            ``True`` if the answer is consistent with the model constraints,
            ``False`` if it is not (the change is rolled back). ``feedback`` has the details.
        """
        before = self._get_configuration()
        snapshot = self._snapshot()
        self.feedback = Feedback()

        touched = self._touched_questions(answer)
        fixed = self._make_room(touched, set(retract))
        given = self._get_answers()
        for index in touched:
            question = self._session.questions[index]
            names = {option.name for option in question.options}
            question.answer = {**self._get_unasked(question.answer), **{
                name: value for name, value in answer.items() if name in names}}
            if question.is_preset:  # the turn is the one of the user
                question.is_preset, question.turn = False, None
        self._give_turns(touched)
        self._session.completion = {}

        if not (self._check_values(touched) and self._settle(touched, fixed, given)
                and self._check_missing(touched)):
            self._restore(snapshot)
            LOGGER.debug("Answer rejected (%s); change rolled back.", self.feedback.problem)
            return False

        self._session.history.append(snapshot)
        self._explain_effects(before, touched)
        if self._find_open(self._after()) is None and not self.get_pending_questions():
            self._session.current_question_index = len(self._session.questions)
        LOGGER.debug("Answer accepted.")
        return True

    def _touched_questions(self, answer: Dict[str, Any]) -> List[int]:
        """The questions that the answer is for: the current one if it is empty."""
        indexes = {self._session.question_of(name) for name in answer} - {None}
        if not indexes and not self.is_finished():
            indexes = {self._session.current_question_index}
        return sorted(index for index in indexes if index is not None)

    def _make_room(self, touched: List[int], retract: set[str]) -> List[int]:
        """Take decisions back, and return the questions whose answers have to stay."""
        questions = self._session.questions
        if retract:
            for question in questions:
                if question.answer is not None:
                    question.answer = {name: value for name, value in question.answer.items()
                                       if name not in retract}
            return touched
        changed = [turn for index in touched if (turn := questions[index].turn) is not None
                   and not questions[index].is_preset]
        if not changed:
            return list(range(len(questions)))
        return [index for index, question in enumerate(questions) if index in touched
                or (question.turn is not None and question.turn < max(changed))]

    def _give_turns(self, indexes: Iterable[int]) -> None:
        """Number the questions that are answered for the first time, the parents first."""
        questions = self._session.questions
        last = max((question.turn or 0 for question in questions), default=0)
        for index in sorted(indexes, key=lambda index: _depth(questions[index].feature)):
            if questions[index].turn is None:
                last += 1
                questions[index].turn = last

    def _check_values(self, touched: List[int]) -> bool:
        """Whether the answers have valid values, and not more options than allowed."""
        for index in touched:
            question = self._session.questions[index]
            answer = question.answer or {}
            invalid = [name for name, value in answer.items()
                       if not _is_valid_value(self._session.options_by_name[name], value)]
            if invalid:
                return self._reject('invalid_value', invalid)
            chosen = [name for name, value in answer.items() if value is not False]
            if len(chosen) > question.maximum:
                return self._reject('too_many', chosen)
        return True

    def _needs_parent(self, question: SessionQuestion) -> bool:
        """Whether the other answers leave the parent of the question open."""
        if question.name not in self._session.options_by_name:
            return False
        others = self._get_decisions(
            other for other in self._session.questions if other is not question)
        if question.name in others:
            return others[question.name] is False
        return bool(self._backend.is_consistent({**others, question.name: False}))

    def _settle(self, touched: List[int], fixed: List[int],
                given: List[Optional[Decisions]]) -> bool:
        """Check the fixed answers, and keep what fits of the others."""
        questions = self._session.questions
        others = sorted((index for index, answer in enumerate(given)
                         if answer is not None and index not in fixed),
                        key=lambda index: questions[index].turn or 0)
        for index in others:
            questions[index].answer = self._get_unasked(given[index]) or None
        for index in touched:
            questions[index].selects_parent = self._needs_parent(questions[index])

        decisions = self._get_decisions()
        if not self._backend.is_consistent(decisions):
            self.feedback.conflict = find_conflict(self._backend, decisions)
            self.feedback.repairs = find_repairs(
                self._backend, decisions, self.feedback.conflict)
            return self._reject('conflict', list(self.feedback.conflict))

        self._replay(others, given)
        self._refresh()
        return True

    def _replay(self, indexes: List[int], given: List[Optional[Decisions]]) -> None:
        """Answer these questions again as before, as far as it is still possible."""
        waiting = list(indexes)
        progress = True
        while progress:  # an answer can bring back the parent of an earlier question
            progress = False
            for index in list(waiting):
                question = self._session.questions[index]
                decisions = self._get_decisions()
                if question.selects_parent:
                    decisions[question.name] = True
                elif self._needs_parent(question):
                    continue
                question.answer = self._get_unasked(given[index])
                for name, value in (given[index] or {}).items():
                    if name in question.answer:
                        continue
                    if self._backend.is_consistent({**decisions, **question.answer, name: value}):
                        question.answer[name] = value
                    else:
                        self.feedback.removed[name] = value
                waiting.remove(index)
                progress = True
        for index in waiting:
            question = self._session.questions[index]
            self.feedback.removed.update({
                name: value for name, value in (given[index] or {}).items()
                if name not in (question.answer or {})})
            question.is_preset = question.answer is not None
            if not question.is_preset:
                question.turn = None

    def _check_missing(self, touched: List[int]) -> bool:
        """Whether the answers have enough options, and a value for each number."""
        for index in touched:
            question = self._session.questions[index]
            if self._missing(question):
                return self._reject('too_few', [option.name for option in question.options])
            without_value = self._get_without_value(question)
            if without_value and self._is_relevant(question):
                return self._reject('missing_value', without_value)
        return True

    def _reject(self, problem: str, features: List[str]) -> bool:
        self.feedback.problem = problem
        self.feedback.features = features
        self.feedback.removed = {}
        return False

    def undo_answer(self) -> bool:
        """Restore the session as it was before the last change.

        Returns:
            ``True`` if there was a change to undo, ``False`` otherwise.
        """
        if not self._session.history:
            return False
        self.feedback = Feedback()
        self._restore(self._session.history.pop())
        return True

    def _get_answers(self) -> List[Optional[Decisions]]:
        return [question.answer for question in self._session.questions]

    def _snapshot(self) -> _Snapshot:
        questions = self._session.questions
        return _Snapshot(self._session.current_question_index, self._get_answers(),
                         [question.turn for question in questions],
                         [question.selects_parent for question in questions],
                         [question.is_preset for question in questions],
                         self._session.completion)

    def _restore(self, snapshot: _Snapshot) -> None:
        self._session.current_question_index = snapshot.index
        self._session.completion = snapshot.completion
        for index, question in enumerate(self._session.questions):
            question.answer = snapshot.answers[index]
            question.turn = snapshot.turns[index]
            question.selects_parent = snapshot.selects_parent[index]
            question.is_preset = snapshot.is_preset[index]
        self._refresh()

    # ------------------------------------------------------------------
    # Explanations
    # ------------------------------------------------------------------

    def explain(self, feature_name: str) -> Decisions:
        """The decisions that force a feature in or out of the configuration.

        Empty if nothing forces it, or if the model does so whatever the decisions are.
        """
        option = self._session.options_by_name[feature_name]
        if option.origin is not Origin.PROPAGATED:
            return {}
        return find_reasons(self._backend, self._get_decisions(), feature_name,
                            option.status is OptionStatus.SELECTED)

    def _explain_effects(self, before: Dict[str, Any], touched: List[int]) -> None:
        """Tell which features of other questions became forced, and why."""
        for name, option in self._session.options_by_name.items():
            if (before[name] == option.value or option.origin is not Origin.PROPAGATED
                    or self._session.question_of(name) in touched or self._is_obvious(option)):
                continue
            effect = {'name': name, 'value': option.value, 'reasons': None}
            if len(self.feedback.effects) < MAX_EXPLAINED:
                effect['reasons'] = self.explain(name)
            self.feedback.effects.append(effect)

    def _is_obvious(self, option: SessionOption) -> bool:
        """Whether an option is hidden or only follows its parent, so there is nothing to tell."""
        if option.is_hidden:
            return True
        parent = self._session.options_by_name.get(option.feature.get_parent().name)
        if option.status is OptionStatus.SELECTED:
            return bool(option.feature.is_mandatory())
        return parent is not None and parent.status is OptionStatus.DESELECTED

    # ------------------------------------------------------------------
    # Completing and loading
    # ------------------------------------------------------------------

    def complete(self) -> bool:
        """Decide everything that is undecided, with as few features as possible.

        The decisions of the user stay. A feature with an attribute ``default`` is selected if it
        can be, with that value if it is typed; in the other groups the first options win.

        Returns:
            ``False`` if there was nothing to do.
        """
        snapshot = self._snapshot()
        if not self.get_pending_questions() and not self._has_numbers_to_find() \
                and all(value is not None for value in self._get_configuration().values()):
            return False
        self.feedback = Feedback()

        user_decisions = self._get_decisions()
        solution = self._backend.solution(self._choose_all(dict(user_decisions)))
        assert solution is not None, "The decisions of a session are always consistent."
        questions = self._session.questions
        for index in sorted(range(len(questions)), key=lambda i: _depth(questions[i].feature)):
            question = questions[index]
            if question.feature.is_root() or solution.get(question.name) is not False:
                question.answer = {**(question.answer or {}),
                                   **self._get_new_choices(question, solution)}
                question.is_preset = False
                self._give_turns([index])
        self._session.completion = {name: solution[name] for name in self._session.options_by_name
                                  if name in solution and name not in self._get_decisions()}
        self._refresh()
        self._session.history.append(snapshot)
        self._session.current_question_index = len(self._session.questions)
        return True

    def _has_numbers_to_find(self) -> bool:
        """Whether some number has no value. If no question is about it, it is hidden."""
        return any(option.needs_number for option in self._session.options_by_name.values())

    def _choose_all(self, decisions: Decisions) -> Decisions:
        for question in sorted(self._session.questions, key=lambda item: _depth(item.feature)):
            has_parent = question.feature.is_root() or decisions.get(question.name) is not False
            open_options = [option for option in question.options if option.name not in decisions]
            if has_parent:
                for option in open_options:
                    default = _default_value(option)
                    if default is not None \
                            and self._backend.is_consistent({**decisions, option.name: default}):
                        decisions[option.name] = default
            for option in reversed(open_options):
                if option.name not in decisions:
                    is_out = not has_parent or self._backend.is_consistent(
                        {**decisions, option.name: False})
                    decisions[option.name] = not is_out
        return decisions

    def _get_new_choices(self, question: SessionQuestion, solution: Decisions) -> Decisions:
        """The options of the solution that are a choice, and not a consequence of others."""
        choices: Decisions = {}
        for option in question.options:
            value = solution.get(option.name, False)
            decisions = {**self._get_decisions(), **choices}
            if value is False or option.name in decisions or not self._is_asked(option):
                continue
            if option.is_typed or self._backend.is_consistent({**decisions, option.name: False}):
                choices[option.name] = value
        return choices

    def load(self, configuration: Dict[str, Any]) -> Decisions:
        """Start again from a configuration, such as the result of another session.

        Returns:
            The decisions that could not be used, because the model has no such feature or does
            not allow them with the others.
        """
        snapshot = self._snapshot()
        self.feedback = Feedback()
        self._session.completion = {}
        for question in self._session.questions:
            question.answer = question.turn = None
            question.selects_parent = question.is_preset = False
        if self._profile is not None:  # what it says about the options that are not asked
            self._give_values(self._get_unasked(self._profile.values))
        skipped = {name: value for name, value in configuration.items()
                   if name not in self._session.options_by_name and _is_chosen(value)
                   and name != self._session.feature_model.root.name}
        for index in self._sequence:
            self._load_question(index, configuration, skipped)
        self._refresh()

        # What was left out goes last: it says less about what the user wants.
        rest = self._load_unasked(configuration, skipped)
        excluded = {name: False for name, value in configuration.items()
                    if value is False and name in self._session.options_by_name
                    and self._session.options_by_name[name].status is OptionStatus.UNDECIDED}
        if self._backend.is_consistent({**self._get_decisions(), **rest, **excluded}):
            rest.update(excluded)
        if rest:
            self._session.completion = rest
            self._refresh()
        self._session.history.append(snapshot)
        self._session.current_question_index = -1
        pending = self.get_pending_questions()
        self._session.current_question_index = (
            pending[0] if pending else len(self._session.questions))
        return skipped

    def _load_unasked(self, configuration: Dict[str, Any], skipped: Decisions) -> Decisions:
        """The features of the configuration that are not asked. They are not decisions of the user,
        so they do not stay when an answer changes."""
        found: Decisions = {}
        for name, option in self._session.options_by_name.items():
            value = configuration.get(name)
            if not self._is_asked(option) and not option.is_structural and _is_chosen(value):
                decisions = self._get_decisions()
                if _is_valid_value(option, value) and decisions.get(name, value) == value \
                        and self._backend.is_consistent({**decisions, **found, name: value}):
                    found[name] = value
                else:
                    skipped[name] = value
        return found

    def _load_question(self, index: int, configuration: Dict[str, Any],
                       skipped: Decisions) -> None:
        question = self._session.questions[index]
        chosen = {option.name: configuration[option.name] for option in question.options
                  if _is_chosen(configuration.get(option.name)) and self._is_asked(option)}
        answer: Decisions = {}
        for name, value in chosen.items():
            decisions = {**self._get_decisions(), **answer, name: value}
            if (_is_valid_value(self._session.options_by_name[name], value)
                    and len(answer) < question.maximum and self._backend.is_consistent(decisions)):
                answer[name] = value
            else:
                skipped[name] = value
        if any(option.name in configuration for option in question.options):
            question.selects_parent = self._needs_parent(question)
            question.answer = {**self._get_unasked(question.answer), **answer}
            question.is_preset = False
            self._give_turns([index])

    # ------------------------------------------------------------------
    # Status reporting
    # ------------------------------------------------------------------

    def _get_locked_options(self) -> Decisions:
        """The options of the current question that its answer cannot change.

        What the user chose there stays out, even if it has become forced by other decisions.
        """
        question = self.get_current_question()
        decisions = self._decisions_before(question)
        implied = {**dict.fromkeys(self._session.core_features, True),
                   **(self._backend.propagate(decisions) or {})}
        return {option.name: implied[option.name] for option in question.options
                if option.name in implied and self._is_asked(option)
                and option.name not in (question.answer or {})
                and not (option.is_typed and implied[option.name])}

    def _decisions_before(self, question: SessionQuestion) -> Decisions:
        """The decisions that an answer to the question has to respect (see answer_question)."""
        turn = None if question.is_preset else question.turn
        return self._get_decisions(
            other for other in self._session.questions if other is not question
            and (turn is None or (other.turn is not None and other.turn < turn)))

    def get_possible_options(self) -> List[SessionOption]:
        """Return options for the current question that the user can choose or change.

        They are the ones that no other decision forces. Hidden features are left out, and so are
        the mandatory boolean ones: they come with their parent, without a choice.  Mandatory typed
        features are included, because they need a value.
        """
        locked = self._get_locked_options()
        return [option for option in self.get_current_question().options
                if option.name not in locked and self._is_asked(option)]

    def get_current_question_type(self) -> str:
        """Return the type of the question: 'alternative', 'or', 'cardinality' or 'optional'."""
        return self.get_current_question().type

    def get_current_status(self) -> Dict[str, Any]:
        """Return a dictionary describing the current question."""
        question = self.get_current_question()
        decisions = self._decisions_before(question)
        locked = self._get_locked_options()
        options = [option for option in question.options
                   if option.name not in locked and self._is_asked(option)]
        return {
            'currentQuestion': question.name,
            'currentQuestionType': question.type,
            'currentQuestionIndex': self._session.current_question_index,
            'currentQuestionAttributes': get_attributes(question.feature),
            'title': question.title,
            'description': question.description,
            'path': [feature.name for feature in reversed(_get_ancestors(question.feature))],
            'minimum': question.minimum,
            'maximum': question.maximum,
            'isAnswered': self._is_answered(question),
            'isFirstQuestion': self.is_first_question(),
            'isLastQuestion': self.is_last_question(),
            'possibleOptions': [
                {'id': n, **self._describe_option(question, option)}
                for n, option in enumerate(options)
            ],
            # What the model or other decisions have already settled, and which ones.
            'lockedOptions': [
                {**_describe(self._session.options_by_name[name]), 'value': value,
                 'reasons': find_reasons(self._backend, decisions, name, value)}
                for name, value in locked.items()
            ],
        }

    def _describe_option(self, question: SessionQuestion, option: SessionOption) -> Dict[str, Any]:
        lowest, highest = (self._backend.bounds(option.name) if option.feature.is_numerical()
                           else (None, None))
        return {
            **_describe(option),
            'featureType': option.feature.feature_type,
            'value': (question.answer or {}).get(option.name),
            'isRequired': option.status is OptionStatus.SELECTED and (
                option.origin is Origin.PROPAGATED or bool(option.feature.is_mandatory())),
            'lowest': lowest,
            'highest': highest,
        }

    def get_progress(self) -> List[Dict[str, Any]]:
        """The questions that the session has so far, in order. Answers can add or remove some."""
        return [
            {
                'index': index,
                'question': question.name,
                'type': question.type,
                'label': question.label,
                'attributes': get_attributes(question.feature),
                'depth': _depth(question.feature),
                'isCurrent': index == self._session.current_question_index,
                'isAnswered': self._is_settled(question),
                'selected': [option.name for option in question.options
                             if option.status is OptionStatus.SELECTED
                             and self._is_asked(option)],
            }
            for index, question in ((i, self._session.questions[i]) for i in self._sequence)
            if self._is_open(question)
        ]

    def get_summary(self) -> Dict[str, Any]:
        """Whether the configuration is ready to use.

        ``isComplete`` says that no question needs an answer. ``isValidAsIs`` says that leaving
        out the undecided features gives a product; if not, ``complete`` finds one.
        """
        undecided = [name for name, value in self._get_configuration().items() if value is None]
        is_complete = not self.get_pending_questions()
        rest = dict.fromkeys(undecided, False)
        return {
            'isComplete': is_complete,
            'undecided': undecided,
            'isValidAsIs': is_complete and not self._has_numbers_to_find()
            and self._backend.is_consistent({**self._get_decisions(), **rest}),
        }


def _is_chosen(value: Any) -> bool:
    return value is not None and value is not False  # 0 and '' are values


def _is_valid_value(option: SessionOption, value: Any) -> bool:
    if isinstance(value, bool):
        return True
    feature_type = option.feature.feature_type
    if feature_type is FeatureType.STRING:
        return isinstance(value, str)
    if feature_type is FeatureType.INTEGER:
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    return (feature_type is FeatureType.REAL and isinstance(value, (int, float))
            and math.isfinite(value))


def _default_value(option: SessionOption) -> Any:
    """The value of the attribute ``default`` of the feature, None if there is none."""
    value = get_attributes(option.feature).get('default')
    if value is None or value is False:
        return None
    if not option.is_typed:
        return True
    return value if _is_valid_value(option, value) else None


def _describe(option: SessionOption) -> Dict[str, Any]:
    return {'name': option.name, 'label': option.label, 'description': option.description,
            'attributes': get_attributes(option.feature)}


def _get_ancestors(feature: Any) -> List[Any]:
    """The parent of the feature, its parent and so on up to the root."""
    result = []
    parent = feature.get_parent()
    while parent is not None:
        result.append(parent)
        parent = parent.get_parent()
    return result


def _depth(feature: Any) -> int:
    return len(_get_ancestors(feature))
