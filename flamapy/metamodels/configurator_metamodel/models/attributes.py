import math
from typing import Any, Dict, Iterator, List, Optional

from flamapy.core.models.ast import Node
from flamapy.metamodels.fm_metamodel.models.feature_model import Feature

# The UVL attributes that the configurator understands. The others, like a price, are data.
CONFIGURATOR_ATTRIBUTES = frozenset({
    'question', 'option', 'desc', 'order', 'topics', 'hidden', 'default', 'profiles'})


def get_attributes(feature: Feature) -> Dict[str, Any]:
    return {attribute.name: attribute.default_value for attribute in feature.get_attributes()}


def get_text(attributes: Dict[str, Any], *names: str) -> Optional[str]:
    """The first of these attributes that has a value."""
    return next((str(attributes[name]) for name in names if attributes.get(name) is not None),
                None)


def get_names(value: Any) -> List[str]:
    """The names in an attribute that has a list of them, or only one."""
    if isinstance(value, list):
        return [str(name) for name in value]
    return [] if value is None else [str(value)]


def get_names_of_terms(node: Optional[Node]) -> Iterator[str]:
    """The names of the features and attributes in a constraint."""
    if node is None:
        return
    yield from get_names_of_terms(node.left)
    yield from get_names_of_terms(node.right)
    if node.is_feature():
        yield node.data


def sort_siblings(features: List[Feature]) -> List[Feature]:
    """Sort by the attribute ``order``. The ones without a number there go last, as they were."""
    def key(feature: Feature) -> float:
        order = get_attributes(feature).get('order')
        if isinstance(order, (int, float)) and not isinstance(order, bool):
            return float(order)
        return math.inf
    return sorted(features, key=key)
