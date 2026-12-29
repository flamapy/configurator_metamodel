# configurator_metamodel

[![CI](https://github.com/flamapy/configurator_metamodel/actions/workflows/lint.yml/badge.svg)](https://github.com/flamapy/configurator_metamodel/actions)
[![PyPI](https://img.shields.io/pypi/v/flamapy-configurator)](https://pypi.org/project/flamapy-configurator/)
[![Python](https://img.shields.io/pypi/pyversions/flamapy-configurator)](https://pypi.org/project/flamapy-configurator/)
[![License](https://img.shields.io/github/license/flamapy/configurator_metamodel)](LICENSE)

A [Flamapy](https://flamapy.github.io/) plugin that transforms a Feature Model into an
interactive configurator.  It guides users through a sequence of questions—one per
feature group—and uses a solver to reject inconsistent selections in real time.

## Features

- Loads Feature Models in **UVL** format via `flamapy-fm`
- Converts the FM into an ordered list of **questions** and **options**
- **Two interchangeable solver backends** — choose based on your model:
  - **PySAT / Glucose3** (default) — fast SAT-based unit propagation for boolean models
  - **Z3 SMT solver** — full support for typed features (`INTEGER`, `REAL`, `STRING`) and arithmetic cross-tree constraints
- **Asks only what matters**: one question per group, and only about the branches the user selected
- **Answers can be changed** at any time: the later ones that still fit are kept
- **Explanations**: why a feature is forced, which decisions clash, and how to solve it
- Completes a partial configuration, and starts from a previous one
- Full **undo** support: revert the last change at any point
- Exposes a clean dictionary-based API suitable for embedding in web or CLI apps

## Installation

```bash
pip install flamapy-configurator
```

For typed-feature models (INTEGER, REAL, STRING), also install the Z3 extra:

```bash
pip install "flamapy-configurator[z3]"
```

Or install from source:

```bash
git clone https://github.com/flamapy/configurator_metamodel
cd configurator_metamodel
pip install -e .           # PySAT backend only
pip install -e ".[z3]"     # PySAT + Z3 backends
```

### Requirements

| Package | Version | Required |
|---------|---------|---------|
| `flamapy-fw` | ~3.0.0 | always |
| `flamapy-fm` | ~3.0.0 | always |
| `flamapy-sat` | ~3.0.0 | always |
| `flamapy-z3` | ~3.0.0 | only for Z3 backend |
| Python | ≥ 3.11 | always |

## Choosing a solver backend

Pass `solver='pysat'` (default), `solver='z3'` or `solver='auto'` (Z3 only if the model needs it)
to `FmToConfigurator`:

| Scenario | Recommended backend |
|----------|-------------------|
| Pure boolean feature model | `pysat` (faster) |
| Model with `Integer` / `Real` / `String` features | `z3` |
| Arithmetic cross-tree constraints (`price > 10`, `qty >= 2`) | `z3` |

```python
from flamapy.metamodels.configurator_metamodel.transformation.fm_to_configurator import FmToConfigurator

# Boolean model — PySAT (default)
configurator_model = FmToConfigurator(fm).transform()

# Typed-feature model — Z3
configurator_model = FmToConfigurator(fm, solver='z3').transform()
```

### How each backend propagates constraints

After each answer the backend checks whether some product has the current decisions, and finds
the *backbone*: the features that all of those products have, or that none has.

- **PySAT** does it on the CNF encoding of the feature model. It is fast (about 0.1 s with 1,100
  features) but only knows whether a feature is selected: it ignores typed values.
- **Z3** makes one SMT call per undecided feature. It is slower (about 0.25 s for the same model)
  but handles typed values and arithmetic constraints.

## Quick start

```python
from flamapy.metamodels.fm_metamodel.transformations import UVLReader
from flamapy.metamodels.configurator_metamodel.transformation.fm_to_configurator import FmToConfigurator
from flamapy.metamodels.configurator_metamodel.operations.configure import Configure

# 1. Load a feature model
fm = UVLReader('model.uvl').transform()

# 2. Build the configurator model — use solver='z3' for typed features
configurator_model = FmToConfigurator(fm).transform()

# 3. Create and start the configure operation
op = Configure()
op.execute(configurator_model)
op.start()

# 4. Iterate through questions
while not op.is_finished():
    status = op.get_current_status()
    print(f"\nQuestion: {status['currentQuestion']} ({status['currentQuestionType']}, "
          f"choose {status['minimum']} to {status['maximum']})")
    for opt in status['possibleOptions']:
        print(f"  [{opt['id']}] {opt['name']}  (type: {opt['featureType']})")

    # Answer with a dict {option_name: value}: True, or a number or text for typed features.
    # What is left out stays undecided, unless the model decides it.
    choice_name = status['possibleOptions'][0]['name']
    if op.answer_question({choice_name: True}):
        op.next_question()
    else:
        print(op.feedback.problem, op.feedback.conflict, op.feedback.repairs)
        break

print(op.get_result())
```

### Typed-feature example (Z3 backend)

```python
# model.uvl contains: Integer SpicyLevel, with constraint SpicyLevel >= 1 & SpicyLevel <= 5
fm = UVLReader('model.uvl').transform()
configurator_model = FmToConfigurator(fm, solver='z3').transform()

op = Configure()
op.execute(configurator_model)
op.start()

while not op.is_finished():
    status = op.get_current_status()
    answer = {}
    for opt in status['possibleOptions']:
        feature_type = opt['featureType'].name  # 'BOOLEAN', 'INTEGER', 'REAL', 'STRING'
        if feature_type == 'INTEGER':
            answer[opt['name']] = 3
        elif feature_type == 'REAL':
            answer[opt['name']] = 9.99
        elif feature_type == 'STRING':
            answer[opt['name']] = 'Margherita'
        elif not answer:
            answer[opt['name']] = True
    op.answer_question(answer)
    op.next_question()
```

## API reference

### `FmToConfigurator(source_model, solver='pysat')`

Transforms a `FeatureModel` into a `ConfiguratorModel`. `FmToConfiguratorPreOrder` takes the same
arguments and asks about each feature before its children, which is what most users expect.

| Parameter | Type | Description |
|-----------|------|-------------|
| `source_model` | `FeatureModel` | The feature model to configure. |
| `solver` | `str` | Backend to use: `'pysat'` (default), `'z3'` or `'auto'`. |

| Method | Description |
|--------|-------------|
| `transform()` | Run the transformation and return the `ConfiguratorModel`. |

### `Configure`

The main operation class.  Call `execute(model)` to initialise.

| Method | Returns | Description |
|--------|---------|-------------|
| `start()` | `None` | Advance to the first question. |
| `get_current_status()` | `dict` | The current question: type, limits, options (with value, range and attributes) and the options that are already settled, with the reasons. |
| `answer_question(answer, retract=())` | `bool` | Answer with a `{name: value}` dict; returns `False` and changes nothing if it is not valid. `retract` takes back earlier decisions, as in `feedback.repairs`. |
| `feedback` | `Feedback` | About the last change: `problem`, `conflict` and `repairs` if it was rejected; `effects` and `removed` if not. |
| `next_question()` | `bool` | Move to the next question; `False` when finished. |
| `previous_question()` | `bool` | Move to the previous question, keeping the answers; `False` when at the start. |
| `go_to(index)` | `bool` | Move to any question of `get_progress()`. |
| `finish()` | `bool` | Move to the end; `False` if a question still needs an answer. |
| `undo_answer()` | `bool` | Revert the last change. |
| `explain(name)` | `dict` | The decisions that force a feature. |
| `complete()` | `bool` | Let the solver decide the rest, with few features. Prefers those with a `default` attribute. |
| `load(configuration)` | `dict` | Start from a configuration; returns what could not be used. |
| `get_progress()` | `list` | The questions so far, answered or not. |
| `get_summary()` | `dict` | Whether all is answered (`isComplete`) and leaving out the undecided features gives a product (`isValidAsIs`). |
| `is_finished()` | `bool` | `True` when all questions have been answered. |
| `get_result()` | `dict` | Current configuration as `{feature_name: value}`, `None` if undecided. |
| `get_configuration()` | `Configuration` | The decided features, and whether the user or the solver decided each one. |

### Changes from 2.x

- `previous_question()` keeps the answers. Use `undo_answer()` to take back the last change.
- An answer without enough options for its group is rejected, instead of ending in an invalid result.
- A feature with several groups has one question for each, and there is a new type, `cardinality`.
- Questions about features that the user did not select are skipped.

## Running the tests

```bash
make test        # pytest tests/ -sv
make cov         # coverage report + html
```

## License

GPLv3+.  See [LICENSE](LICENSE) for details.
