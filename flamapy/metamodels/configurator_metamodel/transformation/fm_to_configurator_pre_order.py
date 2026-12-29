from flamapy.metamodels.configurator_metamodel.transformation.fm_to_configurator import (
    FmToConfigurator,
)
from flamapy.metamodels.fm_metamodel.models.feature_model import Feature


class FmToConfiguratorPreOrder(FmToConfigurator):
    """Transform a FeatureModel into a ConfiguratorModel using pre-order traversal.

    Each feature is asked about before its children, in the order of the model, so the session
    only asks about the branches that the user has selected.
    """

    def _traverse(self, feature: Feature) -> list[Feature]:
        result = [feature]
        for child in feature.get_children():
            result.extend(self._traverse(child))
        return result
