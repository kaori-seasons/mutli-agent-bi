"""Validate model claims against collected evidence; compile candidates with provenance."""
import math
from ontology.v2 import entity, validate, invalid, canonical
from ontology.discovery.compiler import identities
from server.errors import ServiceError


def text(value, maximum=2000): return isinstance(value,str) and bool(value.strip()) and len(value)<=maximum


LIMITS={'domains':16,'concepts':64,'relations':4,'metrics':16,'uncertainties':32}


def bound_lists(value):
    """Keep at most LIMITS items of each list, in the model's own order, and return what was cut.
    A model that over-produces candidates must not cost the whole run; the cut is recorded rather than hidden,
    and coverage rules still apply to what remains."""
    overflow={}
    for key,limit in LIMITS.items():
        if len(value[key])>limit:
            overflow[key]=value[key][limit:]
            del value[key][limit:]
    return overflow


def describe_overflow(overflow):
    """Short descriptions of the cut items for the reviewer; cut items are never validated, so never trusted."""
    describe=lambda key,item: ('%s.%s -> %s.%s'%(item['left_table'],','.join(map(str,item['left_columns'])),item['right_table'],','.join(map(str,item['right_columns'])))
                               if key=='relations' else str(item.get('name',item.get('key','item'))))
    described={}
    for key,items in overflow.items():
        described[key]=[]
        for item in items:
            try: described[key].append(describe(key,item)[:200] if isinstance(item,dict) else str(item)[:200])
            except (KeyError,TypeError,ValueError): described[key].append('unparsed')
    return described


