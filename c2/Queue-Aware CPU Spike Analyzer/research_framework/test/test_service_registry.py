

import sys, os, json, asyncio
import urllib.request
import urllib.error

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from realtime_experiment import (
    load_services, save_services, add_service, update_service, delete_service,
    validate_service_url, get_enabled_services, app
)

def run_tests():
    print("=================================================================")
    print("  TESTING DYNAMIC MICROSERVICE REGISTRY & URL VALIDATION")
    print("=================================================================")

    # 1. URL Validation Test
    print("\n[Test 1] URL Validation Rules:")
    valid_urls = [
        "https://microservice-04.onrender.com",
        "http://140.245.2.114:8081",
        "https://service-node.azurecontainerapps.io"
    ]
    invalid_urls = [
        "not-a-url",
        "microservice-04.onrender.com",
        "javascript:alert(1)",
        "",
        "ftp://invalid-scheme.com"
    ]

    for url in valid_urls:
        ok, msg = validate_service_url(url)
        assert ok, f"Valid URL rejected: {url} -> {msg}"
        print(f"  [OK] Accepted valid URL: {url}")

    for url in invalid_urls:
        ok, msg = validate_service_url(url)
        assert not ok, f"Invalid URL accepted: {url}"
        print(f"  [OK] Rejected invalid URL: '{url}' -> {msg}")

    # 2. Persistence Abstraction Test
    print("\n[Test 2] CRUD Operations on Registry:")
    test_svc = {
        "id": "payment-service-test",
        "name": "payment-service-test",
        "base_url": "https://payment-service-test.onrender.com",
        "platform": "render",
        "enabled": True
    }

    # Clean previous if exists
    delete_service(test_svc["id"])

    # ADD
    ok, msg, created = add_service(test_svc)
    assert ok, f"Failed to add service: {msg}"
    print(f"  [OK] ADD Service: {created['id']} ({created['base_url']})")

    # Duplicate ADD (Should fail)
    ok_dup, msg_dup, _ = add_service(test_svc)
    assert not ok_dup, "Duplicate service registration was not prevented!"
    print(f"  [OK] Prevented duplicate service ID/Name: {msg_dup}")

    # UPDATE / PUT
    ok_upd, msg_upd, updated = update_service(test_svc["id"], {"enabled": False, "platform": "azure"})
    assert ok_upd, f"Failed to update service: {msg_upd}"
    assert updated["enabled"] == False and updated["platform"] == "azure", "Service properties not updated correctly"
    print(f"  [OK] UPDATE Service: {updated['id']} -> enabled={updated['enabled']}, platform={updated['platform']}")

    # Enabled Services List (Should exclude disabled service)
    enabled = get_enabled_services()
    assert test_svc["name"] not in enabled, "Disabled service was not excluded from get_enabled_services()!"
    print(f"  [OK] Dynamic telemetry collector correctly excludes disabled service")

    # DELETE
    ok_del, msg_del = delete_service(test_svc["id"])
    assert ok_del, f"Failed to delete service: {msg_del}"
    print(f"  [OK] DELETE Service: {test_svc['id']}")

    print("\n=================================================================")
    print("  ALL API REGISTRY PERSISTENCE TESTS PASSED SUCCESSFULLY!  ")
    print("=================================================================")

if __name__ == "__main__":
    run_tests()
