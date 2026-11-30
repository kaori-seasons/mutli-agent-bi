"""DB/Excel -> actual model -> validated candidates -> explicit human handoff. No auto-publish."""
from collections import Counter
import copy
from datetime import datetime, timezone
import json
import os
import re
import time
from uuid import uuid4

from ontology.registry import authorized, fail
from ontology.v2 import canonical, digest, validate, invalid
from ontology.discovery.policy import load_policy
from ontology.discovery.mysql import Collector
from ontology.discovery.workflow import binding_digest
from server.execution import QueryBudget, remaining_seconds
from server.errors import ServiceError
from . import excel, model
from .compiler import validate_claims, compile_candidates, bound_lists


def source_config():
    try:
        allowed=json.loads(os.getenv('ONTOLOGY_SEMANTIC_SOURCES','[]'))
        uploaded=json.loads(os.getenv('ONTOLOGY_SEMANTIC_EXCEL_SOURCES','[]'))
        for values in (allowed,uploaded):
            if not isinstance(values,list) or any(not isinstance(s,str) or not s or s=='*' for s in values) or len(set(values))!=len(values): raise ValueError()
        if not set(uploaded)<=set(allowed):raise ValueError()
        return set(allowed),set(uploaded)
    except (TypeError,ValueError):fail('SEMANTIC_CONFIGURATION','语义推断源配置无效',503)


def authorize(principal,source):
    authorized(principal,[source],admin=True)
    allowed,_=source_config()
    if os.getenv('ONTOLOGY_SEMANTIC_ENABLED','false')!='true' or source not in allowed:
        fail('SEMANTIC_DISABLED','此源未授权向配置模型发送目录和统计',422)


def _row(db,ns,identity,principal):
    authorized(principal,[],admin=True)
    row=db.execute('SELECT * FROM semantic_runs WHERE id=? AND namespace=?',(identity,ns)).fetchone()
    if not row:fail('NOT_FOUND','推断作业不存在或不可访问',404)
    authorized(principal,[row['source_id']],admin=True)
    return row


def _artifact(row):
    if not row['payload']:return None
    artifact=json.loads(row['payload'])
    if digest(artifact)!=row['digest']:fail('SEMANTIC_CORRUPT','推断证据摘要不匹配',503)
    return artifact


def expire(db):
    db.execute("UPDATE semantic_runs SET state='failed',error_code='RUN_INTERRUPTED' WHERE state='running' AND lease_until<?",(time.time(),))


def get_run(registry,ns,identity,principal):
    with registry.connection(write=True) as db:
        expire(db);row=_row(db,ns,identity,principal)
        return dict({k:row[k] for k in ('id','source_id','actor','state','digest','error_code','created','expires')},artifact=_artifact(row))


def list_runs(registry,ns,principal):
    authorized(principal,[],admin=True)
    with registry.connection(write=True) as db:
        expire(db)
        rows=db.execute('SELECT id,source_id,actor,state,error_code,created FROM semantic_runs WHERE namespace=? ORDER BY created DESC LIMIT 100',(ns,)).fetchall()
        return {'runs':[dict(row) for row in rows if row['source_id'] in principal.sources]}


def excel_relation(r,catalog,values):
    tables={t['name']:t for t in catalog['tables']}
    positions={t['name']:{c['name']:i for i,c in enumerate(t['columns'])} for t in catalog['tables']}
    types={t['name']:{c['name']:c['dtype'] for c in t['columns']} for t in catalog['tables']}
    if any(types[r['left_table']][l]!=types[r['right_table']][rr] or types[r['left_table']][l] in ('mixed','unknown') for l,rr in zip(r['left_columns'],r['right_columns'])):
        return {'method':'uploaded_workbook_exact','validation':'type_mismatch'}
    def keys(side):
        table=r[side+'_table'];indexes=[positions[table][k] for k in r[side+'_columns']]
        return [tuple(row[i] for i in indexes) for row in values[table] if all(row[i] is not None for i in indexes)]
    left,right=keys('left'),Counter(keys('right'))
    duplicates=sum(n>1 for n in right.values());orphans=sum(key not in right for key in left)
    return {'method':'uploaded_workbook_exact','validation':'unknown' if not left else 'workbook_pass' if not duplicates and not orphans else 'workbook_fail',
            'nonnull_count':len(left),'duplicate_groups':duplicates,'orphan_count':orphans,'raw_values_sent':False}


