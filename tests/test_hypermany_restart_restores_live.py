import inspect

from smart_money import runtime


def test_restart_restores_live_set_before_baselining():
    src = inspect.getsource(runtime.SmartMoneyRuntime)
    first = src.index("restored_live = self._select_live_wallets()")
    loop = src.index('self.status.phase = "BASELINING_REGISTRY"')
    assert first < loop
    assert "if wallet in baselined:" in src
