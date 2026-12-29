"""Proof that an organization owns an email domain: a DNS TXT record with the token of the EmailDomain (kiconiaworks/kippo#138)."""

import logging

import dns.exception
import dns.resolver

logger = logging.getLogger(__name__)

RECORD_PREFIX = "_kippo-verification"
LOOKUP_TIMEOUT_SECONDS = 5


def get_record_name(domain: str) -> str:
    return f"{RECORD_PREFIX}.{domain}"


def has_verification_record(domain: str, token: str) -> bool:
    """True when the TXT record of `domain` holds `token`. A failed lookup counts as no record."""
    if not token:
        return False
    try:
        answers = dns.resolver.resolve(get_record_name(domain), "TXT", lifetime=LOOKUP_TIMEOUT_SECONDS)
    except dns.exception.DNSException as e:
        logger.info(f"no verification record for {domain}: {e.__class__.__name__}")
        return False
    return any(b"".join(answer.strings).decode(errors="replace").strip() == token for answer in answers)
