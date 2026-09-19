import re

test_phrases = [
    "Send Rahul a WhatsApp message saying I'll be home in 10 minutes.",
    "Message Mom saying I'm on my way.",
    "Message Mom that I'll call her later.",
    "Tell Rahul okay.",
    "Reply to Rahul saying sure.",
    "Send this message to John.",
    "Send this message to all my contacts.",
    "Message Rahul saying I'm coming.",
    "Send message to harshith that this is sample message"
]

patterns = [
    r"^send (?P<contact>.+?)\s+(?:a\s+)?(?:whatsapp\s+)?message\s+(?:that|saying|with|:)\s+(?P<msg>.+)$",
    r"^send (?:a\s+)?(?:whatsapp\s+)?message to (?P<contact>.+?)\s+(?:that|saying|with|:)\s+(?P<msg>.+)$",
    r"^whatsapp\s+(?:message\s+)?to\s+(?P<contact>.+?)\s+(?:that|saying|with|:)\s+(?P<msg>.+)$",
    r"^send whatsapp to (?P<contact>.+?)\s+(?:that|saying|with|:)\s+(?P<msg>.+)$",
    r"^message (?P<contact>.+?)\s+(?:that|saying|with|:)\s+(?P<msg>.+)$",
    r"^tell (?P<contact>.+?)\s+(?:that|saying|with|to say)?\s*(?P<msg>.+)$",
    r"^reply to (?P<contact>.+?)\s+(?:that|saying|with|:)?\s*(?P<msg>.+)$",
    r"^send (?:this\s+)?(?:whatsapp\s+)?message to (?P<contact>.+?)(?:\s+(?:that|saying|with|:)\s+(?P<msg>.+)|$)",
]

for text in test_phrases:
    clean = text.rstrip(".")
    matched = False
    for pat in patterns:
        m = re.match(pat, clean, re.IGNORECASE)
        if m:
            contact = m.group("contact").strip()
            msg = (m.group("msg") or "this message").strip() if "msg" in m.groupdict() and m.group("msg") else "this message"
            is_bulk = contact.lower() in ("all", "all contacts", "all my contacts", "everyone", "broadcast")
            print(f"MATCH: {text!r} => contact={contact!r}, msg={msg!r}, is_bulk={is_bulk}")
            matched = True
            break
    if not matched:
        print(f"NO MATCH: {text!r}")
