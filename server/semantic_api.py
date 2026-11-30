"""Admin-only semantic discovery. Input may contain XLSX bytes, never caller credentials or SQL."""
import os
from flask import Blueprint, g, request
from ontology.registry import Registry
from ontology.runtime import namespace
from ontology.semantic import workflow, model
from .ontology_api import admin, body, sources
from .planner_api import budget, reset_budget

blueprint=Blueprint('semantic',__name__)
blueprint.before_request(budget)
blueprint.teardown_request(reset_budget)


@blueprint.get('/v1/ontology/semantic/config')
def config():
    admin()
    allowed,files=workflow.source_config()
    enabled=os.getenv('ONTOLOGY_SEMANTIC_ENABLED','false')=='true'
    options=[]
    if enabled:
        from ontology.discovery.policy import load_policy
        for source in sorted(allowed & g.principal.sources):
            if source in files:options.append({'source_id':source,'input_kind':'excel','tables':[]})
            elif source in sources():
                policy=load_policy(source)
                options.append({'source_id':source,'input_kind':'mysql','tables':list(policy['tables'])})
    return {'enabled':enabled,'subject':g.principal.subject,'provider':model.provider() if enabled else None,'model_id':model.configuration() if enabled else None,'sources':options,
            'raw_rows_sent':False,'max_excel_bytes':2*1024*1024}


@blueprint.route('/v1/ontology/semantic/runs',methods=['GET','POST'])
def runs():
    admin()
    if request.method=='GET':return workflow.list_runs(Registry(),namespace(),g.principal)
    data=body(('source_id','idempotency_key','input_kind'),('business_context','workbook_base64','header_row','tables'))
    return workflow.run(Registry(),namespace(),g.principal,sources(),**data)


@blueprint.get('/v1/ontology/semantic/runs/<identity>')
def run(identity):
    admin();return workflow.get_run(Registry(),namespace(),identity,g.principal)


@blueprint.post('/v1/ontology/semantic/runs/<identity>/prepare-review')
def prepare(identity):
    admin()
    data=body(('expected_digest','entity_ids','edits','assignments','expected_active','expected_generation','reason'))
    return workflow.prepare_review(Registry(),namespace(),identity,g.principal,sources(),**data),201
