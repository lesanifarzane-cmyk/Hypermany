import pytest
@pytest.fixture(autouse=True)
def no_market_feed(monkeypatch):
    import data.fetcher
    monkeypatch.setattr(data.fetcher, 'get_klines', lambda *a, **k: None)
