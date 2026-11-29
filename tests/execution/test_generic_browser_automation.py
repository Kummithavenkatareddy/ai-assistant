"""
Focused Test Suite for Generic DOM-Driven Browser Automation.

Tests:
1. DOM -> Semantic DOM conversion
2. Accessible-role element identification
3. Label-based identification
4. Placeholder-based identification
5. Semantic fallback ordering
6. Stale element recovery
7. Generic click
8. Generic type
9. Generic select
10. Generic navigation
11. Generic extraction (tables and repeated cards)
12. DOM state verification
13. Invalid browser action rejection
14. Bounded action loop
15. Browser cancellation
16. Browser resource locking
17. Cross-task browser state isolation
18. Sensitive DOM redaction
19. Structured extraction
20. TaskResult propagation

Mocked Scenarios:
A. Generic form (From / To / Date / Search) with ZERO bus-specific code
B. Generic search results page (repeated cards) with ZERO bus-specific extractor
C. Weather-like page with visible stats with ZERO weather-specific code
D. DOM mutation stale-reference recovery
E. Compound TaskGraph execution with TaskScheduler
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from contracts.browser import (
    BrowserActionType,
    SemanticElement,
    SemanticDOM,
    BrowserAction,
    BrowserActionResult,
    BrowserTaskState,
    BrowserTaskResult,
)
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, get_dom_analyzer
from capabilities.browser.generic_engine import (
    GenericBrowserEngine,
    BrowserActionPlanner,
    get_generic_browser_engine,
)
from contracts.task_graph import (
    TaskNode,
    TaskGraphContract,
    TaskDependency,
    TaskStatus,
    WorkflowType,
)
from orchestration.orchestrator import get_orchestrator, reset_orchestrator


@pytest.fixture(autouse=True)
def clean_environment():
    """Ensures clean singletons and preloaded tool registry between test cases."""
    from execution.tools.registry import get_tool_registry
    get_tool_registry()  # Preload registry before threads run to prevent import lock contention
    reset_orchestrator()
    from interaction.pending.pending_interaction import get_pending_interaction_manager
    get_pending_interaction_manager().clear()
    with patch("core.task_context_index.get_task_context_index") as mock_tci:
        mock_idx = MagicMock()
        mock_idx.index_task.return_value = None
        mock_idx.query_similar.return_value = []
        mock_tci.return_value = mock_idx
        yield
    reset_orchestrator()
    get_pending_interaction_manager().clear()


@pytest.fixture
def analyzer():
    return DOMAnalyzer()


@pytest.fixture
def engine():
    eng = GenericBrowserEngine()
    eng.clear_mock_page()
    yield eng
    eng.clear_mock_page()


# ==============================================================================
# 1. DOM -> Semantic DOM conversion
# ==============================================================================
def test_1_dom_to_semantic_dom_conversion(analyzer):
    html = """
    <html>
      <head><title>Test Page</title></head>
      <body>
        <main>
          <h1>Welcome</h1>
          <button id="btn1">Submit</button>
          <a href="/help">Help</a>
        </main>
      </body>
    </html>
    """
    dom = analyzer.analyze(html, url="https://example.com/test", title="Test Page")
    assert dom.title == "Test Page"
    assert dom.url == "https://example.com/test"
    assert len(dom.elements) == 2
    assert dom.elements[0].role == "button"
    assert dom.elements[0].text == "Submit"
    assert dom.elements[1].role == "link"
    assert dom.elements[1].href == "/help"


# ==============================================================================
# 2. Accessible-role element identification
# ==============================================================================
def test_2_accessible_role_identification(analyzer):
    html = """
    <div>
      <div role="button" aria-label="Confirm Purchase">Buy Now</div>
      <div role="searchbox" aria-label="Site Search"></div>
    </div>
    """
    dom = analyzer.analyze(html)
    el = dom.find_element("Confirm Purchase", role="button")
    assert el is not None
    assert el.role == "button"
    assert el.name == "Confirm Purchase"


# ==============================================================================
# 3. Label-based identification
# ==============================================================================
def test_3_label_based_identification(analyzer):
    html = """
    <form>
      <label for="departure_city">Departure City</label>
      <input id="departure_city" type="text" />
      <label>
        Destination
        <input type="text" name="dest" />
      </label>
    </form>
    """
    dom = analyzer.analyze(html)
    from_el = dom.find_element("Departure City")
    assert from_el is not None
    assert from_el.label == "Departure City"

    to_el = dom.find_element("Destination")
    assert to_el is not None
    assert to_el.label == "Destination"


# ==============================================================================
# 4. Placeholder-based identification
# ==============================================================================
def test_4_placeholder_based_identification(analyzer):
    html = """
    <input type="text" placeholder="Enter travel date (e.g. 29 Sep)" id="date_input" />
    """
    dom = analyzer.analyze(html)
    el = dom.find_element("Enter travel date")
    assert el is not None
    assert el.placeholder == "Enter travel date (e.g. 29 Sep)"


# ==============================================================================
# 5. Semantic fallback ordering
# ==============================================================================
def test_5_semantic_fallback_ordering(analyzer):
    html = """
    <!-- Element where accessible name matches first -->
    <button aria-label="Primary Action">Secondary Text</button>
    <!-- Element where text matches when label is absent -->
    <a href="/next">Continue to Checkout</a>
    <!-- Element matching stable attribute id -->
    <input id="unique_search_field" />
    """
    dom = analyzer.analyze(html)
    # Accessible name takes precedence
    el1 = dom.find_element("Primary Action")
    assert el1 is not None
    assert el1.name == "Primary Action"

    # Visible text fallback
    el2 = dom.find_element("Continue to Checkout")
    assert el2 is not None
    assert el2.role == "link"

    # Attribute fallback
    el3 = dom.find_element("unique_search_field")
    assert el3 is not None
    assert el3.attributes.get("id") == "unique_search_field"


# ==============================================================================
# 6. Stale element recovery
# ==============================================================================
def test_6_stale_element_recovery(engine):
    # Initial page with e1
    html_v1 = '<input id="city" value="Bangalore" />'
    engine.set_mock_page(html_v1)
    dom1 = engine.get_semantic_dom()
    assert len(dom1.elements) == 1
    assert dom1.elements[0].element_id == "e1"

    # Mutate DOM to v2 (different structure/ID)
    html_v2 = '<input id="new_city_input" placeholder="city" value="" />'
    engine.set_mock_page(html_v2)

    # Calling type with target query recovers and re-identifies against current DOM
    res = engine.type("city", "Nellore")
    assert res.success is True
    assert "Nellore" in res.message


# ==============================================================================
# 7. Generic click
# ==============================================================================
def test_7_generic_click(engine):
    engine.set_mock_page('<button id="search_btn">Search</button>')
    res = engine.click("Search")
    assert res.success is True
    assert res.verified is True
    assert "Clicked" in res.message


# ==============================================================================
# 8. Generic type
# ==============================================================================
def test_8_generic_type(engine):
    engine.set_mock_page('<input id="search_query" placeholder="Type here" />')
    res = engine.type("search_query", "Bangalore to Nellore")
    assert res.success is True
    assert res.verified is True
    assert "Bangalore to Nellore" in res.message


# ==============================================================================
# 9. Generic select
# ==============================================================================
def test_9_generic_select(engine):
    html = """
    <select id="travel_class">
      <option value="sleeper">Sleeper</option>
      <option value="ac">AC</option>
    </select>
    """
    engine.set_mock_page(html)
    res = engine.select("travel_class", "ac")
    assert res.success is True
    assert res.verified is True


# ==============================================================================
# 10. Generic navigation
# ==============================================================================
def test_10_generic_navigation(engine):
    engine.set_mock_page("<html><body><h1>Welcome</h1></body></html>")
    res = engine.navigate("https://example.com/home")
    assert res.success is True
    assert res.verified is True
    assert "https://example.com/home" in res.message


# ==============================================================================
# 11. Generic extraction (tables and repeated cards)
# ==============================================================================
def test_11_generic_extraction(engine):
    html = """
    <html>
      <body>
        <table>
          <tr><th>Service</th><th>Departure</th><th>Arrival</th><th>Fare</th></tr>
          <tr><td>Express 1</td><td>06:00</td><td>12:00</td><td>₹450</td></tr>
          <tr><td>Superfast 2</td><td>14:00</td><td>20:00</td><td>₹550</td></tr>
        </table>
        <div class="cards-list">
          <div class="card">
            <h3>Operator Alpha</h3>
            <p>Departure: 21:00 Price: ₹700</p>
          </div>
          <div class="card">
            <h3>Operator Beta</h3>
            <p>Departure: 22:30 Price: ₹850</p>
          </div>
        </div>
      </body>
    </html>
    """
    engine.set_mock_page(html)
    data = engine.extract_structured()
    assert len(data["tables"]) == 1
    table_rows = data["tables"][0]
    assert len(table_rows) == 2
    assert table_rows[0]["Service"] == "Express 1"
    assert table_rows[0]["Fare"] == "₹450"

    assert len(data["records"]) >= 2
    assert data["records"][0]["title"] == "Operator Alpha"
    assert "₹700" in data["records"][0]["price"]


# ==============================================================================
# 12. DOM state verification
# ==============================================================================
def test_12_dom_state_verification(engine):
    engine.set_mock_page('<input id="q" value="" />')
    res = engine.type("q", "Verification Test")
    assert res.verified is True
    assert res.dom_changed is True


# ==============================================================================
# 13. Invalid browser action rejection
# ==============================================================================
def test_13_invalid_action_rejection():
    with pytest.raises(ValueError) as exc:
        BrowserAction.from_dict({"action": "execute_arbitrary_shell_command"})
    assert "Unknown browser action type" in str(exc.value)


# ==============================================================================
# 14. Bounded action loop
# ==============================================================================
def test_14_bounded_action_loop(engine):
    # Page with no interactive elements where planner halts
    engine.set_mock_page("<html><body>Static Content</body></html>")
    res = engine.run_web_task(goal="Find something impossible", max_steps=4)
    assert res.steps_executed <= 4


# ==============================================================================
# 15. Browser cancellation
# ==============================================================================
def test_15_browser_cancellation(engine):
    engine.set_mock_page('<input id="txt" />')
    token = MagicMock()
    token.is_cancelled = True
    token.cancellation_reason = "User requested stop"

    res = engine.run_web_task(goal="Find info", cancellation_token=token)
    assert res.verified is False
    assert "cancelled" in res.summary.lower()


# ==============================================================================
# 16. Browser resource locking
# ==============================================================================
def test_16_browser_resource_locking():
    from execution.resources.resource_manager import ResourceManager, ResourceTimeoutError
    import pytest

    ResourceManager.reset()
    rm = ResourceManager.get_instance()
    grant1 = rm.acquire(task_id="task_test_1", resource_ids="BROWSER", owner_id="task_test_1")
    assert grant1.is_active is True
    with pytest.raises(ResourceTimeoutError):
        rm.acquire(task_id="task_test_2", resource_ids="BROWSER", owner_id="task_test_2", timeout=0.05)
    rm.release(grant1)
    grant2 = rm.acquire(task_id="task_test_2", resource_ids="BROWSER", owner_id="task_test_2")
    assert grant2.is_active is True
    rm.release(grant2)


# ==============================================================================
# 17. Cross-task browser state isolation
# ==============================================================================
def test_17_cross_task_state_isolation():
    s1 = BrowserTaskState(task_id="task_1", browser_session_id="s1", goal="Goal 1")
    s2 = BrowserTaskState(task_id="task_2", browser_session_id="s2", goal="Goal 2")
    s1.step_count = 5
    s1.extracted_results.append({"data": 123})

    assert s2.step_count == 0
    assert len(s2.extracted_results) == 0


# ==============================================================================
# 18. Sensitive DOM redaction
# ==============================================================================
def test_18_sensitive_dom_redaction(analyzer):
    html = """
    <form>
      <input type="password" id="user_password" value="SuperSecret123" />
      <input type="text" name="card_num" value="4111222233334444" />
      <input type="text" id="cvv" value="999" />
    </form>
    """
    dom = analyzer.analyze(html)
    for el in dom.elements:
        assert el.is_sensitive is True
        assert el.value == "[REDACTED]"
        d = el.to_dict()
        assert d["value"] == "[REDACTED]"


# ==============================================================================
# 19. Structured extraction
# ==============================================================================
def test_19_structured_extraction(analyzer):
    html = """
    <dl>
      <dt>Status</dt><dd>Confirmed</dd>
      <dt>Gate</dt><dd>B12</dd>
    </dl>
    """
    data = analyzer.extract_structured_data(html)
    assert data["key_values"]["Status"] == "Confirmed"
    assert data["key_values"]["Gate"] == "B12"


# ==============================================================================
# 20. TaskResult propagation
# ==============================================================================
def test_20_task_result_propagation(engine):
    html = """
    <div class="result-card">
      <h2>Item 1</h2>
      <p>Price: $19.99</p>
    </div>
    """
    engine.set_mock_page(html)
    res = engine.run_web_task("Find Item 1", max_steps=2)
    assert res.verified is True
    assert len(res.data.get("records", [])) >= 1
    assert res.data["records"][0]["title"] == "Item 1"


# ==============================================================================
# Scenario A: Generic Form (From / To / Date / Search)
# ==============================================================================
def test_scenario_a_generic_form(engine):
    """
    Verifies that the generic engine can discover and interact with all elements
    in a route booking form without any bus-specific code.
    """
    html_form = """
    <html>
      <head><title>Route Search</title></head>
      <body>
        <form>
          <label for="from_city">From</label>
          <input id="from_city" type="text" placeholder="Enter departure city" />
          <label for="to_city">To</label>
          <input id="to_city" type="text" placeholder="Enter destination" />
          <label for="travel_date">Travel Date</label>
          <input id="travel_date" type="text" placeholder="Select date" />
          <button id="search_btn" type="submit">Search</button>
        </form>
      </body>
    </html>
    """
    engine.set_mock_page(html_form, url="https://travel-booking.example.com", title="Route Search")
    goal = "Find buses from Bangalore to Nellore on September 29"
    task_res = engine.run_web_task(goal=goal, max_steps=6)

    # Verify generic planner filled all 3 fields and submitted
    dom = engine.get_semantic_dom()
    from_el = dom.find_element("From")
    to_el = dom.find_element("To")
    date_el = dom.find_element("Travel Date")

    assert from_el.value == "Bangalore"
    assert to_el.value == "Nellore"
    assert "September" in date_el.value or "29" in date_el.value


# ==============================================================================
# Scenario B: Generic Search Results Page
# ==============================================================================
def test_scenario_b_generic_search_results(engine):
    """
    Verifies repeated result cards can be extracted into structured records
    without a domain-specific extractor.
    """
    results_html = """
    <html>
      <head><title>Search Results</title></head>
      <body>
        <div id="results">
          <div class="card">
            <h3>Garuda Plus</h3>
            <p>Departure: 21:30 Arrival: 04:30 Price: ₹750</p>
          </div>
          <div class="card">
            <h3>Airavat Diamond</h3>
            <p>Departure: 22:00 Arrival: 05:00 Price: ₹820</p>
          </div>
          <div class="card">
            <h3>Smart Coach</h3>
            <p>Departure: 23:15 Arrival: 06:00 Price: ₹800</p>
          </div>
        </div>
      </body>
    </html>
    """
    engine.set_mock_page(results_html, url="https://results.example.com", title="Search Results")
    data = engine.extract_structured()
    records = data.get("records", [])
    assert len(records) >= 3
    assert records[0]["title"] == "Garuda Plus"
    assert "₹750" in records[0]["price"]
    assert records[1]["title"] == "Airavat Diamond"
    assert "₹820" in records[1]["price"]


# ==============================================================================
# Scenario C: Weather-like Page
# ==============================================================================
def test_scenario_c_weather_like_page(engine):
    """
    Verifies the generic engine can identify relevant visible information and return
    structured data without a weather-specific capability.
    """
    weather_html = """
    <html>
      <head><title>Current Weather - Bangalore</title></head>
      <body>
        <div class="weather-widget">
          <h1>Bangalore Weather</h1>
          <dl>
            <dt>Temperature</dt><dd>24°C</dd>
            <dt>Condition</dt><dd>Partly Cloudy</dd>
            <dt>Humidity</dt><dd>65%</dd>
            <dt>Wind</dt><dd>12 km/h</dd>
          </dl>
        </div>
      </body>
    </html>
    """
    engine.set_mock_page(weather_html, url="https://weather.example.com/bangalore", title="Current Weather - Bangalore")
    task_res = engine.run_web_task("Find the current weather in Bangalore", max_steps=2)

    assert task_res.verified is True
    kv = task_res.data.get("key_values", {})
    assert kv.get("Temperature") == "24°C"
    assert kv.get("Condition") == "Partly Cloudy"
    assert kv.get("Humidity") == "65%"


# ==============================================================================
# Scenario D: DOM Mutation
# ==============================================================================
def test_scenario_d_dom_mutation_stale_recovery(engine):
    """
    Changes the DOM after an element is discovered and verifies stale-reference recovery.
    """
    html_initial = """
    <div>
      <input id="origin" placeholder="Origin city" value="" />
    </div>
    """
    engine.set_mock_page(html_initial)
    dom1 = engine.get_semantic_dom()
    assert len(dom1.elements) == 1
    stale_id = dom1.elements[0].element_id

    # Mutate DOM completely
    html_mutated = """
    <div>
      <input id="city_source" placeholder="Origin city" value="" />
    </div>
    """
    engine.set_mock_page(html_mutated)

    # Action targeting the placeholder "Origin city" transparently refreshes and succeeds
    res = engine.type("Origin city", "Bangalore")
    assert res.success is True
    assert res.verified is True


# ==============================================================================
# Scenario E: Compound TaskGraph with Browser and Non-Browser Tasks
# ==============================================================================
def test_scenario_e_compound_taskgraph():
    """
    Uses browser task A -> browser task B and independent task C.
    Verifies TaskGraph dependencies and Scheduler rules remain authoritative.
    """
    reset_orchestrator()
    orch = get_orchestrator()

    t_browser_a = TaskNode(
        task_id="task_browser_001",
        goal_id="goal_compound",
        workflow_type=WorkflowType.BROWSER,
        operation="perform_web_task",
        description="Search route options",
        inputs={"goal": "Find buses from Bangalore to Nellore on September 29"},
        dependencies=[],
        required_resources=["BROWSER"],
    )

    t_browser_b = TaskNode(
        task_id="task_browser_002",
        goal_id="goal_compound",
        workflow_type=WorkflowType.BROWSER,
        operation="perform_web_task",
        description="Extract details",
        inputs={"goal": "Extract timings"},
        dependencies=[TaskDependency(task_id="task_browser_001")],
        required_resources=["BROWSER"],
    )

    t_weather_c = TaskNode(
        task_id="task_weather_003",
        goal_id="goal_compound",
        workflow_type=WorkflowType.WEATHER,
        operation="weather_query",
        description="Check Bangalore weather",
        inputs={"location": "Bangalore"},
        dependencies=[],
        required_resources=["NETWORK"],
    )

    graph = TaskGraphContract(
        graph_id="graph_compound_test",
        goal_id="goal_compound",
        summary="Compound web and weather execution",
        tasks=[t_browser_a, t_browser_b, t_weather_c],
    )

    # Pre-set mock page with URL so generic engine operates fast without external Chrome timeout
    from capabilities.browser.generic_engine import get_generic_browser_engine
    b_engine = get_generic_browser_engine()
    b_engine.set_mock_page(
        "<html><body><h1>Results Page</h1><div class='card'><h3>Bus 1</h3><p>Price: ₹500</p></div></body></html>",
        url="https://travel-booking.example.com/results",
        title="Bus Results"
    )

    try:
        res = orch.execute_task_graph(graph, timeout=15.0)
        assert res["status"] == "COMPLETED"
        assert len(res["tasks_completed"]) == 3
    finally:
        b_engine.clear_mock_page()
