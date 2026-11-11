import pytest
@pytest.fixture(autouse=True)
def no_external_market_endpoints(monkeypatch):
    import data.ourbit, data.fetcher
    monkeypatch.setattr(data.ourbit, '_get', lambda *a, **k: None)
    monkeypatch.setattr(data.fetcher, '_request', lambda *a, **k: None)