def validate_claims(value, catalog, notes=None):
    """Check a whole answer against the catalog. Without `notes`, any fault rejects the answer.
    With `notes`, a relation or metric that breaks the contract is dropped and described there instead: they are
    optional candidates, and one bad one must not cost the domains and concepts that cover every table."""
    if not isinstance(value,dict) or set(value)!= {'domains','concepts','relations','metrics','uncertainties'}: raise invalid('模型结果顶层结构无效')
    if any(not isinstance(value[k],list) for k in LIMITS): raise invalid('模型候选数量超限')
    bound_lists(value)
    if not value['domains'] or not value['concepts'] or any(not text(s) for s in value['uncertainties']): raise invalid('缺少业务域或概念，或不确定项无效')
    tables={t['name']:{c['name'] for c in t['columns']} for t in catalog['tables']}
    # A column may also be cited by its exact display label. Only a label that names one column and is not itself
    # a column name is an alias; every other reference stays unresolved and is rejected.
    cited={}
    for t in catalog['tables']:
        for c in t['columns']:
            label=c.get('label')
            if isinstance(label,str) and label and label not in tables[t['name']]: cited.setdefault((t['name'],label),set()).add(c['name'])
    aliases={key:next(iter(names)) for key,names in cited.items() if len(names)==1}
    def resolve(table,column): return aliases.get((table,column),column) if isinstance(table,str) else column
    def claim(c, fields):
        if not isinstance(c,dict) or set(c)!=set(fields)|{'rationale','confidence'}: raise invalid('模型候选字段不符合契约')
        if not text(c['rationale'],1000) or type(c['confidence']) not in (int,float) or not math.isfinite(c['confidence']) or not 0<=c['confidence']<=1: raise invalid('候选依据或置信度无效')
    def columns(table, cols, allow_empty=False):
        if not isinstance(table,str) or table not in tables or not isinstance(cols,list) or (not cols and not allow_empty) or any(not isinstance(c,str) for c in cols): raise invalid('模型引用未采集的表列或不完整键')
        resolved=[resolve(table,c) for c in cols]
        if len(resolved)!=len(set(resolved)) or not set(resolved)<=tables[table]: raise invalid('模型引用未采集的表列或不完整键')
        cols[:]=resolved  # Rewrite the claim so the compiler binds exactly what was validated.
    domains={};assignment={}
    for d in value['domains']:
        claim(d,['key','name','definition','parent_key','tables'])
        if not all(text(d[k],256 if k in ('key','name') else 2000) for k in ('key','name','definition')) or d['key'] in domains: raise invalid('业务域定义重复或无效')
        if not isinstance(d['tables'],list): raise invalid('业务域归属无效')
        for table in d['tables']:
            if not isinstance(table,str) or table not in tables or table in assignment: raise invalid('每张表必须有且只有一个主域')
            assignment[table]=d['key']
        domains[d['key']]=d
    if set(assignment)!=set(tables): raise invalid('模型遗漏了表的主域划分')
    for d in domains.values():
        current=d;seen=set()
        while current['parent_key'] is not None:
            key=current['parent_key']
            if not isinstance(key,str) or key not in domains or key in seen: raise invalid('父域缺失或域层级成环')
            seen.add(key);current=domains[key]
    concepts=set();covered=set()
    for c in value['concepts']:
        claim(c,['key','name','definition','domain_key','table','columns'])
        columns(c['table'],c['columns'])
        if not all(text(c[k],256 if k in ('key','name') else 2000) for k in ('key','name','definition')) or c['key'] in concepts or c['domain_key']!=assignment[c['table']]: raise invalid('概念定义或域归属无效')
        concepts.add(c['key']);covered.add(c['table'])
    if covered!=set(tables): raise invalid('每张表至少需要一个有依据的概念候选')
    def keep(kind, check, item):
        try: check(item)
        except ServiceError as error:
            if notes is None: raise
            named=('unparsed' if not isinstance(item,dict) else item.get('name') if kind=='metric'
                   else '%s.%s -> %s.%s'%(item.get('left_table'),item.get('left_columns'),item.get('right_table'),item.get('right_columns')))
            notes.setdefault('invalid',[]).append('%s %s: %s'%(kind,named,error.message))
            return False
        return True
    def relation(r):
        claim(r,['left_table','left_columns','right_table','right_columns','description'])
        columns(r['left_table'],r['left_columns']);columns(r['right_table'],r['right_columns'])
        if len(r['left_columns'])!=len(r['right_columns']) or len(r['left_columns'])>8 or not text(r['description']): raise invalid('关系键组或定义无效')
    def metric(m):
        claim(m,['name','table','column','aggregation','unit','time_definition','description'])
        if m['column'] is not None:
            if not isinstance(m['column'],str): raise invalid('模型引用未采集的表列或不完整键')
            m['column']=resolve(m['table'],m['column'])
        columns(m['table'],[] if m['column'] is None else [m['column']],True)
        if m['aggregation'] not in ('count','sum','avg','min','max','count_distinct') or (m['column'] is None and m['aggregation']!='count') or not all(text(m[k]) for k in ('name','unit','time_definition','description')): raise invalid('指标候选口径无效')
    value['relations'][:]=[r for r in value['relations'] if keep('relation',relation,r)]
    value['metrics'][:]=[m for m in value['metrics'] if keep('metric',metric,m)]
    return value


