import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from flamapy.core.models import VariabilityModel
from flamapy.core.operations.abstract_operation import Operation
from flamapy.metamodels.configuration_metamodel.models.configuration import Configuration
from flamapy.metamodels.configurator_metamodel.models import (
    ConfiguratorModel,
    Option,
    OptionStatus,
    Origin,
    Question,
)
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
    completion: Decisions


class Configure(Operation):
    """Interactive configuration operation for a ConfiguratorModel.

    Guides the user through a sequence of questions derived from the feature
    model, propagating constraints after every answer and supporting undo.

    The answers of the user are the only state. The rest follows from them: each answer is
    checked with the solver, which also gives the features that become forced. What nobody
    has decided is left undecided, until the user or ``complete`` decides it.

    The operation is solver-agnostic: it delegates all satisfiability and
    propagation work to the :class:`SolverBackend` stored on the model.
    Use ``FmToConfigurator(fm, solver='pysat')`` (default) for boolean models
    or ``FmToConfigurator(fm, solver='z3')`` for typed-feature models.
    """

    def __init__(self) -> None:
        self.result: int = 0
        self.configurator_model: Optional[ConfiguratorModel] = None
        self.feedback = Feedback()

    # ------------------------------------------------------------------
    # Flamapy Operation interface
    # ------------------------------------------------------------------

    def get_result(self) -> Dict[str, Any]:
        """Return the current configuration as a ``{feature_name: value}`` dict."""
        return self._get_configuration()

    def execute(self, model: VariabilityModel) -> 'Configure':
        """Attach the operation to *model*.  The backend is already initialised."""
        assert isinstance(model, ConfiguratorModel)
        self.configurator_model = model
        return self

    def get_configuration(self) -> Configuration:
        """The decided features, and whether the user or the propagation decided each one."""
        options = [option for question in self._model.questions for option in question.options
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
    def _model(self) -> ConfiguratorModel:
        assert self.configurator_model is not None
        return self.configurator_model

    @property
    def _backend(self) -> Any:
        assert self._model.solver_backend is not None, "No solver backend in the model."
        return self._model.solver_backend

    def _get_decisions(self, questions: Optional[Iterable[Question]] = None) -> Decisions:
        """What the user decided in these questions (all of them by default)."""
        result: Decisions = {}
        parents: Decisions = {}
        for question in self._model.questions if questions is None else questions:
            result.update(question.answer or {})
            if question.answer and not self._asked_after_parent(question):
                parents[question.name] = True
        # An answer about the children of a feature that has not been asked about selects it.
        return {**{name: value for name, value in parents.items()
                   if name in self._model.options_by_name}, **result}

    def _get_configuration(self) -> Dict[str, Any]:
        """Snapshot the current configuration as a plain dictionary."""
        return {option.name: None if option.status is OptionStatus.UNDECIDED else option.value
                for question in self._model.questions for option in question.options}

    def _refresh(self) -> None:
        """Derive the state of every option from the answers."""
        decisions = self._get_decisions()
        implied = self._backend.propagate(decisions) or {}
        implied = {**dict.fromkeys(self._model.core_features, True), **implied}
        for name in self._model.options_by_name:
            if name in decisions:
                self._model.set_state(name, decisions[name], Origin.USER)
            elif name in implied:
                self._model.set_state(name, implied[name], Origin.PROPAGATED)
            else:
                self._model.set_state(name, self._model.completion.get(name), Origin.COMPLETED)
        for name, value in self._model.completion.items():  # the values of forced features
            option = self._model.options_by_name[name]
            if option.is_typed and option.value is True and value is not False:
                self._model.set_state(name, value, Origin.COMPLETED)

    def _asked_after_parent(self, question: Question) -> bool:
        """Whether the parent of the question is an option of an earlier one, or the root."""
        if question.feature.is_root():
            return True
        parent = self._model.question_of(question.name)
        return parent is not None and parent < self._index(question)

    def _index(self, question: Question) -> int:
        return next(index for index, other in enumerate(self._model.questions)
                    if other is question)

    # ------------------------------------------------------------------
    # Which questions to ask
    # ------------------------------------------------------------------

    def _is_relevant(self, question: Question) -> bool:
        """Whether the parent of the question is in the configuration, or still can be asked."""
        if question.feature.is_root() or question.name not in self._model.options_by_name:
            return True
        status = self._model.options_by_name[question.name].status
        if self._asked_after_parent(question):
            return status is OptionStatus.SELECTED
        return status is not OptionStatus.DESELECTED

    def _is_open(self, question: Question) -> bool:
        """Whether there is something to ask, or that was asked and can be changed."""
        return self._is_relevant(question) and (bool(question.answer) or any(
            option.needs_number
            or (option.status is not OptionStatus.DESELECTED and option.is_typed)
            or (option.origin in {None, Origin.COMPLETED} and not option.is_structural)
            for option in question.options))

    def _missing(self, question: Question) -> int:
        """How many options have to be selected yet."""
        selected = sum(option.status is OptionStatus.SELECTED for option in question.options)
        return max(question.minimum - selected, 0)

    def _is_settled(self, question: Question) -> bool:
        return (question.answer is not None and self._missing(question) == 0
                and not any(option.needs_number for option in question.options))

    def _find_open(self, indexes: Iterable[int], pending: bool = False) -> Optional[int]:
        """The first open question, or the first one that also has no complete answer."""
        for index in indexes:
            question = self._model.questions[index]
            if self._is_open(question) and not (pending and self._is_settled(question)):
                return index
        return None

    def get_pending_questions(self) -> List[int]:
        """The indexes of the questions that still need an answer."""
        return [index for index, question in enumerate(self._model.questions)
                if self._is_open(question) and not self._is_settled(question)]

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Begin the configuration session by advancing to the first question."""
        self._refresh()
        self.next_question()

    def get_current_question(self) -> Question:
        """Return the question at the current index."""
        return self._model.questions[self._model.current_question_index]

    def next_question(self) -> bool:
        """Advance to the next question that has something to decide.

        After the last one, it goes back to the ones that were skipped or need another answer.

        Returns:
            ``True`` if a new question was found, ``False`` if the session is complete.
        """
        total = len(self._model.questions)
        current = self._model.current_question_index
        index = self._find_open(range(current + 1, total))
        if index is None:
            index = self._find_open(range(total), pending=True)
        self._model.current_question_index = total if index is None else index
        return index is not None

    def previous_question(self) -> bool:
        """Go back to the previous question, keeping all the answers.

        Returns:
            ``True`` if a previous question was found, ``False`` if already at the start.
        """
        index = self._find_open(range(self._model.current_question_index - 1, -1, -1))
        if index is None:
            return False
        self._model.current_question_index = index
        return True

    def go_to(self, index: int) -> bool:
        """Go to a question, answered or not.

        Returns:
            ``False`` if there is nothing to decide in it.
        """
        if self._find_open([index]) is None:
            return False
        self._model.current_question_index = index
        return True

    def finish(self) -> bool:
        """Go to the end, past the answered questions.

        Returns:
            ``False`` if some question still needs an answer.
        """
        if self.get_pending_questions():
            return False
        self._model.current_question_index = len(self._model.questions)
        return True

    def is_first_question(self) -> bool:
        """Return True if there is no question before the current one."""
        return self._find_open(range(self._model.current_question_index - 1, -1, -1)) is None

    def is_last_question(self) -> bool:
        """Return True if there is no question after the current one."""
        current = self._model.current_question_index
        return not self.is_finished() and self._find_open(
            range(current + 1, len(self._model.questions))) is None

    def is_finished(self) -> bool:
        """Return True if all questions have been answered."""
        return (
            len(self._model.questions)
            == self._model.current_question_index
        )

    # ------------------------------------------------------------------
    # Answering and undoing
    # ------------------------------------------------------------------

    def answer_question(self, answer: Dict[str, Any], retract: Iterable[str] = ()) -> bool:
        """Apply *answer* to the model and propagate constraints.

        A new answer has to fit all the others. Changing an answer keeps the ones of the
        earlier questions, and takes back what no longer fits in the later ones.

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
            names = {option.name for option in self._model.questions[index].options}
            self._model.questions[index].answer = {
                name: value for name, value in answer.items() if name in names}
        self._model.completion = {}

        if not (self._check_values(touched) and self._settle(fixed, given)
                and self._check_missing(touched)):
            self._restore(snapshot)
            LOGGER.debug("Answer rejected (%s); change rolled back.", self.feedback.problem)
            return False

        self._model.history.append(snapshot)
        self._explain_effects(before, touched)
        if self._find_open(range(self._model.current_question_index + 1,
                                 len(self._model.questions))) is None \
                and not self.get_pending_questions():
            self._model.current_question_index = len(self._model.questions)
        LOGGER.debug("Answer accepted.")
        return True

    def _touched_questions(self, answer: Dict[str, Any]) -> List[int]:
        """The questions that the answer is for: the current one if it is empty."""
        indexes = {self._model.question_of(name) for name in answer} - {None}
        if not indexes and not self.is_finished():
            indexes = {self._model.current_question_index}
        return sorted(index for index in indexes if index is not None)

    def _make_room(self, touched: List[int], retract: set[str]) -> List[int]:
        """Take decisions back, and return the questions whose answers have to stay."""
        questions = self._model.questions
        if retract:
            for question in questions:
                if question.answer is not None:
                    question.answer = {name: value for name, value in question.answer.items()
                                       if name not in retract}
            return touched
        if any(questions[index].answer is not None for index in touched):
            return sorted({*range(max(touched)), *touched})
        return list(range(len(questions)))

    def _check_values(self, touched: List[int]) -> bool:
        """Whether the answers have valid values, and not more options than allowed."""
        for index in touched:
            question = self._model.questions[index]
            answer = question.answer or {}
            invalid = [name for name, value in answer.items()
                       if not _is_valid_value(self._model.options_by_name[name], value)]
            if invalid:
                return self._reject('invalid_value', invalid)
            chosen = [name for name, value in answer.items() if value is not False]
            if len(chosen) > question.maximum:
                return self._reject('too_many', chosen)
        return True

    def _settle(self, fixed: List[int], given: List[Optional[Decisions]]) -> bool:
        """Check the fixed answers, and keep what fits of the others."""
        questions = self._model.questions
        others = [index for index, answer in enumerate(given)
                  if answer is not None and index not in fixed]
        for index in others:
            questions[index].answer = None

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
                question = self._model.questions[index]
                decisions = self._get_decisions()
                if self._asked_after_parent(question) and not question.feature.is_root() \
                        and self._backend.is_consistent({**decisions, question.name: False}):
                    continue
                question.answer = {}
                for name, value in (given[index] or {}).items():
                    if self._backend.is_consistent({**decisions, **question.answer, name: value}):
                        question.answer[name] = value
                    else:
                        self.feedback.removed[name] = value
                waiting.remove(index)
                progress = True
        for index in waiting:
            self.feedback.removed.update(given[index] or {})

    def _check_missing(self, touched: List[int]) -> bool:
        """Whether the answers have enough options, and a value for each number."""
        for index in touched:
            question = self._model.questions[index]
            skipped = not question.answer and not self._asked_after_parent(question)
            if self._missing(question) and self._is_relevant(question) and not skipped:
                return self._reject('too_few', [option.name for option in question.options])
            without_value = [option.name for option in question.options if option.needs_number]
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
        if not self._model.history:
            return False
        self.feedback = Feedback()
        self._restore(self._model.history.pop())
        return True

    def _get_answers(self) -> List[Optional[Decisions]]:
        return [question.answer for question in self._model.questions]

    def _snapshot(self) -> _Snapshot:
        return _Snapshot(self._model.current_question_index, self._get_answers(),
                         self._model.completion)

    def _restore(self, snapshot: _Snapshot) -> None:
        self._model.current_question_index = snapshot.index
        self._model.completion = snapshot.completion
        for question, answer in zip(self._model.questions, snapshot.answers):
            question.answer = answer
        self._refresh()

    # ------------------------------------------------------------------
    # Explanations
    # ------------------------------------------------------------------

    def explain(self, feature_name: str) -> Decisions:
        """The decisions that force a feature in or out of the configuration.

        Empty if nothing forces it, or if the model does so whatever the decisions are.
        """
        option = self._model.options_by_name[feature_name]
        if option.origin is not Origin.PROPAGATED:
            return {}
        return find_reasons(self._backend, self._get_decisions(), feature_name,
                            option.status is OptionStatus.SELECTED)

    def _explain_effects(self, before: Dict[str, Any], touched: List[int]) -> None:
        """Tell which features of other questions became forced, and why."""
        for name, option in self._model.options_by_name.items():
            if (before[name] == option.value or option.origin is not Origin.PROPAGATED
                    or self._model.question_of(name) in touched or self._is_obvious(option)):
                continue
            effect = {'name': name, 'value': option.value, 'reasons': None}
            if len(self.feedback.effects) < MAX_EXPLAINED:
                effect['reasons'] = self.explain(name)
            self.feedback.effects.append(effect)

    def _is_obvious(self, option: Option) -> bool:
        """Whether an option only follows its parent, so there is nothing to tell."""
        parent = self._model.options_by_name.get(option.feature.get_parent().name)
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
        if not self.get_pending_questions() \
                and all(value is not None for value in self._get_configuration().values()):
            return False
        self.feedback = Feedback()

        user_decisions = self._get_decisions()
        solution = self._backend.solution(self._choose_all(dict(user_decisions)))
        assert solution is not None, "The decisions of a session are always consistent."
        for question in sorted(self._model.questions, key=lambda item: _depth(item.feature)):
            if question.feature.is_root() or solution.get(question.name) is not False:
                question.answer = {**(question.answer or {}),
                                   **self._get_new_choices(question, solution)}
        self._model.completion = {name: solution[name] for name in self._model.options_by_name
                                  if name in solution and name not in self._get_decisions()}
        self._refresh()
        self._model.history.append(snapshot)
        self._model.current_question_index = len(self._model.questions)
        return True

    def _choose_all(self, decisions: Decisions) -> Decisions:
        for question in sorted(self._model.questions, key=lambda item: _depth(item.feature)):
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

    def _get_new_choices(self, question: Question, solution: Decisions) -> Decisions:
        """The options of the solution that are a choice, and not a consequence of others."""
        choices: Decisions = {}
        for option in question.options:
            value = solution.get(option.name, False)
            decisions = {**self._get_decisions(), **choices}
            if value is False or option.name in decisions or option.is_structural:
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
        self._model.completion = {}
        for question in self._model.questions:
            question.answer = None
        skipped = {name: value for name, value in configuration.items()
                   if name not in self._model.options_by_name and _is_chosen(value)
                   and name != self._model.feature_model.root.name}
        for question in self._model.questions:
            self._load_question(question, configuration, skipped)
        self._refresh()

        # What was left out goes last: it says less about what the user wants.
        excluded = {name: False for name, value in configuration.items()
                    if value is False and name in self._model.options_by_name
                    and self._model.options_by_name[name].status is OptionStatus.UNDECIDED}
        if excluded and self._backend.is_consistent({**self._get_decisions(), **excluded}):
            self._model.completion = excluded
            self._refresh()
        self._model.history.append(snapshot)
        self._model.current_question_index = -1
        pending = self.get_pending_questions()
        self._model.current_question_index = (
            pending[0] if pending else len(self._model.questions))
        return skipped

    def _load_question(self, question: Question, configuration: Dict[str, Any],
                       skipped: Decisions) -> None:
        chosen = {option.name: configuration[option.name] for option in question.options
                  if _is_chosen(configuration.get(option.name)) and not option.is_structural}
        answer: Decisions = {}
        for name, value in chosen.items():
            decisions = {**self._get_decisions(), **answer, name: value}
            if (_is_valid_value(self._model.options_by_name[name], value)
                    and len(answer) < question.maximum and self._backend.is_consistent(decisions)):
                answer[name] = value
            else:
                skipped[name] = value
        if any(option.name in configuration for option in question.options):
            question.answer = answer

    # ------------------------------------------------------------------
    # Status reporting
    # ------------------------------------------------------------------

    def _get_locked_options(self) -> Decisions:
        """The options of the current question that its answer cannot change.

        What the user chose there stays out, even if it has become forced by other decisions.
        """
        question = self.get_current_question()
        decisions = self._decisions_before(question)
        implied = {**dict.fromkeys(self._model.core_features, True),
                   **(self._backend.propagate(decisions) or {})}
        return {option.name: implied[option.name] for option in question.options
                if option.name in implied and not option.is_structural
                and option.name not in (question.answer or {})
                and not (option.is_typed and implied[option.name])}

    def _decisions_before(self, question: Question) -> Decisions:
        """The decisions that an answer to the question has to respect (see answer_question)."""
        questions = self._model.questions
        if question.answer is not None:
            questions = questions[:self._index(question)]
        return self._get_decisions(other for other in questions if other is not question)

    def get_possible_options(self) -> List[Option]:
        """Return options for the current question that the user can choose or change.

        They are the ones that no other decision forces. Mandatory boolean features are left
        out: they come with their parent and carry no user-facing choice.  Mandatory typed
        features are included, because they need a value.
        """
        locked = self._get_locked_options()
        return [option for option in self.get_current_question().options
                if option.name not in locked and not option.is_structural]

    def get_current_question_type(self) -> str:
        """Return the type of the question: 'alternative', 'or', 'cardinality' or 'optional'."""
        return self.get_current_question().type

    def get_current_status(self) -> Dict[str, Any]:
        """Return a dictionary describing the current question."""
        question = self.get_current_question()
        decisions = self._decisions_before(question)
        locked = self._get_locked_options()
        options = [option for option in question.options
                   if option.name not in locked and not option.is_structural]
        return {
            'currentQuestion': question.name,
            'currentQuestionType': question.type,
            'currentQuestionIndex': self._model.current_question_index,
            'currentQuestionAttributes': _get_attributes(question.feature),
            'path': [feature.name for feature in reversed(_get_ancestors(question.feature))],
            'minimum': question.minimum,
            'maximum': question.maximum,
            'isAnswered': question.answer is not None,
            'isFirstQuestion': self.is_first_question(),
            'isLastQuestion': self.is_last_question(),
            'possibleOptions': [
                {'id': n, **self._describe_option(question, option)}
                for n, option in enumerate(options)
            ],
            # What the model or other decisions have already settled, and which ones.
            'lockedOptions': [
                {'name': name, 'value': value,
                 'attributes': _get_attributes(self._model.options_by_name[name].feature),
                 'reasons': find_reasons(self._backend, decisions, name, value)}
                for name, value in locked.items()
            ],
        }

    def _describe_option(self, question: Question, option: Option) -> Dict[str, Any]:
        lowest, highest = (self._backend.bounds(option.name) if option.feature.is_numerical()
                           else (None, None))
        return {
            'name': option.name,
            'featureType': option.feature.feature_type,
            'attributes': _get_attributes(option.feature),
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
                'attributes': _get_attributes(question.feature),
                'depth': _depth(question.feature),
                'isCurrent': index == self._model.current_question_index,
                'isAnswered': self._is_settled(question),
                'selected': [option.name for option in question.options
                             if option.status is OptionStatus.SELECTED
                             and not option.is_structural],
            }
            for index, question in enumerate(self._model.questions) if self._is_open(question)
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
            'isValidAsIs': is_complete and self._backend.is_consistent(
                {**self._get_decisions(), **rest}),
        }


def _is_chosen(value: Any) -> bool:
    return value is not None and value is not False  # 0 and '' are values


def _is_valid_value(option: Option, value: Any) -> bool:
    if isinstance(value, bool):
        return True
    feature_type = option.feature.feature_type
    if feature_type is FeatureType.STRING:
        return isinstance(value, str)
    if feature_type is FeatureType.INTEGER:
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    return (feature_type is FeatureType.REAL and isinstance(value, (int, float))
            and math.isfinite(value))


def _default_value(option: Option) -> Any:
    """The value of the attribute ``default`` of the feature, None if there is none."""
    value = _get_attributes(option.feature).get('default')
    if value is None or value is False:
        return None
    if not option.is_typed:
        return True
    return value if _is_valid_value(option, value) else None


def _get_attributes(feature: Any) -> Dict[str, Any]:
    return {attribute.name: attribute.default_value for attribute in feature.get_attributes()}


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
