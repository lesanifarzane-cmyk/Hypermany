import ast,pathlib,json,collections
root=pathlib.Path('/home/user/work/viva-audit/deep_audit_01/source');files=[root/'main.py',root/'combined_service.py']+list((root/'analysis').rglob('*.py'))+list((root/'data').rglob('*.py'))+list((root/'bot').rglob('*.py'))
defs=[];calls=collections.defaultdict(list)
for f in files:
 try:t=ast.parse(f.read_text(encoding='utf8'))
 except Exception:continue
 rel=str(f.relative_to(root))
 for node in ast.walk(t):
  if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):defs.append({'file':rel,'name':node.name,'line':node.lineno,'end':node.end_lineno,'kind':type(node).__name__})
  if isinstance(node,ast.Call):
   z=node.func
   name=z.id if isinstance(z,ast.Name) else z.attr if isinstance(z,ast.Attribute) else None
   if name:calls[name].append({'file':rel,'line':node.lineno,'expression':ast.unparse(z)})
target=['main.py','combined_service.py','analysis/render_kit.py','analysis/pattern_engine.py','analysis/patterns16.py','analysis/viva_tlbreak.py','analysis/pattern_law.py','analysis/geometry_law.py','analysis/geometry_v2.py','analysis/pattern_naming.py','analysis/setup_engines.py','analysis/setups_v7.py','bot/messages_v7.py','analysis/viva_geometry.py','analysis/spot_engine.py','analysis/engine_spot.py','analysis/indicators.py','analysis/execution_integrity_r29.py']
result=[]
for x in defs:
 if x['file'] in target:x['candidate_calls_same_name']=calls[x['name']];result.append(x)
p=pathlib.Path('/home/user/work/viva-audit/deep_audit_01/static_call_inventory.json');p.write_text(json.dumps({'method':'AST lexical name match only: cross-class ambiguity, dynamic dispatch and aliases not resolved; not runtime proof','files_scanned':len(files),'definitions':result},ensure_ascii=False,indent=2));print('files',len(files),'defs',len(result),'bytes',p.stat().st_size)
