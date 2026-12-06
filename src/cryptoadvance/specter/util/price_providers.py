import logging
from json.decoder import JSONDecodeError

import requests
from requests.exceptions import ConnectionError, HTTPError
from urllib3.exceptions import NewConnectionError

from ..specter_error import SpecterError, handle_exception
from ..util.requests_tools import failsafe_request_get

logger = logging.getLogger(__name__)

OZ_TO_G = 28.3495231

currency_mapping = {
    "usd": {
        "symbol": "$",
        "support": ["bitstamp", "coinbase", "spotbit_bitstamp", "spotbit_gemini"],
    },
    "eur": {
        "symbol": "€",
        "support": [
            "bitstamp",
            "coinbase",
            "spotbit_bitstamp",
            "spotbit_gemini",
        ],
    },
    "gbp": {
        "symbol": "£",
        "support": ["bitstamp", "coinbase", "spotbit_bitstamp", "spotbit_gemini"],
    },
    "chf": {
        "symbol": " Fr.",
        "support": ["coinbase"],
    },
    "aud": {
        "symbol": "$",
        "support": ["coinbase"],
    },
    "cad": {
        "symbol": "$",
        "support": ["coinbase"],
    },
    "nzd": {"symbol": "$", "support": ["coinbase"]},
    "hkd": {"symbol": "$", "support": ["coinbase"]},
    "jpy": {
        "symbol": "¥",
        "support": [
            "coinbase",
        ],
    },
    "rub": {"symbol": "₽", "support": ["coinbase"]},
    "ils": {"symbol": "₪", "support": ["coinbase"]},
    "jod": {"symbol": "د.ا", "support": ["coinbase"]},
    "twd": {"symbol": "$", "support": ["coinbase"]},
    "brl": {"symbol": " BRL", "support": ["coinbase"]},
    "xau": {
        "symbol": " oz. ",
        "support": ["coinbase"],
        "weight_unit_convertible": True,
    },
    "xag": {
        "symbol": " oz. ",
        "support": ["coinbase"],
        "weight_unit_convertible": True,
    },
    "xpt": {
        "symbol": " oz. ",
        "support": [],
        "weight_unit_convertible": True,
    },
    "xpd": {
        "symbol": " oz. ",
        "support": [],
        "weight_unit_convertible": True,
    },
}


def update_price(specter, current_user):
    try:
        price, symbol = get_price_at(specter, timestamp="now")
        specter.update_alt_rate(price, current_user)
        specter.update_alt_symbol(symbol, current_user)
        return True
    except SpecterError as e:
        handle_exception(e)
        logger.error(f"{e} while updating price")
    except Exception as e:
        handle_exception(e)
        return False


"""
    Tries to get the current BTC price based on the user provider preferences.
    Returns: (success, price, symbol)
"""


# (provider, currency) = specter.price_provider.split()


def get_price_at(specter, timestamp="now"):
    """returns a price and a currency-symbol at the timestamp"""
    try:
        if specter.price_check:

            requests_session = specter.requests_session(
                force_tor=("spotbit" in specter.price_provider)
            )
            # something like "spotbit_bitstamp":
            (exchange, currency) = _parse_exchange_currency(specter.price_provider)
            try:
                currency_symbol = currency_mapping[currency]["symbol"]
                weight_unit_convertible = currency_mapping[currency].get(
                    "weight_unit_convertible", False
                )
            except AttributeError:
                raise SpecterError(f"Currency not supported: {currency}")
            if exchange not in currency_mapping[currency]["support"]:
                raise SpecterError(
                    f"The currency {currency} is not supported on exchange {exchange}"
                )

            if specter.price_provider.startswith("bitstamp"):
                if timestamp == "now":
                    price = failsafe_request_get(
                        requests_session,
                        "https://www.bitstamp.net/api/v2/ticker/btc{}".format(currency),
                    )["last"]
                else:
                    price = requests_session.get(
                        "https://www.bitstamp.net/api/v2/ohlc/btc{}/?limit=1&step=86400&start={}".format(
                            currency, timestamp
                        )
                    ).json()["data"]["ohlc"][0]["close"]
            elif exchange == "coinbase":
                if timestamp == "now":
                    price = float(
                        failsafe_request_get(
                            requests_session,
                            f"https://api.coinbase.com/v2/prices/BTC-{currency.upper()}/spot",
                        )["data"]["amount"]
                    )
                else:
                    raise SpecterError("coinbase does not support historic prices")
            elif specter.price_provider.startswith("spotbit"):
                exchange = specter.price_provider.split("spotbit_")[1].split("_")[0]

                if timestamp == "now":

                    price = failsafe_request_get(
                        requests_session,
                        "http://r5sru63gzyrnaayaua2ydo32f4hf6vd33bq6qmtktx3wjoib2cwi2gqd.onion/api/now/{}/{}".format(
                            currency.upper(), exchange
                        ),
                    )["close"]
                else:
                    price = failsafe_request_get(
                        requests_session,
                        # TODO: Fix to use `start` and `end` query date time parameters instead of path parameters
                        # Hope that works like this:
                        "http://r5sru63gzyrnaayaua2ydo32f4hf6vd33bq6qmtktx3wjoib2cwi2gqd.onion/api/history/{}/{}?start={}&end={}".format(
                            currency,
                            exchange,
                            timestamp * 1000,
                            (timestamp + 121) * 1000,
                        ),
                    )["data"][0][7]
            if weight_unit_convertible:
                if specter.weight_unit == "gram":
                    price = price * OZ_TO_G
                    currency_symbol = " g."
                elif specter.weight_unit == "kg":
                    price = price * OZ_TO_G / 1000
                    currency_symbol = " kg"
            return (price, currency_symbol)
        raise Exception("get_price_at called whereas specter.price_check is False")
    except SpecterError as se:
        raise se
    except KeyError as ke:
        raise SpecterError(f"Error as json doesn't look reasonable: {ke}")


def _parse_exchange_currency(exchange_currency):
    # e.g. "spotbit_bitstamp_eur" or "bitstamp_eur"
    arr = exchange_currency.split("_")
    if len(arr) == 2:
        if not arr[1] in currency_mapping.keys():
            raise SpecterError(
                f"{arr[1]} is not a valid currency. Received: {exchange_currency}"
            )
        # coindesk retired its API; saved "coindesk_*" settings now use coinbase
        if arr[0] == "coindesk":
            return "coinbase", arr[1]
        return arr[0], arr[1]
    elif len(arr) == 3:
        return f"{arr[0]}_{arr[1]}", arr[2]
    raise SpecterError(f"Cannot parse exchange_currency: {exchange_currency}")
