"""A configurator as questions, options and constraints, from and to a feature model."""
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from flamapy.core.exceptions import FlamaException
from flamapy.metamodels.configurator_metamodel.models import (
    Condition,
    ConfiguratorModel,
    ConfiguratorConstraint,
    Option,
    Profile,
    Question,
)
from flamapy.metamodels.configurator_metamodel.operations import Configure
from flamapy.metamodels.configurator_metamodel.transformation import (
    ConfiguratorToFm,
    FmToConfigurator,
)
from flamapy.metamodels.fm_metamodel.models.feature_model import FeatureModel
from flamapy.metamodels.fm_metamodel.transformations import UVLReader, UVLWriter
from .conftest import requires_z3


def _write_and_read(model: FeatureModel, tmp_path: Path) -> FeatureModel:
    path = str(tmp_path / "written.uvl")
    UVLWriter(path, model).transform()
    return UVLReader(path).transform()


def _read(tmp_path: Path, uvl: str) -> FeatureModel:
    path = tmp_path / "model.uvl"
    path.write_text(uvl)
    return UVLReader(str(path)).transform()


def _describe(model: FeatureModel) -> dict[str, Any]:
    """What a model says, without the order of anything."""
    return {
        "features": {feature.name: (
            feature.feature_type, feature.is_abstract, {
                attribute.name: attribute.default_value for attribute in feature.get_attributes()
                if attribute.name != "order"}) for feature in model.get_features()},
        "relations": Counter((
            feature.name, relation.card_min,
            min(relation.card_max, len(relation.children)) if relation.card_max >= 0
            else len(relation.children),
            frozenset(child.name for child in relation.children))
            for feature in model.get_features() for relation in feature.get_relations()),
        "constraints": Counter(UVLWriter.serialize_constraint(constraint).replace(" ", "")
                               for constraint in model.get_constraints()),
    }


def _travel(model: FeatureModel) -> FeatureModel:
    """To a configurator, to JSON and back."""
    data = json.loads(json.dumps(FmToConfigurator(model).transform().to_dict()))
    return ConfiguratorToFm(ConfiguratorModel.from_dict(data)).transform()


KERNEL = """features
    Trip {option 'My trip', profiles {quick {title 'Quick', first ['City'], values {Insurance true}}}}
        mandatory
            Kind {question 'Where to?', option 'Place', order 2}
                alternative
                    Beach {price 10}
                    City {option 'A city', order 1}
                        mandatory
                            Integer Museums
                        optional
                            Guide {desc 'Speaks English', topics ['help']}
                                or
                                    Morning
                                    Evening
            People {order 1}
                mandatory
                    Integer Adults
                    Lead
                [1..2]
                    Young
                    Old
                    Baby
        optional
            Tour {hidden, question 'Which tour?'}
                alternative
                    Bus
                    Walk
            Insurance {default true}
            Real Budget
constraints
    Tour <=> Beach | City
    Beach => Insurance
    Bus => !Baby
    Adults >= 1
    Adults <= 9
    Museums => Museums >= 2
    Budget >= 5
    Bus & Walk => Adults > 3
"""


def test_a_model_as_questions(tmp_path: Path) -> None:
    configurator = FmToConfigurator(_read(tmp_path, KERNEL)).transform()
    assert (configurator.name, configurator.label) == ("Trip", "My trip")
    assert configurator.profiles == [
        Profile("quick", "Quick", first=["City"], values={"Insurance": True})]
    extras, people, kind, tour = configurator.questions
    assert [question.name for question in configurator.questions] == [
        "Trip", "People", "Kind", "Tour"]
    assert [option.name for option in extras.options] == ["Insurance", "Budget"]
    assert (kind.title, kind.label, kind.is_group, kind.minimum, kind.maximum) == (
        "Where to?", "Place", True, 1, 1)
    city, beach = kind.options
    assert beach.attributes == {"price": 10}
    museums, guide = city.questions[0].options
    assert (museums.is_required, museums.minimum, museums.maximum) == (True, 2, None)
    assert [option.name for option in guide.questions[0].options] == ["Morning", "Evening"]
    adults, lead = people.options
    assert (adults.type, adults.minimum, adults.maximum) == ("integer", 1, 9)
    assert lead.is_required
    assert (people.questions[0].name, people.questions[0].maximum) == ("People", 2)
    assert tour.shown_if == Condition(["Beach", "City"])
    assert "hidden" not in tour.attributes
    assert [(item.kind, item.source, item.target) for item in configurator.constraints] == [
        ("requires", "Beach", "Insurance"), ("excludes", "Bus", "Baby"),
        ("other", None, None), ("other", None, None)]
    # It is optional, so this is not only a limit: it also makes it required.
    assert configurator.constraints[2].text == "Budget >= 5"


