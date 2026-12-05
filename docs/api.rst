API reference
=============

Client
------

.. autoclass:: pygie.GIE
   :members:
   :undoc-members:
   :show-inheritance:

Cache
-----

.. data:: pygie.DEFAULT_CACHE_DIR

   Default ``cache_dir``: cache in ``~/.cache/pygie``.

   The home directory is resolved when the client is constructed, not at import.
   Pass ``cache_dir=None`` (or ``""``) instead to turn the on-disk cache off.
   The sentinel comes from `wrapkit <https://github.com/hmorao95/wrapkit>`_.

Data objects
------------

.. autoclass:: pygie.Dataset
   :no-members:

``pygie.DATASETS`` maps each short key (``storage``, ``lng``,
``storage_unavailability``, ``lng_unavailability``, ``umm``) to its
:class:`~pygie.Dataset`; ``GIE.datasets()`` lists them as a table.

Constants
---------

.. data:: pygie.BASE_URLS

   Root of each platform's API: ``https://agsi.gie.eu/api``,
   ``https://alsi.gie.eu/api`` and ``https://iip.gie.eu/api``.

.. data:: pygie.RATE_LIMIT

   GIE's request limit: 60 calls a minute, counted per IP address across
   AGSI+, ALSI and IIP (API documentation, section 7.3). The client never
   exceeds it.

.. autoexception:: pygie.RateLimitError
   :no-members:

.. data:: pygie.KEY_ENV

   ``GIE_API_KEY``: the environment variable read for the API key
   (``GIE_APIKEY`` is read when it is not set).

Command line
------------

.. autofunction:: pygie.main
