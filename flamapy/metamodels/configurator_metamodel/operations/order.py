from abc import ABC, abstractmethod
from typing import List, Tuple

from flamapy.metamodels.configurator_metamodel.models import Profile
from flamapy.metamodels.configurator_metamodel.operations.session import (
    Session,
    SessionQuestion,
)


class OrderPolicy(ABC):
    """Decides in which order a session asks its questions.

    It only decides what comes next. It does not change which configurations are valid, nor which
    answers stay when some no longer fit together.
    """

    @abstractmethod
    def arrange(self, session: Session) -> List[int]:
        """The indexes of all the questions of the session, in the order to ask them.

        A question can go before the one that has its parent as an option. Then it is asked even
        if the parent is undecided, and choosing one of its options also selects the parent.
        """


class ModelOrder(OrderPolicy):
    """The order of the questions of the model."""

    def arrange(self, session: Session) -> List[int]:
        return list(range(len(session.questions)))


class ProfileOrder(OrderPolicy):
    """What a profile puts first, then the rest as in another policy, and then what it puts last."""

    def __init__(self, profile: Profile, rest: OrderPolicy) -> None:
        self.profile = profile
        self.rest = rest

    def arrange(self, session: Session) -> List[int]:
        with_question = {question.name for question in session.questions}

        def key(index: int) -> Tuple[int, int]:
            return self._get_place(session.questions[index], with_question)
        return sorted(self.rest.arrange(session), key=key)

    def _get_place(self, question: SessionQuestion, with_question: set[str]) -> Tuple[int, int]:
        place_of_all = self.profile.find(question.feature)
        places = [place_of_all]
        if place_of_all is None or place_of_all[0] == 'skip':
            # A feature without children has no question: it is an option of this one.
            places = [self.profile.find(option.feature) for option in question.options
                      if option.name not in with_question]
        groups = {'first': 0, 'last': 2}
        return min(((groups[place[0]], place[1]) for place in places
                    if place is not None and place[0] in groups), default=(1, 0))
