"""
Module entry point enabling ``python -m pygie``.

Running the package as a module delegates to :func:`pygie.core.main`, which
launches the Fire-generated command-line interface, the same as the
``pygie-client`` console script.
"""

from __future__ import annotations

from pygie.core import main

if __name__ == "__main__":
    main()
