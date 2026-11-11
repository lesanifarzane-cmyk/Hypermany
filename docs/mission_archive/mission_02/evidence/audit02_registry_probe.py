"""In-process setup registry experiment; no DB, side effects or signal generation."""
import offline_guard,json,itertools,types,datetime
import analysis.setups_v7 as v
import analysis.setups_experimental as e
original=v.SETTINGS; names=['experimental_p1234_enabled','experimental_tlbreak_enabled','pinwall_quality_enabled','pinv_enabled','technoclassic_enabled','albrox_enabled'];rows=[]
try:
 for bits in itertools.product([False,True],repeat=len(names)):
  settings={k:x for k,x in zip(names,bits)};settings.update(core_v7_setups_enabled=False,viva_tlbreak_enabled=False)
  v.SETTINGS=types.SimpleNamespace(**settings);det=v._active_detectors();rows.append({'flags':settings,'registered':[x.__name__ for x in det]})
finally:v.SETTINGS=original
print(json.dumps({'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'cases':rows,'registry_lengths':{k:len(getattr(e,k)) for k in ['EXPERIMENTAL_DETECTORS','TLBREAK_DETECTORS','PINVAL_DETECTORS','PINWALL_QUALITY_DETECTORS','TECHCLASSIC_DETECTORS','ALBROX_DETECTORS']},'scope':'registry selection only; no runtime market candidates'},indent=2))
