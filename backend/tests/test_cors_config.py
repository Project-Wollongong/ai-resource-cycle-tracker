from app import config


def test_cors_origins_are_split_and_trimmed(monkeypatch):
    monkeypatch.setattr(config.settings, "cors_origins", " https://a.example.com/ , http://localhost:5173 ,,")
    assert config.cors_origin_list() == ["https://a.example.com", "http://localhost:5173"]


def test_wildcard_origin_is_refused(monkeypatch):
    monkeypatch.setattr(config.settings, "cors_origins", "*,https://a.example.com")
    assert config.cors_origin_list() == ["https://a.example.com"]


def test_default_keeps_local_dev_origins():
    assert "http://localhost:5173" in config.cors_origin_list()
