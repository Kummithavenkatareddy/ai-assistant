import pytest
from brain.rule_engine import RuleEngine
from memory.memory_manager import get_memory

@pytest.fixture
def engine():
    return RuleEngine()

def test_is_url(engine):
    assert engine._is_url("youtube") is True
    assert engine._is_url("github") is True
    assert engine._is_url("google.com") is True
    assert engine._is_url("http://example.com/page") is True
    assert engine._is_url("www.wikipedia.org") is True
    assert engine._is_url("chrome") is False
    assert engine._is_url("notepad") is False

def test_get_app_key(engine):
    assert engine._get_app_key("chrome") == "chrome"
    assert engine._get_app_key("Google Chrome") == "chrome"
    assert engine._get_app_key("VS Code") == "vscode"
    assert engine._get_app_key("nonexistent_app") is None

def test_infer_category(engine):
    assert engine._infer_category("my folder", "C:\\Notes") == "shortcut"
    assert engine._infer_category("project path", "/usr/bin") == "shortcut"
    assert engine._infer_category("Rahul", "friend") == "contact"
    assert engine._infer_category("Mom", "mother") == "contact"
    assert engine._infer_category("theme", "dark") == "preference"

def test_open_close_app(engine):
    # RuleEngine specific apps mapping
    res = engine.match("open chrome")
    assert res is not None
    assert res.action == "open_chrome"
    assert res.target == "chrome"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "chrome"}

    res = engine.match("open vscode")
    assert res is not None
    assert res.action == "open_vscode"
    assert res.target == "vscode"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "vscode"}

    res = engine.match("open calculator")
    assert res is not None
    assert res.action == "open_calculator"
    assert res.target == "calculator"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "calculator"}

    res = engine.match("open notepad")
    assert res is not None
    assert res.action == "open_notepad"
    assert res.target == "notepad"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "notepad"}

    res = engine.match("open spotify")
    assert res is not None
    assert res.action == "open_spotify"
    assert res.target == "spotify"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "spotify"}

    res = engine.match("open file explorer")
    assert res is not None
    assert res.action == "open_file_explorer"
    assert res.target == "file_explorer"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "file_explorer"}

    res = engine.match("open paint")
    assert res is not None
    assert res.action == "open_paint"
    assert res.target == "paint"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "paint"}

    res = engine.match("open whatsapp")
    assert res is not None
    assert res.action == "open_whatsapp"
    assert res.target == "whatsapp"
    assert res.source == "rule_engine"
    assert res.confidence == 1.0
    assert res.parameters == {"target": "whatsapp"}

    # General app close / fallbacks
    res = engine.match("close notepad")
    assert res is not None
    assert res.action == "close_app"
    assert res.parameters == {"target": "notepad"}

    # Unregistered app (should return None and fallback to Gemini)
    assert engine.match("open invalidapp") is None

def test_browser_open(engine):
    res = engine.match("open youtube")
    assert res is not None
    assert res.action == "browser_open"
    assert res.parameters == {"url": "youtube"}

    res = engine.match("go to github.com")
    assert res is not None
    assert res.action == "browser_open"
    assert res.parameters == {"url": "github.com"}

def test_browser_search(engine):
    res = engine.match("search youtube for cat videos")
    assert res is not None
    assert res.action == "browser_search"
    assert res.parameters == {"engine": "youtube", "query": "cat videos"}

    res = engine.match("search for python tutorials on github")
    assert res is not None
    assert res.action == "browser_search"
    assert res.parameters == {"engine": "github", "query": "python tutorials"}

    res = engine.match("search weather today")
    assert res is not None
    assert res.action == "browser_search"
    assert res.parameters == {"engine": "google", "query": "weather today"}

def test_whatsapp_send(engine):
    res = engine.match("send message to Rahul: I'll be late")
    assert res is not None
    assert res.action == "whatsapp_send"
    assert res.parameters == {"contact": "Rahul", "message": "I'll be late"}

    res = engine.match("send a message to Mom saying call me back")
    assert res is not None
    assert res.action == "whatsapp_send"
    assert res.parameters == {"contact": "Mom", "message": "call me back"}

    res = engine.match("tell Alice see you soon")
    assert res is not None
    assert res.action == "whatsapp_send"
    assert res.parameters == {"contact": "Alice", "message": "see you soon"}

    res = engine.match("tell John Doe that I am on my way")
    assert res is not None
    assert res.action == "whatsapp_send"
    assert res.parameters == {"contact": "John Doe", "message": "I am on my way"}

