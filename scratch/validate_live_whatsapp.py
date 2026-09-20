import sys
import os
sys.path.insert(0, os.path.abspath("."))
import time
import win32gui
import comtypes.client
from services.automation.whatsapp_automation import WhatsAppAutomation, WhatsAppSearchResultExtractor
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    aggregate_search_results_into_identities,
    classify_search_result,
    WhatsAppResultType
)

def run_live_validation():
    print("=== LIVE WHATSAPP VALIDATION START ===")
    automation = WhatsAppAutomation()
    focused, hwnd = automation.focus_whatsapp_window()
    print(f"Focused WhatsApp window: {focused}, HWND={hwnd}")
    if not focused or not hwnd:
        print("WhatsApp window not running or could not be focused!")
        return
    time.sleep(0.5)

    # Test query 'rishi'
    print("\n--- Testing Search: 'rishi' ---")
    automation._activate_and_type_search_live(hwnd, "rishi")
    time.sleep(1.2) # Wait for live search results to stabilize

    uia = automation._get_uia()
    client = automation._uia_client
    raw_results = WhatsAppSearchResultExtractor.extract_from_live(hwnd, uia, client, max_items=80)
    print(f"Extracted {len(raw_results)} raw results from live WhatsApp UI")
    for i, r in enumerate(raw_results):
        print(f"  [{i}] type={r.result_type.value} section='{r.source_section}' primary='{r.primary_text}' sub='{r.secondary_text}' is_person={r.is_person_candidate}")

    # Process and resolve
    person_results = [r for r in raw_results if r.is_person_candidate]
    print(f"\nFiltered person candidates: {len(person_results)}")
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    print(f"Unique person contact identities: {[ident.display_name for ident in identities]}")

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("rishi", identities)
    print(f"Resolution outcome: status={res.status.value}, confidence={res.confidence}, selected={res.selected_contact.display_name if res.selected_contact else None}")

    # Test query 'lingesa'
    print("\n--- Testing Search: 'lingesa' ---")
    automation._activate_and_type_search_live(hwnd, "lingesa")
    time.sleep(1.2)

    raw_results_lingesa = WhatsAppSearchResultExtractor.extract_from_live(hwnd, uia, client, max_items=80)
    print(f"Extracted {len(raw_results_lingesa)} raw results from live WhatsApp UI")
    for i, r in enumerate(raw_results_lingesa):
        print(f"  [{i}] type={r.result_type.value} section='{r.source_section}' primary='{r.primary_text}' sub='{r.secondary_text}' is_person={r.is_person_candidate}")

    identities_lingesa, _ = aggregate_search_results_into_identities(raw_results_lingesa, target_type="CONTACT")
    print(f"Unique person contact identities: {[ident.display_name for ident in identities_lingesa]}")

    res_lingesa = resolver.resolve("lingesa", identities_lingesa)
    print(f"Resolution outcome: status={res_lingesa.status.value}, confidence={res_lingesa.confidence}, selected={res_lingesa.selected_contact.display_name if res_lingesa.selected_contact else None}")

    try:
        import pyautogui
        pyautogui.press('esc')
    except Exception:
        pass
    print("\n=== LIVE WHATSAPP VALIDATION COMPLETE ===")

if __name__ == "__main__":
    run_live_validation()
