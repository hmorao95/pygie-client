API reference
=============

Every name below is also importable from :mod:`pygie` itself
(``from pygie import GIE``).

Client
------

.. autoclass:: pygie.client.GIE
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, retry_policy,
      logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent, announce_retry_kinds

Data objects
------------

.. autoclass:: pygie.datasets.Dataset
   :no-members:

``pygie.DATASETS`` maps each short key (``storage``, ``lng``,
``storage_unavailability``, ``lng_unavailability``, ``umm``) to its
:class:`~pygie.Dataset`; ``GIE.datasets()`` lists them as a table.

Constants
---------

.. data:: pygie.datasets.BASE_URLS

   Root of each platform's API: ``https://agsi.gie.eu/api``,
   ``https://alsi.gie.eu/api`` and ``https://iip.gie.eu/api``.

.. data:: pygie.client.RATE_LIMIT

   GIE's request limit: 60 calls a minute, counted per IP address across
   AGSI+, ALSI and IIP (API documentation, section 7.3). The client never
   exceeds it.

.. autoexception:: pygie.exceptions.RateLimitError
   :no-members:

.. data:: pygie.client.KEY_ENV

   ``GIE_API_KEY``: the environment variable read for the API key
   (``GIE_APIKEY`` is read when it is not set).

Command line
------------

.. autofunction:: pygie.cli.main

.. autofunction:: pygie.cli.cli