def compile_candidates(catalog, profiles, claims, provenance, namespace, owner, relation_evidence, overflow=None):
    # Bound before validating so the record also covers anything cut here; the caller passes in its own earlier cut.
    overflow=dict(bound_lists(claims),**(overflow or {}))
    validate_claims(claims,catalog)
    source=catalog['source_id'];ids=identities(namespace,source,catalog['database']);entities=[]
    def add(kind,key,name,attrs,deps=(),claim=None):
        if any(e['id']==key for e in entities):
            # The same identity proposed twice carries nothing new; keep the first and say so.
            overflow.setdefault('duplicates',[]).append(kind);return key
        legacy=dict(provenance)
        if claim:legacy['model_claim']={'rationale':claim['rationale'],'confidence':claim['confidence'],'confidence_type':'model_self_assessment'}
        e=entity(kind,key,name,owner,[source],attrs,dependencies=list(dict.fromkeys(deps)),legacy=legacy)
        entities.append(e);return key
    sid=add('DataSource',ids('source'),source,{'engine':provenance['input_kind'],'database':catalog['database'],'credential_ref':'source:'+source})
    for table in catalog['tables']:
        name=table['name'];tid=ids('dataset',name);pk=[ids('field',name,k) for k in table['primary_key']]
        add('Dataset',tid,table.get('label',name),{'physical_name':name,'primary_key':pk},[sid])
        for c in table['columns']:
            add('Field',ids('field',name,c['name']),c.get('label',c['name']),{'dataset_id':tid,'physical_name':c['name'],'dtype':c['dtype'],'primary_key':c['name'] in table['primary_key']},[tid])
    for d in claims['domains']:
        parent=ids('domain',d['parent_key']) if d['parent_key'] else None
        did=add('DataDomain',ids('domain',d['key']),d['name'],{'definition':d['definition'],'parent_id':parent},[sid]+([parent] if parent else []),d)
        for table in d['tables']:
            tid=ids('dataset',table)
            add('DomainMembership',ids('membership',table),d['name']+' · '+table,{'domain_id':did,'target_ids':[tid]},[did,tid],d)
    for c in claims['concepts']:
        tid=ids('dataset',c['table']);cid=add('BusinessConcept',ids('semantic-concept',c['key']),c['name'],{'definition':c['definition']},[tid],c)
        fields=[ids('field',c['table'],k) for k in c['columns']]
        add('Mapping',ids('semantic-mapping',c['key']),c['name']+' 映射',{'concept_id':cid,'target_ids':fields,'expression':''},[cid,*fields],c)
    for index,r in enumerate(claims['relations']):
        lt,rt=ids('dataset',r['left_table']),ids('dataset',r['right_table'])
        lk=[ids('field',r['left_table'],k) for k in r['left_columns']];rk=[ids('field',r['right_table'],k) for k in r['right_columns']]
        rid=ids('semantic-relation',canonical([r['left_table'],r['left_columns'],r['right_table'],r['right_columns']]))
        repeated=any(e['id']==rid for e in entities)
        add('Relation',rid,r['description'],dict(left_dataset=lt,right_dataset=rt,left_keys=lk,right_keys=rk,join_type='unknown',cardinality='unknown'),[lt,rt,*lk,*rk],r)
        evidence=relation_evidence[index]
        if not repeated:  # one copy of the relation means one copy of its evidence
            add('Evidence',ids('relation-evidence',rid),'关系复核证据',{'target_ids':[rid],'method':evidence['method'],'observed_at':provenance['observed_at'],'summary':canonical(evidence)},[rid])
    for index,m in enumerate(claims['metrics']):
        table=next(t for t in catalog['tables'] if t['name']==m['table']);fields=[ids('field',m['table'],m['column'])] if m['column'] else []
        pk=[ids('field',m['table'],k) for k in table['primary_key']]
        # Even these expressions are reference proposals, never executable contracts.
        expression=('COUNT(DISTINCT '+m['column']+')') if m['aggregation']=='count_distinct' else m['aggregation'].upper()+'('+ (m['column'] or '*') +')'
        # Aggregation and column are part of a metric's identity: a sum and an average may share a display name.
        add('Metric',ids('semantic-metric',m['table'],m['name'],m['aggregation'],m['column'] or ''),m['name'],{'expression':expression,'field_ids':fields,'grain':pk,'aggregation':m['aggregation'],'unit':m['unit'],'time_definition':m['time_definition'],'filters':[]},[ids('dataset',m['table']),*fields,*pk],m)
    for profile in profiles:
        tid=ids('dataset',profile['table'])
        add('Evidence',ids('semantic-profile',profile['table']),'受限统计',{'target_ids':[tid],'method':profile.get('method','mysql_aggregate_prefix'),'observed_at':provenance['observed_at'],'summary':canonical(profile)},[tid])
    migration={'adapter':'semantic-discovery/1','automatic':True,'uncertainties':claims['uncertainties']}
    if overflow:migration['model_overflow']=describe_overflow(overflow)
    result=dict(schema_version=2,namespace=namespace,entities=entities,migration=migration)
    assert all(e['availability']=='candidate' for e in entities)
    return validate(result)
