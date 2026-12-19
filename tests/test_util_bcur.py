from binascii import a2b_base64

import pytest

from cryptoadvance.specter.util.bcur import (
    bcur_decode,
    bcur_encode,
    cbor_decode,
    cbor_encode,
)


@pytest.mark.parametrize(
    "length, header",
    [
        (23, b"\x57"),
        (24, b"\x58\x18"),
        (255, b"\x58\xff"),
        (256, b"\x59\x01\x00"),
        (65535, b"\x59\xff\xff"),
        (65536, b"\x5a\x00\x01\x00\x00"),
    ],
)
def test_cbor_byte_string_boundaries(length, header):
    payload = b"z" * length
    encoded = cbor_encode(payload)
    assert encoded.startswith(header)
    assert cbor_decode(encoded) == payload


def test_legacy_large_payload_can_still_be_decoded():
    payload = b"z" * 65536
    assert cbor_decode(b"\x60\x00\x01\x00\x00" + payload) == payload


@pytest.mark.parametrize(
    "encoded",
    [
        b"\x41",  # inline length, no payload
        b"\x58\x18" + b"z" * 23,
        b"\x59\x01\x00" + b"z" * 255,
        b"\x5a\x00\x01\x00\x00" + b"z" * 65535,
        b"\x60\x00\x01\x00\x00" + b"z" * 65535,
    ],
)
def test_truncated_cbor_byte_string_is_rejected(encoded):
    with pytest.raises(ValueError, match="Truncated CBOR byte string"):
        cbor_decode(encoded)


@pytest.mark.parametrize(
    "encoded",
    [b"\x59", b"\x59\x01", b"\x5a\x00", b"\x5a\x00\x01\x00", b"\x60\x00"],
)
def test_truncated_multibyte_cbor_length_is_rejected(encoded):
    with pytest.raises(ValueError, match="Truncated CBOR byte string"):
        cbor_decode(encoded)


@pytest.mark.parametrize("encoded", [b"", b"\x58"])
def test_missing_single_byte_cbor_length_retains_index_error(encoded):
    with pytest.raises(IndexError):
        cbor_decode(encoded)


def test_unsupported_cbor_header_returns_none():
    assert cbor_decode(b"\x61") is None


def test_large_bcur_roundtrip():
    payload = b"z" * 65536
    encoded, checksum = bcur_encode(payload)
    assert bcur_decode(encoded, checksum) == payload


def test_known_bcur_vector():
    b64 = "cHNidP8BAHEBAAAAAfPQ5Rpeu5nH0TImK4Sbu9lxIOGEynRadywPxaPyhnTwAAAAAAD/////AkoRAAAAAAAAFgAUFCYoQzGSRmYVAuZNuXF0OrPg9jWIEwAAAAAAABYAFOZMlwM1sZGLivwOcOh77amAlvD5AAAAAAABAR+tKAAAAAAAABYAFM4u9V5WG+Fe9l3MefmYEX4ULWAWIgYDA+jO+oOuN37ABK67BA/+SuuR/57c7OkyfyR7hR34FDsYccBxUlQAAIAAAACAAAAAgAAAAAAFAAAAACICApJMZBvzWiavLN7nievKQoylwPoffLkXZUIgGHF4HgwaGHHAcVJUAACAAAAAgAAAAIABAAAACwAAAAAA"
    raw = a2b_base64(b64)
    encoded, checksum = bcur_encode(raw)
    expected_chunks = [
        "tyq3wurnvf607qgqwyqsqqqqq8eapeg6t6aen373xgnzhpymh0vhzg8psn98gknh9s8utgljse60qqqqqqqqpllllllsyjs3qqqqqqqqqqtqq9q5yc5yxvvjgenp2qhxfkuhzap6k0s0vdvgzvqqqqqqqqqpvqq5uexfwqe4kxgchzhupecws7ld4xqfdu8eqqqqqqqq",
        "qyq3ltfgqqqqqqqqqqtqq9xw9m64u4smu900vhwv08uesyt7zskkq93zqcps86xwl2p6udm7cqz2awcyplly46u3l70dem8fxfljg7u9rhupgwccw8q8z5j5qqqgqqqqqzqqqqqqsqqqqqqqq5qqqqqqygpq9yjvvsdlxk3x4ukdaeufa09y9r99crap7l9ezaj5ygqc",
        "w9upurq6rpcuqu2j2sqqpqqqqqqgqqqqqzqqzqqqqq9sqqqqqqqqmkdau4",
    ]
    expected_hash = "hlwjxjx550k4nnfdl5py2tn3vnh6g60slnw5dmld6ktrkkz200as49spg5"
    assert encoded == "".join(expected_chunks)
    assert checksum == expected_hash
    assert bcur_decode(encoded, checksum) == raw