def test_a_model_and_its_questions_say_the_same(tmp_path: Path) -> None:
    model = _read(tmp_path, KERNEL)
    copy = _write_and_read(_travel(model), tmp_path)
    assert _describe(copy) == _describe(model)
    assert FmToConfigurator(copy).transform() == FmToConfigurator(model).transform()


MODELS = sorted((Path(__file__).parent.parent / "resources").rglob("*.uvl"))


@pytest.mark.parametrize("path", MODELS, ids=lambda path: path.stem)
def test_the_models_of_the_resources(path: Path, tmp_path: Path) -> None:
    model = UVLReader(str(path)).transform()
    assert _describe(_write_and_read(_travel(model), tmp_path)) == _describe(model)


def test_a_configurator_without_a_feature_model(tmp_path: Path) -> None:
    configurator = ConfiguratorModel("Trip", "My trip", questions=[
        Question("Kind", "Where's the trip to?", is_group=True, minimum=1, maximum=1,
                           options=[Option("Beach"), Option("Big city"),
                                    Option("Mountain")]),
        Question("Tour", is_group=True, minimum=1, maximum=1,
                           shown_if=Condition(["Beach", "Big city"]),
                           options=[Option("Bus"), Option("Walk")]),
        Question("Extras", options=[Option("Guide")]),
    ], constraints=[ConfiguratorConstraint("excludes", "Beach", "Bus"),
                    ConfiguratorConstraint("other", text='Guide => "Big city" | Mountain')])
    model = _write_and_read(ConfiguratorToFm(configurator).transform(), tmp_path)

    operation = Configure().execute(FmToConfigurator(model).transform())
    operation.start()
    assert operation.get_current_status()["title"] == "Where’s the trip to?"
    operation.answer_question({"Big city": True})
    operation.next_question()
    assert operation.get_current_question().name == "Tour"
    operation.go_to(operation.session.question_of("Mountain"))
    operation.answer_question({"Mountain": True})
    operation.next_question()
    assert operation.get_current_question().name == "Extras"


@requires_z3
def test_the_limits_of_an_optional_number_do_not_select_it(tmp_path: Path) -> None:
    configurator = ConfiguratorModel("R", questions=[Question("R", options=[
        Option("Integer", type="integer", minimum=2, maximum=5),
        Option("Real", type="real", is_required=True, minimum=-1.5)])])
    model = _write_and_read(ConfiguratorToFm(configurator).transform(), tmp_path)
    operation = Configure(solver="z3").execute(FmToConfigurator(model).transform())
    operation.start()
    assert operation.get_result() == {"Integer": None, "Real": True}
    ranges = {option["name"]: (option["lowest"], option["highest"])
              for option in operation.get_current_status()["possibleOptions"]}
    assert ranges["Integer"] == (2, 5)
    assert not operation.answer_question({"Integer": 6, "Real": 0.5})
    assert operation.answer_question({"Real": 0.5})
    assert FmToConfigurator(model).transform().questions == configurator.questions


def _question(**values: Any) -> Question:
    return Question("Q", **{"options": [Option("A"), Option("B")],
                                      **values})


