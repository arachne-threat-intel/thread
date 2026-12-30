import re
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from ipaddress import ip_address as parse_ip_address

from threadcomponents.helpers.indicators import DEFANGED


def check_if_public_ip(ip_address, clean=False):
    """Function to check if an IP address is public. Returns (True/False/None (invalid), IP address)."""
    if not ip_address:
        return None, None

    address_obj = None
    cleaned_ip = ip_address

    # Special case for 'localhost', make the string compatible with the IPv4Address class
    if clean and ip_address == "localhost":
        cleaned_ip = "127.0.0.1"
    to_check = [(".", IPv4Address, IPv4Interface), (None, IPv6Address, IPv6Interface)]

    # Further tidying up if this is an IP address
    for replace_delimiter, address_class, interface_class in to_check:
        if clean and replace_delimiter:
            slash_pos = cleaned_ip.rfind("/")
            prefix = cleaned_ip[:slash_pos] if slash_pos > 0 else cleaned_ip
            suffix = cleaned_ip[slash_pos:] if slash_pos > 0 else ""

            # Replace any non-word character with the delimiter; then remove any trailing/leading delimiters
            cleaned_prefix = re.sub("\\W+", replace_delimiter, prefix)
            cleaned_prefix = re.sub(re.escape(replace_delimiter) + "+$", "", cleaned_prefix)
            cleaned_prefix = re.sub("^" + re.escape(replace_delimiter) + "+", "", cleaned_prefix)
            cleaned_ip = cleaned_prefix + suffix

        # Attempt Address class before Interface class
        for obj_class in [address_class, interface_class]:
            try:
                address_obj = obj_class(cleaned_ip)
                break
            except Exception:  # noqa: S112
                # We're expecting exceptions to be raised until we find the right obj_class
                # or deal with address_obj remaining None
                continue
        if address_obj:
            break

    if not address_obj:
        # Don't return cleaned-changes as it is not applicable
        return None, ip_address
    return (not (address_obj.is_link_local or address_obj.is_multicast or address_obj.is_private)), cleaned_ip


def has_non_public_host(text):
    """
    Function to check if the text is a web address, file share or `ip:port` (defanged or not) on a host which cannot be
    flagged: a non-public IP address, by the same rule as an IP address on its own, or `localhost`.
    """
    address = text
    for regex, real in DEFANGED:
        address = regex.sub(real, address)
    # An IP address on its own is checked as it is written, by check_if_public_ip()
    try:
        parse_ip_address(address)
        return False
    except ValueError:
        pass
    if address.lower() == "localhost":
        return False

    # Skip what isn't part of the address: punctuation, and names joined to a scheme or an IPv4 address (as in
    # `url=http://`)
    address = re.sub(r"^[^\w\[/\\]+", "", address)
    address = re.sub(
        r"^(?:\w[\w.-]*[\"'\u2019\u201d]?[:=]\W*)+(?=[a-z][a-z\d+.-]*://|(?:\d{1,3}\.){3}\d)",
        "",
        address,
        flags=re.IGNORECASE,
    )
    # The host comes after any scheme and username, and before any port, path, network size or query
    start = re.match(r"(?:[a-z][a-z\d+.-]*:(?=[/\\]{2}))?(?:[/\\]{2})?", address, re.IGNORECASE).end()
    host = re.split(r"[/\\?#]", address[start:], maxsplit=1)[0].rsplit("@", 1)[-1]
    bracketed = re.fullmatch(r"\[([^\]]*)\](?::\d*)?", host)
    # Without brackets, the end of an IPv6 address can't be told apart from a port, so check it both ways
    hosts = [bracketed[1]] if bracketed else [host, re.sub(r":\d*$", "", host)]
    hosts = [host.rstrip(".") for host in hosts]
    return any(host.lower() == "localhost" or check_if_public_ip(host)[0] is False for host in hosts)
