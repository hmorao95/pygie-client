"""
This module holds the registry of GIE datasets: what each one is and where it is served.

:class:`Dataset` describes one dataset (its platform, endpoint, levels and
units); :data:`DATASETS` lists them by name. No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from dataclasses import dataclass  # For the immutable Dataset record

#: Root of each platform's API.
BASE_URLS: dict[str, str] = {
    "agsi": "https://agsi.gie.eu/api",
    "alsi": "https://alsi.gie.eu/api",
    "iip": "https://iip.gie.eu/api",
}


# --------------------------------------------------------------------------- #
# Dataset registry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Dataset:
    """
    This class describes one GIE dataset known by a short key.

    Attributes:
        key (str): Short name used throughout the package (``storage``).
        platform (str): ``agsi``, ``alsi`` or ``iip`` (a key of
            :data:`BASE_URLS`).
        path (str): Path below the platform's API root (``""`` for ``/api``).
        title (str): Human-readable description.
        measures (tuple[tuple[str, str], ...]): ``(column, unit)`` pairs of the
            numeric columns, melted into the tidy shape for the time series.
    """

    key: str
    platform: str
    path: str
    title: str
    measures: tuple[tuple[str, str], ...] = ()

    @property
    def url(self) -> str:
        """
        This method returns the endpoint's full URL.

        Returns:
            str: Platform root plus path.
        """
        root = BASE_URLS[self.platform]
        return f"{root}/{self.path}" if self.path else root

    @property
    def units(self) -> dict[str, str]:
        """
        This method returns the unit of each measure column.

        Returns:
            dict[str, str]: Column name to unit.
        """
        return dict(self.measures)

    @property
    def is_series(self) -> bool:
        """
        This method tells whether the dataset is a daily time series (tidy, incremental).

        Returns:
            bool: ``True`` for ``storage`` and ``lng``.
        """
        return self.key in {"storage", "lng"}


_TWH = "TWh"
_GWH_D = "GWh/d"
_PCT = "%"
_LNG_M3 = "1000 m3 LNG"

_DATASET_LIST = (
    Dataset(
        "storage",
        "agsi",
        "",
        "AGSI+ daily gas storage inventories (end of gas day)",
        (
            ("gas_in_storage", _TWH),
            ("consumption", _TWH),
            ("consumption_full", _PCT),
            ("injection", _GWH_D),
            ("withdrawal", _GWH_D),
            ("net_withdrawal", _GWH_D),
            ("working_gas_volume", _TWH),
            ("injection_capacity", _GWH_D),
            ("withdrawal_capacity", _GWH_D),
            ("contracted_capacity", _TWH),
            ("available_capacity", _TWH),
            ("covered_capacity", _PCT),
            ("full", _PCT),
            ("trend", _PCT),
        ),
    ),
    Dataset(
        "lng",
        "alsi",
        "",
        "ALSI daily LNG terminal inventories and send-out (end of gas day)",
        (
            ("inventory_lng", _LNG_M3),
            ("inventory_gwh", "GWh"),
            ("send_out", _GWH_D),
            ("dtmi_lng", _LNG_M3),
            ("dtmi_gwh", "GWh"),
            ("dtrs", _GWH_D),
            ("contracted_capacity", _GWH_D),
            ("available_capacity", _GWH_D),
            ("covered_capacity", _PCT),
        ),
    ),
    Dataset(
        "storage_unavailability",
        "agsi",
        "unavailability",
        "AGSI+ planned and unplanned storage unavailability reports",
        (("volume", _TWH), ("injection", _GWH_D), ("withdrawal", _GWH_D)),
    ),
    Dataset(
        "lng_unavailability",
        "alsi",
        "unavailability",
        "ALSI planned and unplanned LNG terminal unavailability reports",
        (("capacity", _GWH_D),),
    ),
    Dataset(
        "umm",
        "iip",
        "",
        "IIP urgent market messages (unavailability and other market information)",
        (
            ("unavailable_capacity", "see unavailable_unit"),
            ("available_capacity", "see available_unit"),
            ("technical_capacity", "see technical_unit"),
        ),
    ),
)

#: The datasets known by short key.
DATASETS: dict[str, Dataset] = {d.key: d for d in _DATASET_LIST}

# Spellings accepted where a platform (storage or LNG) is asked for.
_PLATFORM_ALIASES = {
    "storage": "agsi",
    "agsi": "agsi",
    "gas": "agsi",
    "lng": "alsi",
    "alsi": "alsi",
}


def _known(dataset: str) -> Dataset:
    """
    This function returns the :class:`Dataset` for a short key.

    Args:
        dataset (str): A key of :data:`DATASETS`.

    Returns:
        Dataset: Its description.

    Raises:
        ValueError: If the key is unknown.
    """
    spec = DATASETS.get(str(dataset).strip().lower())
    if spec is None:
        msg = f"Unknown dataset {dataset!r}: use one of {', '.join(DATASETS)}."
        raise ValueError(msg)
    return spec


def _series_spec(dataset: str) -> Dataset:
    """
    This function returns the :class:`Dataset` of a daily time series (``storage`` or ``lng``).

    Args:
        dataset (str): ``storage`` or ``lng``.

    Returns:
        Dataset: Its description.

    Raises:
        ValueError: If the dataset is not a time series.
    """
    spec = _known(dataset)
    if not spec.is_series:
        msg = (
            f"Dataset {dataset!r} is not a daily time series; tidy output and "
            "incremental updates need 'storage' or 'lng'."
        )
        raise ValueError(msg)
    return spec


def _platform(dataset: str) -> str:
    """
    This function turns ``storage``/``lng`` (or ``agsi``/``alsi``) into the platform key.

    Args:
        dataset (str): The spelling.

    Returns:
        str: ``agsi`` or ``alsi``.

    Raises:
        ValueError: If the spelling names neither platform.
    """
    platform = _PLATFORM_ALIASES.get(str(dataset).strip().lower())
    if platform is None:
        msg = f"Unknown dataset {dataset!r}: use 'storage' (AGSI+) or 'lng' (ALSI)."
        raise ValueError(msg)
    return platform
