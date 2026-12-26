"""Private in-process diagnostic primitives; no public activation or storage.

Records are deliberately limited to fields with bounded values. A caller must
explicitly bind a collector in the current context. No request handler binds
one until an isolated-session authorization and persistence design is added.
"""
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading

COLLECTOR = ContextVar('private_diagnostic_collector', default=None)
TOOLS = frozenset({'search_restaurants','get_menu','view_cart','add_to_cart',
                   'preview_order','place_order','track_order','cancel_order'})
STATUSES = frozenset({'OK','REJECTED','NOT_FOUND','CLARIFY','NOT_IMPLEMENTED','UNKNOWN'})
NUMERIC = frozenset({'quantity','expected_cart_version','budget_paise','per_item_budget_paise',
                     'max_eta_minutes','max_price_paise','min_spice_level','max_spice_level'})
OPERATIONS = frozenset({'add','set','remove','replace','constraints','restrict','clear_spice','fence'})
MEAL_OPERATIONS = frozenset({'add_slot','remove_slot','set_quantity','select','lock','unlock','set_requirements'})
MEAL_TOOLS = frozenset({'review_meal_batch','review_meal_change','review_meal_basket'})

def synthetic_text(value):
    """Only retain a tiny vocabulary; never retain arbitrary provider text."""
    if not isinstance(value,str): return None
    words={'which','what','how','many','meal','meals','slot','slots','portion','portions','budget','total','order','diet','allergy','allergen','vegetarian','jain','egg','eggetarian','please','clarify','need','confirm','first','second','third','is','are','the','a','for','and','or','to','of','you','your','i','can','do','would','one','two','three','?','.',','}
    tokens=re.findall(r'[A-Za-z]+|[?.,]',value[:1000])[:80]
    return ' '.join(t.lower() if t.lower() in words else '[omitted]' for t in tokens)[:400]

def meal_arguments(raw):
    """Extract only bounded, enumerated synthetic meal facts, never identifiers."""
    try: value=json.loads(raw)
    except (ValueError,TypeError): return {'parse':'invalid'}
    if not isinstance(value,dict): return {'parse':'invalid'}
    def operation(op):
        if not isinstance(op,dict): return {'invalid':True}
        result={}
        if isinstance(op.get('operation'),str) and op['operation'] in MEAL_OPERATIONS: result['operation']=op['operation']
        if type(op.get('quantity')) is int and 0<=op['quantity']<=20: result['quantity']=op['quantity']
        req=op.get('requirements')
        if isinstance(req,dict):
            result['requirements']={k:req[k] for k,allowed in [('diet',{'veg','jain','eggetarian'}),('required_kind',{'veg','egg','meat'})] if isinstance(req.get(k),str) and req[k] in allowed}
            for k in ('budget_paise','min_spice_level','max_spice_level'):
                if type(req.get(k)) is int and 0<=req[k]<=1_000_000_000: result['requirements'][k]=req[k]
            if isinstance(req.get('allergens'),list): result['requirements']['allergens']=[x if x in ('peanut','milk','egg') else 'other' for x in req['allergens'][:20] if isinstance(x,str)]
        return result
    out={'parse':'object'}
    if isinstance(value.get('operations'),list): out['operations']=[operation(x) for x in value['operations'][:12]]
    if isinstance(value.get('operation'),str) and value['operation'] in MEAL_OPERATIONS: out['edit']=operation(value)
    if type(value.get('budget_paise')) is int and 0<=value['budget_paise']<=1_000_000_000: out['budget_paise']=value['budget_paise']
    if isinstance(value.get('request_allergens'),list): out['request_allergens']=[x if x in ('peanut','milk','egg') else 'other' for x in value['request_allergens'][:20] if isinstance(x,str)]
    if value.get('action') in ('allocation','repair','reconciliation'): out['action']=value['action']
    return out


class PrivateJournal:
    """Create a private append-only journal outside this project, once."""
    def __init__(self, path):
        path = Path(path)
        if not path.is_absolute() or path.parent != path.parent.resolve():
            raise ValueError('Journal path must use a real absolute directory')
        project = Path(__file__).resolve().parents[1]
        if path.resolve().is_relative_to(project):
            raise ValueError('Journal must be outside the project')
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            metadata = os.fstat(directory)
            if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) & 0o077:
                raise ValueError('Journal directory must be owned and private')
            self.fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND | os.O_NOFOLLOW,
                              0o600, dir_fd=directory)
        finally:
            os.close(directory)
        self.lock = threading.Lock()

    def append(self, record):
        line = (json.dumps(record, ensure_ascii=True, separators=(',', ':'))+'\n').encode()
        if len(line) > 16384: raise ValueError('Diagnostic record too large')
        with self.lock:
            count = os.write(self.fd, line)
            if count != len(line): raise OSError('Incomplete diagnostic write')
            os.fsync(self.fd)

    def close(self):
        with self.lock:
            os.close(self.fd)


def model_id(value):
    # Model identifiers are configuration metadata, not arbitrary text.
    if not isinstance(value,str) or value.casefold().startswith(('gsk_', 'sk-', 'bearer')):
        return None
    return value if re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._/-]{0,79}',value) else None


def arguments(raw):
    try: data = json.loads(raw)
    except (ValueError,TypeError): return {'parse':'invalid'}
    if not isinstance(data,dict): return {'parse':'invalid'}
    values = {k:v for k,v in data.items() if k in NUMERIC and type(v) is int and 0 <= v <= 1_000_000_000}
    operation = data.get('operation')
    if isinstance(operation,str) and operation in OPERATIONS: values['operation'] = operation
    # Search text and entity identifiers can contain credentials or personal data.
    for k in ('query','food_query','restaurant_query','cuisine','dish_id','replace_dish_id','restaurant_id'):
        if isinstance(data.get(k),str):
            values[k+'_sha256'] = hashlib.sha256(data[k].encode()).hexdigest()
    return {'parse':'object','fields':values}


def emit(record):
    collector = COLLECTOR.get()
    if collector is None: return
    try: collector.append(record)
    except Exception: pass  # Diagnostics must never alter a commerce action.
