"""
Run the command-line interface as ``python -m pygie``.

The ``pygie-client`` console script runs the same :func:`pygie.cli.cli`.
"""

from pygie.cli import cli

if __name__ == "__main__":
    cli()