def run(registry,ns,principal,infos,source_id,idempotency_key,input_kind,business_context='',workbook_base64=None,header_row=1,tables=None):
    if not isinstance(source_id,str) or not isinstance(idempotency_key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',idempotency_key):raise invalid('源或幂等键无效')
    authorize(principal,source_id)
    if input_kind not in ('mysql','excel') or not isinstance(business_context,str) or len(business_context)>4000:raise invalid('输入类型或业务背景无效')
    _,excel_sources=source_config()
    if input_kind=='mysql':
        if workbook_base64 is not None or header_row!=1 or source_id in excel_sources or source_id not in infos:raise invalid('MySQL 输入需使用已配置源，不接受连接串或工作簿')
        policy=load_policy(source_id,tables);binding=binding_digest(infos[source_id]);file_hash=None;parsed=None
        if infos[source_id]['db'] in ('information_schema','mysql','sys','performance_schema'):raise invalid('禁止系统库')
    else:
        if source_id not in excel_sources or tables is not None:raise invalid('Excel 必须使用单独授权的文件源')
        parsed=excel.read(workbook_base64,header_row);file_hash=parsed[3];policy=None;binding=None
    model_id=model.configuration()
    request_hash=digest({'source_id':source_id,'kind':input_kind,'context':business_context,'file_hash':file_hash,'header_row':header_row,'policy':policy,'binding':binding,'provider':model.provider(),'model_id':model_id,'temperature':model.temperature()})
    with registry.connection(write=True) as db:
        expire(db)
        row=db.execute('SELECT * FROM semantic_runs WHERE namespace=? AND actor=? AND idempotency_key=?',(ns,principal.subject,idempotency_key)).fetchone()
        if row:
            if row['request_digest']!=request_hash:fail('IDEMPOTENCY_CONFLICT','幂等键已绑定其他推断输入')
            identity=row['id']
        else:
            if db.execute("SELECT 1 FROM semantic_runs WHERE state='running'").fetchone():fail('SEMANTIC_BUSY','已有语义推断运行，请稍后重试',429)
            count,size=db.execute('SELECT COUNT(*),COALESCE(SUM(LENGTH(CAST(payload AS BLOB))),0) FROM semantic_runs').fetchone()
            if count>=1000 or size+6*1024*1024>128*1024*1024:fail('SEMANTIC_CAPACITY','候选存储已满，请受控归档',503)
            now=time.time();identity=uuid4().hex
            db.execute('INSERT INTO semantic_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(identity,ns,source_id,principal.subject,idempotency_key,request_hash,'running',None,None,None,now,now+86400,now+90))
    if row:return get_run(registry,ns,identity,principal)
    budget=QueryBudget(max_queries=32);budget.deadline=min(budget.deadline,time.monotonic()+60)
    artifact=None
    try:
        if input_kind=='mysql':
            collector=Collector(infos[source_id],policy,budget)
            catalog=collector.catalog();profiles=[collector.profile(t) for t in catalog['tables']];values=None
        else:
            catalog,profiles,values,_=parsed;catalog['source_id']=source_id
            catalog.pop('fingerprint');catalog['fingerprint']=digest(catalog)
        claims,model_evidence=model.infer(catalog,profiles,business_context)
        # Cut over-produced lists and drop optional candidates that break the contract before anything reads them,
        # so probes and evidence stay aligned with what survives; both are recorded in `overflow`.
        overflow=bound_lists(claims)
        validate_claims(claims,catalog,overflow)
        relation_evidence=[]
        for relation in claims['relations']:
            if input_kind=='mysql':
                r={'left_table':relation['left_table'],'left_keys':relation['left_columns'],'right_table':relation['right_table'],'right_keys':relation['right_columns']}
                try:
                    evidence=collector.relation(r,{t['name']:t for t in catalog['tables']})
                except ServiceError as error:evidence={'validation':'unknown','method':'mysql_relation_probe/v1','error_code':error.code}
            else:evidence=excel_relation(relation,catalog,values)
            relation_evidence.append(evidence)
        if input_kind=='mysql' and collector.catalog()['fingerprint']!=catalog['fingerprint']:fail('STALE_BINDING','模型推断期间目录改变，候选不可移交')
        remaining_seconds()
        provenance={'run_id':identity,'input_kind':input_kind,'observed_at':datetime.now(timezone.utc).isoformat(),'model':model_evidence,'catalog_fingerprint':catalog['fingerprint']}
        document=compile_candidates(catalog,profiles,claims,provenance,ns,principal.subject,relation_evidence,overflow)
        artifact={'input_kind':input_kind,'catalog':catalog,'profiles':profiles,'claims':claims,'relation_evidence':relation_evidence,'document':document,
                  'model':model_evidence,'binding_digest':binding,'policy':policy,'file_sha256':file_hash,'sql_calls':budget.calls,'published':False}
        if len(canonical(artifact).encode())>6*1024*1024:fail('SEMANTIC_OUTPUT_LIMIT','候选产物超出存储预算',422)
        state,code='complete',None
    except Exception as error:
        state,code='failed',error.code if isinstance(error,ServiceError) else 'SEMANTIC_FAILED';artifact=None
    with registry.connection(write=True) as db:
        expire(db)
        current=db.execute('SELECT state FROM semantic_runs WHERE id=?',(identity,)).fetchone()
        if current['state']=='running':
            db.execute('UPDATE semantic_runs SET state=?,payload=?,digest=?,error_code=? WHERE id=?',(state,canonical(artifact) if artifact else None,digest(artifact) if artifact else None,code,identity))
            registry.audit_in(db,ns,principal.subject,'semantic_'+state,identity,{'source_id':source_id,'input_kind':input_kind,'model_id':model_id,'published':False})
    return get_run(registry,ns,identity,principal)


def current(artifact,source,infos):
    allowed,files=source_config()
    if source not in allowed:fail('SEMANTIC_DISABLED','该源的语义推断授权已撤销')
    if artifact['input_kind']=='mysql':
        if source not in infos or binding_digest(infos[source])!=artifact['binding_digest']:fail('STALE_BINDING','采集源绑定已改变')
        policy=load_policy(source,list(artifact['policy']['tables']))
        if digest(policy)!=digest(artifact['policy']):fail('STALE_BINDING','采集授权范围已改变')
        if Collector(infos[source],policy).catalog()['fingerprint']!=artifact['catalog']['fingerprint']:fail('STALE_BINDING','采集目录已改变，请重新推断')
    elif source not in files:fail('STALE_BINDING','Excel 文件源配置已改变')


def attach_review(db,change_id,link,principal):
    row=_row(db,link['namespace'],link['run_id'],principal)
    if row['state']!='complete' or row['digest']!=link['digest'] or row['expires']<=time.time():fail('SEMANTIC_NOT_READY','候选证据未就绪或过期')
    _artifact(row)
    db.execute('INSERT INTO semantic_review_links VALUES(?,?,?)',(change_id,row['id'],row['digest']))


def check_link(db,change_id):
    link=db.execute('SELECT * FROM semantic_review_links WHERE changeset_id=?',(change_id,)).fetchone()
    if not link:return
    row=db.execute('SELECT * FROM semantic_runs WHERE id=?',(link['run_id'],)).fetchone()
    if not row or row['state']!='complete' or row['digest']!=link['digest'] or row['expires']<=time.time():fail('STALE_EVIDENCE','候选推断证据过期或改变')
    _artifact(row)


def check_current_review(registry,change_id,principal,infos):
    with registry.connection() as db:
        link=db.execute('SELECT * FROM semantic_review_links WHERE changeset_id=?',(change_id,)).fetchone()
        if not link:return
        change=registry.change_in(db,change_id,principal)
        if change['status']=='published':return
        check_link(db,change_id);row=_row(db,change['namespace'],link['run_id'],principal);artifact=_artifact(row)
    current(artifact,row['source_id'],infos)


def prepare_review(registry,ns,identity,principal,infos,expected_digest,entity_ids,edits,assignments,expected_active,expected_generation,reason):
    result=get_run(registry,ns,identity,principal)
    if result['state']!='complete' or result['digest']!=expected_digest or result['expires']<=time.time():fail('SEMANTIC_NOT_READY','完整且未过期的候选才可移交')
    if (not isinstance(entity_ids,list) or not entity_ids or any(not isinstance(k,str) for k in entity_ids) or len(set(entity_ids))!=len(entity_ids)
            or not isinstance(edits,dict) or not set(edits)<=set(entity_ids) or not isinstance(assignments,dict)
            or not isinstance(reason,str) or not 1<=len(reason.strip())<=2000):raise invalid('请选择实体、确认域归属并填写人工理由')
    artifact=result['artifact'];current(artifact,result['source_id'],infos)
    entities={e['id']:copy.deepcopy(e) for e in artifact['document']['entities']}
    if not set(entity_ids)<=set(entities):raise invalid('选择了候选之外的实体')
    for key,edit in edits.items():
        e=entities[key]
        if not isinstance(edit,dict) or set(edit)-{'name','description','owner','synonyms','attributes'}:raise invalid('不支持的人工修订字段')
        if 'attributes' in edit:
            a=edit['attributes']
            if e['kind'] not in ('DataDomain','BusinessConcept','Metric','Relation') or not isinstance(a,dict):raise invalid('不能修改机器物理绑定与证据')
            if e['kind']=='DataDomain' and a.get('parent_id')!=e['attributes']['parent_id']:raise invalid('父域调整需重新生成候选；此处可修改名称与业务定义')
            if e['kind']=='Relation' and any(a.get(k)!=e['attributes'][k] for k in ('left_dataset','right_dataset','left_keys','right_keys')):raise invalid('关系端点不能脱离验证证据')
        e.update(copy.deepcopy(edit))
    for membership,domain in assignments.items():
        if membership not in entity_ids or entities[membership]['kind']!='DomainMembership' or not isinstance(domain,str) or domain not in entities or entities[domain]['kind']!='DataDomain':raise invalid('域归属调整无效')
        e=entities[membership];old=e['attributes']['domain_id'];e['attributes']['domain_id']=domain
        e['dependencies']=[domain if k==old else k for k in e['dependencies']]
    closure=set();todo=list(entity_ids)
    while todo:
        k=todo.pop()
        if k in closure:continue
        closure.add(k);e=entities[k];todo.extend(e['dependencies'])
        if e['kind']=='Dataset':todo.extend(e['attributes']['primary_key'])
    for e in entities.values():
        if e['kind']=='Evidence' and set(e['attributes']['target_ids'])<=closure:closure.add(e['id'])
    validate(dict(artifact['document'],entities=list(entities.values())))
    for k in closure:
        e=entities[k];a=e['attributes']
        if e['kind']=='Metric' and not all(a[x] for x in ('expression','grain','unit','time_definition','aggregation')):raise invalid('指标须人工补齐粒度、单位与时间口径')
        if e['kind']=='Relation':
            evidence=[x for x in entities.values() if x['kind']=='Evidence' and k in x['attributes']['target_ids']]
            observation=json.loads(evidence[0]['attributes']['summary']) if evidence else {}
            if observation.get('validation') not in ('sampled_pass','workbook_pass') or a['cardinality']!='many-to-one' or a['join_type'] not in ('inner','left'):raise invalid('关系需通过证据验证，并人工确认多对一及连接方向')
        e['availability']='reference';e['legacy']['human_handoff']={'actor':principal.subject,'reason':reason}
    with registry.connection() as db:
        state=registry.active_in(db,ns)
        if state!={'release_id':expected_active,'generation':expected_generation}:fail('REVISION_CONFLICT','活动版本已改变，请重新审阅')
        base=registry.release_in(db,expected_active,ns,usable=False)[0] if expected_active else dict(schema_version=2,namespace=ns,entities=[],migration={})
    existing={e['id']:e for e in base['entities']};selected={k:entities[k] for k in closure}
    for k in (set(selected)&set(existing))-set(entity_ids):selected[k]=existing[k]
    existing.update(selected)
    handoff={'run_id':identity,'digest':expected_digest,'reason':reason}
    cut=artifact['document']['migration'].get('model_overflow')
    if cut:handoff['model_overflow']=cut  # the independent reviewer sees what the model proposed beyond the limits
    document=dict(base,entities=list(existing.values()),migration=dict(base['migration'],semantic_handoff=handoff))
    return registry.propose(document,principal,expected_active,expected_generation,infos,semantic_link={'run_id':identity,'namespace':ns,'digest':expected_digest})
