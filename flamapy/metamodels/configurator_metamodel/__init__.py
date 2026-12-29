from flamapy.core.manifest import PluginManifest
from flamapy.core.models.language_level import LanguageLevel, MajorLevel, MinorLevel

# Typed features and arithmetic constraints need the optional Z3 backend (flamapy-z3).
MANIFEST = PluginManifest(
    name='configurator',
    extension='configurator_metamodel',
    supported_level=LanguageLevel(MajorLevel.TYPE, {
        MinorLevel.STRING_CONSTRAINTS, MinorLevel.AGGREGATE_FUNCTION,
        MinorLevel.GROUP_CARDINALITY}),
)
