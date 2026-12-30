# flamapy-configurator

`flamapy-configurator` is a [flamapy](https://flamapy.org) plugin that turns a feature model into an
interactive configurator: it asks questions, and a solver makes sure that the answers always lead to a
valid product.

To use it in the browser, without writing code, see [conf.engine](https://github.com/flamapy/flamapy.conf).

## Installation

```bash
pip install flamapy-configurator
pip install "flamapy-configurator[z3]"   # also for models with numbers, texts or arithmetic
```

## Usage

```python
from flamapy.metamodels.fm_metamodel.transformations import UVLReader
from flamapy.metamodels.configurator_metamodel.transformation import FmToConfigurator
from flamapy.metamodels.configurator_metamodel.operations import Configure

fm = UVLReader('model.uvl').transform()
configurator = FmToConfigurator(fm).transform()

operation = Configure().execute(configurator)
operation.start()
while not operation.is_finished():
    question = operation.get_current_status()
    option = question['possibleOptions'][0]['name']
    if not operation.answer_question({option: True}):
        print(operation.feedback.conflict, operation.feedback.repairs)
        break
    operation.next_question()

print(operation.get_result())
```

Numbers and texts are answered with their value, as in `{'Cores': 4}`. They need `Configure(solver='z3')`,
or `solver='auto'`, which uses Z3 only for the models that need it. The default is `'pysat'`.

## Transformations

| Transformation | Class |
|---|---|
| Feature model to configurator | `FmToConfigurator` |
| Configurator to feature model | `ConfiguratorToFm` |

## Operations

`Configure` is the only operation. These are its main methods:

| Method | Use |
|---|---|
| `start()`, `next_question()`, `previous_question()`, `go_to(index)` | Move between the questions |
| `get_current_status()` | The current question and its options |
| `answer_question(answer)` | Answer it. `False` if the answer is not valid; `feedback` says why |
| `undo_answer()` | Take back the last change |
| `explain(name)` | The answers that force a feature |
| `complete()` | Let the solver decide the rest |
| `load(configuration)` | Start from a previous result |
| `get_result()` | The configuration, as `{name: value}`. `None` is undecided |

## UVL attributes

These attributes of the features change how the configurator asks. All are optional, and none of them
changes which products are valid.

| Attribute | Example | Use |
|---|---|---|
| `question` | `question 'Which screen?'` | The question about the children of the feature |
| `option` | `option 'Touch screen'` | The name of the feature for the user |
| `desc` | `desc 'Works with a pen'` | An explanation |
| `order` | `order 2` | Its place among its siblings |
| `topics` | `topics ['security']` | What the feature is about, for the profiles |
| `hidden` | `hidden` | Never shown as an option, because it follows from the constraints |
| `default` | `default true` | What `complete()` prefers |
| `profiles` | See below | Only in the root feature |

## Profiles

A profile adapts the questions to one kind of user. It is chosen with `Configure(profile='security')`.

```
features
    Kernel {profiles {
            security {title 'Security engineer', first ['security', 'Arch'], last ['embedded'],
                      skip ['Debug'], values {Lockdown true}}}}
```

`first` and `last` have the features and topics to ask first and last, `skip` the ones not to ask
about, and `values` the starting answers.

## Create a configurator

A configurator can also be written in Python, and saved in UVL:

```python
from flamapy.metamodels.fm_metamodel.transformations import UVLWriter
from flamapy.metamodels.configurator_metamodel.models import (
    Condition, ConfiguratorConstraint, ConfiguratorModel, Option, Question)
from flamapy.metamodels.configurator_metamodel.transformation import ConfiguratorToFm

trip = ConfiguratorModel('Trip', questions=[
    Question('Kind', 'Where to?', is_group=True, minimum=1, maximum=1, options=[
        Option('Beach'), Option('City'), Option('Mountain')]),
    Question('Tour', 'Which tour?', is_group=True, minimum=1, maximum=1, options=[
        Option('Bus'), Option('Walk')], shown_if=Condition(['Beach', 'City'])),
], constraints=[ConfiguratorConstraint('excludes', 'Beach', 'Bus')])

UVLWriter('trip.uvl', ConfiguratorToFm(trip).transform()).transform()
```

[`examples/ubuntu_installation.py`](examples/ubuntu_installation.py) is a complete one, with every kind of
question, rules, arithmetic and five profiles.

## Changes from 2.x

- `ConfiguratorModel` only describes the configurator. The answers and the solver are in `Configure`,
  so the solver is chosen with `Configure(solver=...)`, and not in `FmToConfigurator`.
- Each feature is asked before its children, and only if its parent is selected.
- `previous_question()` keeps the answers. Use `undo_answer()` to take back the last change.
- An answer without enough options for its group is rejected.
- A feature with several groups has one question for each, and there is a new type, `cardinality`.

## License

GPL-3.0-or-later.
