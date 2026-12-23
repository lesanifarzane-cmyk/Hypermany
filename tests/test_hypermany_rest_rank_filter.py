from smart_money import runtime


def test_rest_recovery_polls_only_ranked_wallets():
    import inspect
    src = inspect.getsource(runtime.SmartMoneyRuntime._rest_registry_worker)
    assert "_ranked_registry_wallets()" in src
    assert "self._registry_wallets()" not in src
