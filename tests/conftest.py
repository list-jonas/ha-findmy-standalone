from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    """Load the integration, without its worker thread."""
    with patch("custom_components.findmy_standalone.coordinator.Worker"):
        yield