def test_memory_store(engine):
    res = engine.match("remember that Rahul is my friend")
    assert res is not None
    assert res.action == "memory_store"
    assert res.parameters == {"category": "contact", "key": "Rahul", "value": "my friend"}

    res = engine.match("remember theme is dark")
    assert res is not None
    assert res.action == "memory_store"
    assert res.parameters == {"category": "preference", "key": "theme", "value": "dark"}

    res = engine.match("store my project folder as C:\\Workspace in shortcut")
    assert res is not None
    assert res.action == "memory_store"
    assert res.parameters == {"category": "shortcut", "key": "my project folder", "value": "C:\\Workspace"}

def test_memory_recall_and_forget(engine):
    res = engine.match("recall Rahul")
    assert res is not None
    assert res.action == "memory_recall"
    assert res.parameters == {"query": "Rahul"}

    res = engine.match("look up DBMS notes")
    assert res is not None
    assert res.action == "memory_recall"
    assert res.parameters == {"query": "DBMS notes"}

    res = engine.match("forget contact Rahul")
    assert res is not None
    assert res.action == "memory_forget"
    assert res.parameters == {"category": "contact", "key": "Rahul"}

    res = engine.match("delete memory of theme")
    assert res is not None
    assert res.action == "memory_forget"
    assert res.parameters == {"category": "", "key": "theme"}

def test_memory_recall_db_aware(engine, tmp_path):
    # Setup a temp DB to test database-aware recall
    db_file = str(tmp_path / "test_memory.db")
    
    import memory.memory_manager
    original_manager = memory.memory_manager._manager
    
    try:
        from memory.memory_manager import MemoryManager
        temp_mem = MemoryManager(db_path=db_file)
        memory.memory_manager._manager = temp_mem
        
        assert engine.match("what is Rahul?") is None
        temp_mem.contacts.add("Rahul", relation="friend")
        
        res = engine.match("what is Rahul?")
        assert res is not None
        assert res.action == "memory_recall"
        assert res.parameters == {"query": "Rahul"}
        
    finally:
        memory.memory_manager._manager = original_manager

def test_terminal_run(engine):
    res = engine.match("run git status")
    assert res is not None
    assert res.action == "terminal_run"
    assert res.parameters == {"command": "git status"}

    res = engine.match("execute dir")
    assert res is not None
    assert res.action == "terminal_run"
    assert res.parameters == {"command": "dir"}

def test_screen_analyze(engine):
    res = engine.match("analyze screen")
    assert res is not None
    assert res.action == "screen_analyze"
    assert res.parameters == {"question": "What is on my screen?"}

    res = engine.match("analyze screen to find the error")
    assert res is not None
    assert res.action == "screen_analyze"
    assert res.parameters == {"question": "find the error"}

def test_fallbacks(engine):
    assert engine.match("what is 2 + 2?") is None
    assert engine.match("who is the president of the United States?") is None
    assert engine.match("why is the sky blue?") is None
    assert engine.match("tell me a joke") is None

def test_click_and_input_rules(engine):
    res = engine.match("click save button")
    assert res is not None
    assert res.action == "click_element"
    assert res.parameters == {"target": "save button"}

    res = engine.match("click on the first video")
    assert res is not None
    assert res.action == "click_element"
    assert res.parameters == {"target": "first video"}

    res = engine.match("tap first video thumbnail")
    assert res is not None
    assert res.action == "click_element"
    assert res.parameters == {"target": "first video thumbnail"}

    res = engine.match("type hello in search bar")
    assert res is not None
    assert res.action == "input_text"
    assert res.parameters == {"text": "hello", "target": "search bar"}

    res = engine.match("enter code in terminal")
    assert res is not None
    assert res.action == "input_text"
    assert res.parameters == {"text": "code", "target": "terminal"}
