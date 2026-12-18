"""This module tests pygie.datasets: the dataset registry."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For raises

from pygie import DATASETS, GIE, datasets  # For the dataset specs and their helpers
from pygie import client as client_module  # For the platform name helper


# --------------------------------------------------------------------------- #
# Registry and parameters
# --------------------------------------------------------------------------- #
def test_datasets_and_dataset_properties() -> None:
    """This function checks that the registry lists every dataset with its endpoint and units."""
    table = GIE.datasets()
    assert list(table["key"]) == list(DATASETS)
    assert list(table.columns) == ["key", "platform", "endpoint", "title", "units"]
    storage = DATASETS["storage"]
    assert storage.url == "https://agsi.gie.eu/api"
    assert storage.units["gas_in_storage"] == "TWh"
    assert storage.is_series
    assert (
        DATASETS["lng_unavailability"].url == "https://alsi.gie.eu/api/unavailability"
    )
    assert not DATASETS["umm"].is_series
    assert "1000 m3 LNG" in str(table.set_index("key").loc["lng", "units"])


def test_known_series_and_platform() -> None:
    """This function checks that dataset and platform spellings resolve, others fail clearly."""
    assert datasets._known(" Storage ").key == "storage"
    with pytest.raises(ValueError, match="Unknown dataset 'gas'"):
        datasets._known("gas")
    with pytest.raises(ValueError, match="not a daily time series"):
        datasets._series_spec("umm")
    assert datasets._platform("LNG") == "alsi"
    assert datasets._platform("agsi") == "agsi"
    with pytest.raises(ValueError, match="'storage' \\(AGSI\\+\\) or 'lng'"):
        datasets._platform("iip")
    assert client_module._platform_name("alsi") == "lng"
    assert client_module._platform_name("agsi") == "storage"
