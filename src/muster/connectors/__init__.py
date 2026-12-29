"""Record-source connectors: systems of record that work orders are built from.

A record source opts into a connector through its ``query``, written as
``<connector>:<resource>[?<params>]`` -- for example ``stripe:charges?limit=50`` or
``shopify:orders?financial_status=paid``. A query without a known prefix keeps using the
records seeded on the source, which is what the demo kit and the tests rely on.

Every connector returns records in the same shape:

* the system's own fields, nested as the system returns them, so a mapping can name
  ``customer.id`` or ``payment_method_details.card.last4``;
* amounts as decimal strings in major units, never floats or minor units;
* ``updated_at`` as an ISO 8601 timestamp with a timezone;
* ``status_set_by`` naming the system itself, because a status on a Stripe charge is
  set by Stripe and cannot be written by a customer;
* anything a person typed -- descriptions, notes, metadata -- moved under ``free_text``,
  where a field mapping is refused outright.
"""

from muster.connectors.base import ConnectorError, HttpConnector, parse_query
from muster.connectors.erp import ErpConnector
from muster.connectors.routing import ConnectorRecordFetcher
from muster.connectors.shopify import ShopifyConnector
from muster.connectors.stripe import StripeConnector

__all__ = [
    "ConnectorError",
    "ConnectorRecordFetcher",
    "ErpConnector",
    "HttpConnector",
    "ShopifyConnector",
    "StripeConnector",
    "parse_query",
]
