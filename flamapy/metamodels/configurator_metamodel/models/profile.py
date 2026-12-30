from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from flamapy.core.exceptions import FlamaException
from flamapy.metamodels.configurator_metamodel.models.attributes import (
    get_attributes,
    get_names,
    get_text,
)
from flamapy.metamodels.fm_metamodel.models.feature_model import Feature

PROFILES = 'profiles'
_LISTS = ('first', 'last', 'skip')
_VALUES = 'values.'


@dataclass
class Profile:
    """How one kind of user goes through a model. It does not change what is valid.

    The lists have names of features and topics. Each one stands for the features with that name
    or that topic, and for the branches below them.
    """

    name: str
    title: str
    description: Optional[str] = None
    first: List[str] = field(default_factory=list)  # what to ask first, in this order
    last: List[str] = field(default_factory=list)   # and last
    skip: List[str] = field(default_factory=list)   # what not to ask
    values: Dict[str, Any] = field(default_factory=dict)  # the starting answers

    def find(self, feature: Optional[Feature]) -> Optional[Tuple[str, int]]:
        """The list that the feature is in, and its place there.

        If it is in several, the first list and the first place win. If it is in none, it is where
        the closest of its ancestors is.
        """
        while feature is not None:
            names = {feature.name, *get_names(get_attributes(feature).get('topics'))}
            for list_name in _LISTS:
                for index, name in enumerate(getattr(self, list_name)):
                    if name in names:
                        return list_name, index
            feature = feature.get_parent()
        return None


def read_profiles(root: Feature, features: Iterable[Feature]) -> Dict[str, Profile]:
    """The profiles in the attribute ``profiles`` of the root, by name.

    UVLReader gives the nested attributes as ``profiles.<profile>.<field>``.
    """
    found: Dict[str, Dict[str, Any]] = {}
    for path, value in get_attributes(root).items():
        prefix, _, rest = path.partition('.')
        if prefix == PROFILES and rest:
            name, _, field_name = rest.partition('.')
            fields = found.setdefault(name, {})
            if field_name:
                fields[field_name] = value

    names = {feature.name for feature in features}
    topics = {topic for feature in features
              for topic in get_names(get_attributes(feature).get('topics'))}
    return {name: _read_profile(name, fields, names - {root.name}, names | topics)
            for name, fields in found.items()}


def _read_profile(name: str, fields: Dict[str, Any], options: set[str],
                  known: set[str]) -> Profile:
    values = {key.removeprefix(_VALUES): value for key, value in fields.items()
              if key.startswith(_VALUES)}
    others = {key: value for key, value in fields.items() if not key.startswith(_VALUES)}
    lists = {key: get_names(others.pop(key, None)) for key in _LISTS}
    profile = Profile(name, get_text(others, 'title') or name, get_text(others, 'desc'),
                      values=values, **lists)

    unknown_fields = sorted(others.keys() - {'title', 'desc', 'values'})
    if unknown_fields:
        raise FlamaException(f"The profile '{name}' has unknown fields: "
                             f"{', '.join(unknown_fields)}.")
    unknown = sorted(({*profile.first, *profile.last, *profile.skip} - known)
                     | (values.keys() - options))
    if unknown:
        raise FlamaException(f"The profile '{name}' names features or topics that the model does "
                             f"not have: {', '.join(unknown)}.")
    return profile
