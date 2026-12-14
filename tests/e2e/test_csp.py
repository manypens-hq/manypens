"""The content security policy blocks an injected inline script.

The response for the sign-in page is intercepted in the browser and extended by an inline script; the headers stay
those of the application. The script must not run, and the browser reports the violation. That the core flows run
without a violation is checked by the fixture no_csp_violations in every browser test (tests/conftest.py).
"""

import pytest
from editor_helpers import eventually
from playwright.sync_api import Browser, Route

pytestmark = pytest.mark.e2e


@pytest.mark.csp_violation_expected
def test_injected_inline_script_is_blocked(browser: Browser, fresh_instance):
    from conftest import csp_violations

    page = browser.new_context().new_page()

    def inject(route: Route):
        response = route.fetch()
        body = response.text().replace(
            "<head>", "<head><script>window.__injected = 1;</script><style>body{background:red}</style>", 1
        )
        route.fulfill(response=response, body=body)

    page.route(f"{fresh_instance.url}/login", inject)
    page.goto(f"{fresh_instance.url}/login")
    page.locator("#root h1").first.wait_for()  # the interface runs (fresh instance: setup)
    assert page.evaluate("window.__injected") is None
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") != "rgb(255, 0, 0)"
    # The browser reports the violation on the console, which reaches the test a moment later
    eventually(lambda: csp_violations, lambda found: any("script" in v.lower() for v in found), page=page)
    page.context.close()