@pytest.mark.parametrize("configurator, message", [
    (ConfiguratorModel("A", questions=[_question()]), "repeated: A"),
    (ConfiguratorModel("R", questions=[_question(options=[Option("a.b")])]),
     "'a.b' cannot be a name"),
    (ConfiguratorModel("R", questions=[_question(is_group=True, minimum=3)]),
     "has 2 options, and asks for 3"),
    (ConfiguratorModel("R", questions=[_question(shown_if=Condition([]))]),
     "needs other options"),
    (ConfiguratorModel("R", questions=[_question(shown_if=Condition(["Z"]))]),
     "do not exist: Z"),
    (ConfiguratorModel("R", questions=[_question()], constraints=[
        ConfiguratorConstraint("other", text="A => B"), ConfiguratorConstraint("other", text="A =>")]),
     "cannot be understood.*: A =>$"),
    (ConfiguratorModel("R", questions=[_question()], constraints=[
        ConfiguratorConstraint("other", text=" ")]), "is empty"),
    (ConfiguratorModel("R", questions=[_question()], constraints=[
        ConfiguratorConstraint("requires", "A")]), "needs two options"),
    (ConfiguratorModel("R", questions=[_question()], constraints=[
        ConfiguratorConstraint("other", text=text) for text in ("A | B", "A => Z", "B | A", "B")]),
     "exist: (A => )?Z"),
    (ConfiguratorModel("R", questions=[_question(options=[
        Option("N", type="integer", minimum=3, maximum=1)])]), "minimum of 'N'"),
])
def test_what_is_wrong_in_a_configurator(configurator: ConfiguratorModel, message: str) -> None:
    with pytest.raises(FlamaException, match=message):
        ConfiguratorToFm(configurator).transform()


def test_extension() -> None:
    assert ConfiguratorModel.get_extension() == "configurator_metamodel"


def test_feature_cardinalities_are_kept(tmp_path: Path) -> None:
    model = _read(tmp_path, """features
    R cardinality [1..2]
        mandatory
            Q cardinality [1..4]
                alternative
                    A cardinality [1..3]
                    B
""")
    copy = _write_and_read(_travel(model), tmp_path)
    assert [(feature.name, feature.feature_cardinality.min, feature.feature_cardinality.max)
            for feature in copy.get_features()] == [
        ("R", 1, 2), ("Q", 1, 4), ("A", 1, 3), ("B", 1, 1)]


def test_the_order_of_the_model_is_kept(tmp_path: Path) -> None:
    """In the lists, the questions below an option are before the next ones of its feature."""
    model = _read(tmp_path, """features
    R
        mandatory
            First
                alternative
                    A
                    B
        optional
            Second
                optional
                    C
        mandatory
            Third
                or
                    D
                    E
        [1..2]
            Fourth {order 0}
                optional
                    F
            Fifth
""")
    asked = ["R", "R", "Fourth", "First", "Second", "Third"]
    configurator = FmToConfigurator(model).transform()
    for source in (model, _write_and_read(_travel(model), tmp_path)):
        operation = Configure().execute(FmToConfigurator(source).transform())
        assert [question.name for question in operation.session.questions] == asked
    # Without it, the order is the one of the lists.
    for question in configurator.questions:
        question.order = None
        for option in question.options:
            option.order = None
    names = [question.name for question in Configure().execute(configurator).session.questions]
    assert names == ["R", "R", "Second", "Fourth", "First", "Third"]


@pytest.mark.parametrize("children, questions", [
    # The group goes second, even if it has the first sibling.
    ("""        optional
            A {order 2}
        [1..2]
            B {order 0}
                or
                    D
                    E
            C
""", [["A"], ["B", "C"], ["D", "E"]]),
    # The options of the group stay in their place.
    ("""        optional
            A
        [1..2]
            B
            C
            D
                [0..1]
                    E
                    F
        optional
            G
""", [["A", "G"], ["B", "C", "D"], ["E", "F"]]),
])
def test_the_order_with_groups_and_single_options(
        tmp_path: Path, children: str, questions: list[list[str]]) -> None:
    model = _read(tmp_path, f"features\n    R\n{children}")
    for source in (model, _write_and_read(_travel(model), tmp_path)):
        session = Configure().execute(FmToConfigurator(source).transform()).session
        assert [[option.name for option in question.options]
                for question in session.questions] == questions


def test_the_imported_models_are_part_of_it(tmp_path: Path) -> None:
    (tmp_path / "sub.uvl").write_text("features\n    S\n        optional\n            X\n")
    model = _read(tmp_path, """imports
    sub as s
features
    R
        optional
            s.S
            A
constraints
    A => s.X
""")
    configurator = FmToConfigurator(model).transform()
    operation = Configure().execute(configurator)
    operation.start()
    assert operation.answer_question({"A": True})
    assert operation.get_result() == {"s.S": True, "A": True, "s.X": True}
    with pytest.raises(FlamaException, match="'s.S' cannot be a name"):  # UVL cannot read it
        ConfiguratorToFm(configurator).transform()
