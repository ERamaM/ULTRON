import pytest

from ultron.infra.urlpolicy import URLRejected, admit_url, resolve_public_addresses


@pytest.mark.parametrize("address", ["fec0::1", "fed0::1", "feff::1"])
def test_ipv6_site_local_addresses_are_not_public(address):
    with pytest.raises(URLRejected, match="non_public_address"):
        admit_url(f"http://[{address}]/")
    with pytest.raises(URLRejected, match="non_public_address"):
        resolve_public_addresses(address, 80)
    with pytest.raises(URLRejected, match="non_public_address"):
        resolve_public_addresses("example.org", 80, resolver=lambda *_: [address])


def test_global_ipv6_address_is_still_admitted():
    assert resolve_public_addresses("2606:4700::1111", 443) == ("2606:4700::1111",)
