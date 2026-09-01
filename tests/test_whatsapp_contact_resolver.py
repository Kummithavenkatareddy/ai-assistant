import pytest
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    ContactResolutionResult,
    normalize_name,
    normalize_phone
)


def test_normalization_name():
    assert normalize_name("Rahul ❤️") == "rahul"
    assert normalize_name("RAHUL") == "rahul"
    assert normalize_name("rahul") == "rahul"
    assert normalize_name("Rahul 🫶") == "rahul"
    assert normalize_name("Rahul!!!") == "rahul"
    assert normalize_name("Suhas PG 🔥") == "suhas pg"


def test_normalization_phone():
    assert normalize_phone("+91 98765 43210") == "919876543210"
    assert normalize_phone("+919876543210") == "919876543210"
    assert normalize_phone("09876543210") == "919876543210"
    assert normalize_phone("9876543210") == "919876543210"


def test_exact_match():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul"),
        ContactIdentity(display_name="Suhas"),
        ContactIdentity(display_name="Priya")
    ]
    res = resolver.resolve("Rahul", candidates)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Rahul"


def test_case_and_emoji_insensitive_match():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul ❤️"),
        ContactIdentity(display_name="Suhas PG 🔥")
    ]
    res1 = resolver.resolve("rahul", candidates)
    assert res1.status == ResolutionStatus.RESOLVED
    assert res1.selected_contact.display_name == "Rahul ❤️"

    res2 = resolver.resolve("SUHAS PG", candidates)
    assert res2.status == ResolutionStatus.RESOLVED
    assert res2.selected_contact.display_name == "Suhas PG 🔥"


def test_typo_tolerance_single_dominant_candidate():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul"),
        ContactIdentity(display_name="Venkatesh"),
        ContactIdentity(display_name="Srinivas")
    ]
    res = resolver.resolve("Rhaul", candidates)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Rahul"


def test_ambiguous_typo_multiple_close_candidates():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul"),
        ContactIdentity(display_name="Rohul"),
        ContactIdentity(display_name="Rahil")
    ]
    res = resolver.resolve("Rhaul", candidates)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert res.clarification_question is not None


def test_duplicate_names_ambiguity():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul", phone_number="919876543210"),
        ContactIdentity(display_name="Rahul", phone_number="919876543211")
    ]
    res = resolver.resolve("Rahul", candidates)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert "multiple" in res.clarification_question.lower() or "close" in res.clarification_question.lower()


def test_full_name_preference():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul"),
        ContactIdentity(display_name="Rahul Kumar"),
        ContactIdentity(display_name="Rahul K")
    ]
    res = resolver.resolve("Rahul Kumar", candidates)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Rahul Kumar"


def test_phone_identity_priority():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Office", phone_number="919876543210"),
        ContactIdentity(display_name="Rahul Personal", phone_number="919876543299")
    ]
    # Requesting "Rahul" with explicit phone number for Rahul Personal
    res = resolver.resolve("Rahul", candidates, requested_phone="+91 98765 43299")
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Rahul Personal"


def test_explicit_user_alias_match():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Kumar", phone_number="919876543210"),
        ContactIdentity(display_name="Venkatesh", phone_number="919876543211")
    ]
    known_aliases = {"Boss": "919876543210"}
    res = resolver.resolve("Boss", candidates, known_aliases=known_aliases)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Rahul Kumar"


def test_alias_poisoning_protection():
    """Fuzzy/typo matching must NOT modify known_aliases dictionary or persist aliases."""
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul", phone_number="919876543210")
    ]
    known_aliases = {}
    res = resolver.resolve("Rhaul", candidates, known_aliases=known_aliases)
    assert res.status == ResolutionStatus.RESOLVED
    # Verify known_aliases dictionary remains empty
    assert len(known_aliases) == 0
    assert "Rhaul" not in known_aliases


def test_not_found():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul"),
        ContactIdentity(display_name="Suhas")
    ]
    res = resolver.resolve("Alexander", candidates)
    assert res.status == ResolutionStatus.NOT_FOUND
    assert res.selected_contact is None
