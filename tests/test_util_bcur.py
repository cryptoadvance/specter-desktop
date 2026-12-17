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


def test_large_bcur_roundtrip():
    payload = b"z" * 65536
    encoded, checksum = bcur_encode(payload)
    assert bcur_decode(encoded, checksum) == payload
