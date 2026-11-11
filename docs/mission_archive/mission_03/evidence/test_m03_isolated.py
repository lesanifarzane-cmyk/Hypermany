"""MISSION 03 isolated evidence. Synthetic inputs are unit fixtures, never market signals."""
import math
from unittest.mock import patch
import pandas as pd
from analysis import prebreak_lane as p, pinval, setups_experimental as exp
from analysis.geometry_law import count_touches
from analysis.pattern_law import pair_metrics, classify_pair


def test_pinwallq_prebreak_provider_is_registered_and_resolves():
    assert p.PROVIDERS['PINWALLQ'] == ('analysis.pinval','pinwall_prebreak')
    assert p.provide('PINWALLQ') is pinval.pinwall_prebreak

def test_pinwallq_break_registry_empty():
    assert exp.PINWALL_QUALITY_DETECTORS == []

def test_pinwallq_wrapper_relabels_controlled_pinval_watch():
    fixture=[{'setup':'PINVAL','setup_name':'PINVAL','edge':10.0}]
    with patch.object(pinval,'pinval_prebreak',return_value=fixture):
        event=pinval.pinwall_prebreak(None,'4h')
    assert event[0]['setup']=='PINWALLQ' and event[0]['setup_name']=='PINWALL QUALITY'

def test_count_touches_consecutive_runs():
    assert count_touches([1,2,10],dedup_bars=3)==2

def test_classifier_falling_wedge_vs_channel_fixture():
    wedge=pair_metrics({'slope':-.3,'intercept':160.,'x0':0,'x1':99},{'slope':-.1,'intercept':100.,'x0':0,'x1':99},99)
    channel=pair_metrics({'slope':-.1,'intercept':100.,'x0':0,'x1':99},{'slope':-.1,'intercept':90.,'x0':0,'x1':99},99)
    assert classify_pair(wedge,{})=='WEDGE_FALLING'
    assert classify_pair(channel,{})!='WEDGE_FALLING'

def test_new_render_count_spec_examples_only_not_product():
    spec=lambda x:max(50,x+20)
    assert spec(40)==60 and spec(300)==320 and spec(20)==50

def test_log_conversion_consistency_example():
    price=73.0
    assert math.isclose(math.exp(math.log(price)),10**math.log10(price),rel_tol=1e-12)
