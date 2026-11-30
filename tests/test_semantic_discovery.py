"""Business-domain inference safety and lifecycle. Model outputs here are explicit fixtures."""
import base64
import copy
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import Workbook
from main import create_app
from ontology.registry import Registry
from ontology.semantic import excel, model, workflow
from ontology.semantic.compiler import validate_claims
from ontology.v2 import digest
from server.auth import Principal
from server.errors import ServiceError
from tests.test_registry_v2 import AUTHOR, REVIEWER, READER, INFOS
from tests.test_discovery_p2 import observations, policy_config


def workbook(mutate=None):
    book=Workbook();orders=book.active;orders.title='销售订单'
    orders.append(['订单编号','客户编号','金额']);orders.append([1,101,120]);orders.append([2,102,30])
    customers=book.create_sheet('客户档案');customers.append(['客户编号','客户姓名']);customers.append([101,'PRIVATE-CELL-ALICE']);customers.append([102,'PRIVATE-CELL-BOB'])
    if mutate:mutate(book)
    out=BytesIO();book.save(out);book.close()
    return base64.b64encode(out.getvalue()).decode()


def claims(catalog):
    tables=catalog['tables'];first,second=[t['name'] for t in tables]
    def domain(key,name,table):return dict(key=key,name=name,definition=name+'业务边界',parent_key=None,tables=[table],rationale='表名与字段含义',confidence=.8)
    return dict(domains=[domain('sales','交易域',first),domain('customer','客户域',second)],
        concepts=[dict(key=t['name'],name=t.get('label',t['name']),definition='人工待核验业务概念',domain_key='sales' if i==0 else 'customer',table=t['name'],columns=[c['name'] for c in t['columns']],rationale='列名与受限统计',confidence=.7) for i,t in enumerate(tables)],
        relations=[dict(left_table=first,left_columns=[tables[0]['columns'][1]['name']],right_table=second,right_columns=[tables[1]['columns'][0]['name']],description='业务归属关系',rationale='字段语义相近，需实证',confidence=.6)],
        metrics=[],uncertainties=['需业务负责人核验域边界'])


def response(value, **kwargs):
    return dict(stop_reason='end_turn',content=[dict(type='text',text=json.dumps(value,ensure_ascii=False))],usage=dict(input_tokens=100,output_tokens=200),**kwargs)


class SemanticTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        env=patch.dict(os.environ, ONTOLOGY_REGISTRY_PATH=str(Path(temp.name)/'registry.sqlite3'), ONTOLOGY_REGISTRY_NAMESPACE='default',
            ONTOLOGY_SEMANTIC_ENABLED='true',ONTOLOGY_SEMANTIC_SOURCES='["a"]',ONTOLOGY_SEMANTIC_EXCEL_SOURCES='["a"]',
            ONTOLOGY_SEMANTIC_MODEL_ID='fixture-claude',ONTOLOGY_QUERY_SOURCES='[]',ONTOLOGY_PLANNER_SOURCES='[]',ONTOLOGY_PLANNER_ROLLOUT_PERCENT='0')
        env.start();self.addCleanup(env.stop);self.registry=Registry();self.encoded=workbook();self.sent=[]
        mock=patch('ontology.semantic.model.aws.get');self.client=mock.start().return_value;self.addCleanup(mock.stop)
        self.answer=None
        def invoke(**kwargs):
            body=json.loads(kwargs['body']);payload=json.loads(body['messages'][0]['content'][0]['text']);self.sent.append(payload)
            result=self.answer if self.answer is not None else claims(payload['catalog'])
            return {'body':BytesIO(json.dumps(response(result),ensure_ascii=False).encode())}
        self.client.invoke_model.side_effect=invoke

    def run_job(self,key='one',**kw):
        return workflow.run(self.registry,'default',AUTHOR,{},'a',key,'excel',workbook_base64=self.encoded,**kw)

    def handoff(self,job=None,selected=None,edits=None,assignments=None):
        job=job or self.run_job();entities=job['artifact']['document']['entities']
        selected=selected or [e['id'] for e in entities if e['kind'] in ('DataDomain','DomainMembership','BusinessConcept','Mapping')]
        state=self.registry.active('default')
        return workflow.prepare_review(self.registry,'default',job['id'],AUTHOR,{},job['digest'],selected,edits or {},assignments or {},state['release_id'],state['generation'],'人工确认域划分与字段含义')

    def test_excel_model_candidates_human_adjustment_review_publish_and_no_raw_rows(self):
        job=self.run_job();self.assertEqual(job['state'],'complete',job)
        entities=job['artifact']['document']['entities'];self.assertTrue(all(e['availability']=='candidate' for e in entities))
        self.assertNotIn('PRIVATE-CELL',json.dumps(self.sent));self.assertNotIn('PRIVATE-CELL',json.dumps(job))
        self.assertEqual(self.registry.pending('default',AUTHOR)['changesets'],[])
        self.assertEqual(self.registry.history('default',AUTHOR)['releases'],[])
        domains=[e for e in entities if e['kind']=='DataDomain'];membership=next(e for e in entities if e['kind']=='DomainMembership')
        change=self.handoff(job,edits={domains[0]['id']:{'name':'人工修订交易域'}},assignments={membership['id']:domains[1]['id']})
        updated={e['id']:e for e in change['document']['entities']}
        self.assertEqual(updated[domains[0]['id']]['name'],'人工修订交易域')
        self.assertEqual(updated[membership['id']]['attributes']['domain_id'],domains[1]['id'])
        self.assertIsNone(self.registry.active('default')['release_id'])
        with self.assertRaises(ServiceError):self.registry.review(change['id'],AUTHOR,change['digest'],'approved','不能自审')
        with self.assertRaises(ServiceError):self.registry.publish(change['id'],AUTHOR,change['digest'],{})
        self.registry.review(change['id'],REVIEWER,change['digest'],'approved','独立确认')
        published=self.registry.publish(change['id'],AUTHOR,change['digest'],{})
        pin=self.registry.pin('default',READER)
        self.assertEqual(pin['release_id'],published['release_id'])
        self.assertIn('DataDomain',[e['kind'] for e in pin['entities'].values()])
        self.assertTrue(all(e['availability']=='reference' for e in pin['entities'].values()))
        self.assertNotIn('MetricContract',[e['kind'] for e in pin['entities'].values()])
        self.assertEqual(os.environ['ONTOLOGY_PLANNER_ROLLOUT_PERCENT'],'0')
        self.assertTrue(all(e['availability']=='candidate' for e in workflow.get_run(self.registry,'default',job['id'],AUTHOR)['artifact']['document']['entities']))

    def test_model_uses_native_no_tools_bounded_call(self):
        self.run_job();self.client.invoke_model.assert_called_once()
        args=self.client.invoke_model.call_args.kwargs;body=json.loads(args['body'])
        self.assertEqual(body['max_tokens'],8192);self.assertNotIn('tools',body)
        self.assertEqual(args['modelId'],'fixture-claude');self.assertEqual(self.sent[0]['catalog']['tables'][0]['label'],'销售订单')
        self.assertIn('columns',self.sent[0]['profiles'][0])

    def test_idempotency_survives_restart_no_second_model_charge(self):
        one=self.run_job();self.registry=Registry();two=self.run_job();self.assertEqual(one['id'],two['id'])
        self.client.invoke_model.assert_called_once()
        with self.assertRaises(ServiceError):self.run_job(business_context='different')

    def test_no_permission_or_disabled_never_sends_to_model(self):
        for p in (READER,Principal('outsider',frozenset({'b'}),True)):
            with self.assertRaises(ServiceError):workflow.run(self.registry,'default',p,{},'a','denied','excel',workbook_base64=self.encoded)
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_ENABLED='false'):
            with self.assertRaises(ServiceError):self.run_job()
        self.client.invoke_model.assert_not_called()

    def test_model_failures_are_terminal_sanitized_and_not_synthetic_fallback(self):
        self.client.invoke_model.side_effect=RuntimeError('SECRET CREDENTIAL')
        job=self.run_job();self.assertEqual(job['state'],'failed');self.assertIsNone(job['artifact']);self.assertNotIn('SECRET',json.dumps(job))
        self.assertEqual(job['error_code'],'SEMANTIC_MODEL_FAILED');self.run_job();self.client.invoke_model.assert_called_once()
        with self.assertRaises(ServiceError):workflow.prepare_review(self.registry,'default',job['id'],AUTHOR,{},None,['x'],{},{},None,0,'reason')

    def test_truncated_non_json_tool_and_oversized_model_output_rejected(self):
        for raw in [dict(stop_reason='max_tokens',content=[]),dict(stop_reason='end_turn',content=[dict(type='tool_use',name='sql')]),dict(stop_reason='end_turn',content=[dict(type='text',text='NaN')]),'x'*(256*1024+1)]:
            with self.subTest(raw=str(raw)[:30]):
                self.client.invoke_model.side_effect=lambda **kw:{'body':BytesIO((raw if isinstance(raw,str) else json.dumps(raw)).encode())}
                with self.assertRaises(ServiceError):model.infer({},[],'')
        # Running out of output budget is reported apart from an unusable answer: it is the retryable case.
        self.client.invoke_model.side_effect=lambda **kw:{'body':BytesIO(json.dumps(dict(stop_reason='max_tokens',content=[])).encode())}
        with self.assertRaises(ServiceError) as error:model.infer({},[],'')
        self.assertEqual(error.exception.code,'SEMANTIC_MODEL_TRUNCATED')

    def test_single_code_fence_is_tolerated_but_no_other_decoration(self):
        answer=lambda text:dict(stop_reason='end_turn',content=[dict(type='text',text=text)])
        for text,accepted in [('```json\n{"domains": []}\n```',True),('```\n{"domains": []}\n```',True),('结果如下：\n```json\n{"domains": []}\n```',False),
                              ('```json\n{"domains": []}\n```\n```json\n{"x": 1}\n```',False),('```json\n{"domains": []}',False),('[{"domains": []}]',False)]:
            with self.subTest(text=text[:24]):
                self.client.invoke_model.side_effect=lambda **kw:{'body':BytesIO(json.dumps(answer(text)).encode())}
                if accepted:self.assertEqual(model.infer({},[],'')[0],{'domains': []})
                else:
                    with self.assertRaises(ServiceError):model.infer({},[],'')
        # Tolerance is about format only: a well-formed but empty answer still yields no candidates.
        self.client.invoke_model.side_effect=lambda **kw:{'body':BytesIO(json.dumps(answer('```json\n{"domains": []}\n```')).encode())}
        job=self.run_job('fenced');self.assertEqual(job['state'],'failed');self.assertIsNone(job['artifact'])
        self.assertIsNone(self.registry.active('default')['release_id'])

    def test_prompt_injection_cannot_add_sql_or_authority(self):
        catalog=excel.read(self.encoded)[0];self.answer=dict(claims(catalog),sql='DROP TABLE orders',availability='executable')
        job=self.run_job();self.assertEqual(job['state'],'failed');self.assertIsNone(job['artifact'])
        self.assertIsNone(self.registry.active('default')['release_id'])

    def test_complete_coverage_known_fields_and_acyclic_domains_required(self):
        catalog=excel.read(self.encoded)[0];valid=claims(catalog)
        mutations=[lambda c:c['domains'][0].update(tables=[]),lambda c:c['domains'][0].update(tables=['invented']),
          lambda c:c['domains'][0].update(parent_key='sales'),lambda c:c['domains'][1].update(tables=['sheet_1','sheet_2']),
          lambda c:c['concepts'][0].update(columns=['invented']),lambda c:c['concepts'][0].update(domain_key='customer'),
          lambda c:c.update(concepts=c['concepts'][:1]),lambda c:c['relations'][0].update(right_columns=['c1','c2']),
          lambda c:c['domains'][0].update(confidence=True),lambda c:c['domains'][0].update(confidence=float('nan'))]
        for mutate in mutations:
            value=copy.deepcopy(valid);mutate(value)
            with self.assertRaises(ServiceError):validate_claims(value,catalog)

    def test_overproduced_candidates_are_bounded_and_recorded_instead_of_failing_the_run(self):
        extra=[dict(left_table='sheet_1',left_columns=[left],right_table='sheet_2',right_columns=[right],description='超出上限的关系',rationale='依据',confidence=.5)
               for left,right in (('c1','c1'),('c1','c2'),('c3','c1'),('c3','c2'),('c2','c2'))]
        value=claims(excel.read(self.encoded)[0])  # the fixture client answers with whatever object it is given
        self.answer=dict(value,relations=value['relations']+extra,uncertainties=['待确认项']*40,
            metrics=[dict(name='记录数%d'%i,table='sheet_1',column=None,aggregation='count',unit='条',time_definition='全部时间',description='行数',rationale='每行一条记录',confidence=.5) for i in range(20)])
        job=self.run_job('overflow');self.assertEqual(job['state'],'complete',job)
        kept=job['artifact']['claims']
        self.assertEqual((len(kept['relations']),len(kept['uncertainties']),len(kept['metrics'])),(4,32,16))
        self.assertEqual(kept['relations'][0]['description'],'业务归属关系')  # the model's own order decides what survives
        overflow=job['artifact']['document']['migration']['model_overflow']
        self.assertEqual({key:len(items) for key,items in overflow.items()},{'relations':2,'uncertainties':8,'metrics':4})
        self.assertEqual(overflow['relations'],['sheet_1.c3 -> sheet_2.c2','sheet_1.c2 -> sheet_2.c2'])
        self.assertEqual(len(job['artifact']['relation_evidence']),4)  # only bounded relations reach the probes
        self.assertEqual(sum(e['kind']=='Relation' for e in job['artifact']['document']['entities']),4)
        change=self.handoff(job)  # the cut travels with the change into independent review
        self.assertEqual(change['document']['migration']['semantic_handoff']['model_overflow']['relations'],overflow['relations'])

    def test_repeated_candidates_keep_one_copy_and_same_name_metrics_stay_distinct(self):
        value=claims(excel.read(self.encoded)[0])
        amount=lambda aggregation:dict(name='金额',table='sheet_1',column='c3',aggregation=aggregation,unit='元',time_definition='全部时间',description='金额',rationale='成交金额列',confidence=.5)
        self.answer=dict(value,relations=value['relations']*3,metrics=[amount('sum'),amount('avg'),amount('sum')])
        job=self.run_job('repeats');self.assertEqual(job['state'],'complete',job)
        entities=job['artifact']['document']['entities']
        self.assertEqual(sum(e['kind']=='Relation' for e in entities),1);self.assertEqual(sum(e['kind']=='Metric' for e in entities),2)
        self.assertEqual({e['attributes']['aggregation'] for e in entities if e['kind']=='Metric'},{'sum','avg'})
        self.assertEqual(job['artifact']['document']['migration']['model_overflow'],{'duplicates':['Relation','Relation','Metric']})

    def test_optional_candidates_that_break_the_contract_are_dropped_and_recorded(self):
        value=claims(excel.read(self.encoded)[0])
        count=dict(name='记录数',table='sheet_1',column=None,aggregation='count',unit='条',time_definition='全部时间',description='行数',rationale='每行一条记录',confidence=.5)
        self.answer=dict(value,relations=value['relations']+[dict(left_table='sheet_1',left_columns=['c9'],right_table='sheet_2',right_columns=['c1'],description='引用了不存在的列',rationale='依据',confidence=.5)],
            metrics=[dict(name='金额合计',table='sheet_1',column=None,aggregation='sum',unit='元',time_definition='全部时间',description='求和却没有列',rationale='依据',confidence=.5),
                     dict(name='缺少单位',table='sheet_1',column='c3',aggregation='sum',time_definition='全部时间',description='金额',rationale='依据',confidence=.5),count])
        job=self.run_job('pruned');self.assertEqual(job['state'],'complete',job)
        entities=job['artifact']['document']['entities']
        self.assertEqual((sum(e['kind']=='Relation' for e in entities),sum(e['kind']=='Metric' for e in entities)),(1,1))
        dropped=job['artifact']['document']['migration']['model_overflow']['invalid']
        self.assertEqual(len(dropped),3);self.assertTrue(all(reason.startswith(('relation ','metric ')) for reason in dropped))
        # The strict entry point still rejects the very same answer outright.
        with self.assertRaises(ServiceError):validate_claims(self.answer,excel.read(self.encoded)[0])

    def test_bounding_never_rescues_an_answer_that_leaves_a_table_uncovered(self):
        concept=lambda key,table:dict(key=key,name=key,definition='含义',domain_key='sales',table=table,columns=['c1'],rationale='依据',confidence=.5)
        self.answer=dict(claims(excel.read(self.encoded)[0]),concepts=[concept('k%02d'%i,'sheet_1') for i in range(64)]+[concept('late','sheet_2')])
        job=self.run_job('coverage');self.assertEqual((job['state'],job['error_code'],job['artifact']),('failed','SEMANTIC_VALIDATION_FAILED',None))
        self.assertEqual(self.registry.pending('default',AUTHOR)['changesets'],[])

    def test_relation_needs_physical_evidence_and_explicit_human_direction(self):
        job=self.run_job();self.assertEqual(job['artifact']['relation_evidence'][0]['validation'],'workbook_pass')
        relation=next(e for e in job['artifact']['document']['entities'] if e['kind']=='Relation')
        with self.assertRaises(ServiceError):self.handoff(job,[relation['id']])
        attributes=dict(relation['attributes'],join_type='left',cardinality='many-to-one')
        change=self.handoff(job,[relation['id']],{relation['id']:{'attributes':attributes}})
        self.assertIn(relation['id'],[e['id'] for e in change['document']['entities']])
        self.encoded=workbook(lambda b:b.worksheets[1].append([101,'duplicate']))
        failed=self.run_job('duplicates');self.assertEqual(failed['artifact']['relation_evidence'][0]['validation'],'workbook_fail')
        relation=next(e for e in failed['artifact']['document']['entities'] if e['kind']=='Relation')
        with self.assertRaises(ServiceError):self.handoff(failed,[relation['id']],{relation['id']:{'attributes':dict(relation['attributes'],join_type='left',cardinality='many-to-one')}})

    def test_unknown_or_orphan_relation_never_passes(self):
        for value,status in [(999,'workbook_fail'),('101','type_mismatch'),(None,'type_mismatch')]:
            self.encoded=workbook(lambda b: [setattr(b.worksheets[0].cell(row=r,column=2),'value',value) for r in (2,3)])
            job=self.run_job(str(value));self.assertEqual(job['artifact']['relation_evidence'][0]['validation'],status)

    def test_expiry_corruption_revoked_scope_and_cas_block_handoff(self):
        job=self.run_job()
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_SOURCES='[]',ONTOLOGY_SEMANTIC_EXCEL_SOURCES='[]'):
            with self.assertRaises(ServiceError):self.handoff(job)
        with self.registry.connection(write=True) as db:db.execute('UPDATE semantic_runs SET expires=0')
        with self.assertRaises(ServiceError):self.handoff(job)
        with self.registry.connection(write=True) as db:db.execute("UPDATE semantic_runs SET expires=?,digest='corrupt'",(time.time()+100,))
        with self.assertRaises(ServiceError):workflow.get_run(self.registry,'default',job['id'],AUTHOR)

    def test_expired_evidence_blocks_already_handed_off_change(self):
        change=self.handoff()
        with self.registry.connection(write=True) as db:db.execute('UPDATE semantic_runs SET expires=0')
        with self.assertRaises(ServiceError):self.registry.review(change['id'],REVIEWER,change['digest'],'approved','review')

    def test_physical_bindings_and_model_evidence_cannot_be_edited(self):
        job=self.run_job();target=next(e for e in job['artifact']['document']['entities'] if e['kind']=='Field')
        for edit in ({'availability':'executable'},{'source_ids':['b']},{'attributes':dict(target['attributes'],physical_name='other')}):
            with self.assertRaises(ServiceError):self.handoff(job,[target['id']],{target['id']:edit})

    def test_interrupted_jobs_and_global_concurrency_fail_closed(self):
        job=self.run_job()
        with self.registry.connection(write=True) as db:db.execute("UPDATE semantic_runs SET state='running',lease_until=?",(time.time()+60,))
        with self.assertRaises(ServiceError):self.run_job('another')
        with self.registry.connection(write=True) as db:db.execute('UPDATE semantic_runs SET lease_until=0')
        self.assertEqual(self.run_job()['error_code'],'RUN_INTERRUPTED');self.client.invoke_model.assert_called_once()

    def test_existing_active_entities_survive_new_handoff(self):
        first=self.handoff();self.registry.review(first['id'],REVIEWER,first['digest'],'approved','okay');self.registry.publish(first['id'],AUTHOR,first['digest'],{})
        original={e['id']:e for e in first['document']['entities']}
        self.encoded=workbook(lambda b:setattr(b.worksheets[0],'title','新订单'))
        second=self.handoff(self.run_job('newfile'));updated={e['id']:e for e in second['document']['entities']}
        self.assertTrue(set(original)<set(updated));self.assertTrue(all(updated[k]==v for k,v in original.items()))

    def test_excel_rejects_formulas_hidden_duplicate_headers_and_oversized_sheets(self):
        for mutate in [lambda b:setattr(b.worksheets[0]['C2'],'value','=1+1'),lambda b:setattr(b.worksheets[1],'sheet_state','hidden'),
                       lambda b:setattr(b.worksheets[0]['B1'],'value','订单编号'),lambda b:b.worksheets[0].cell(2002,1,'x'),lambda b:b.worksheets[0].cell(1,65,'overflow')]:
            with self.assertRaises(ServiceError):excel.read(workbook(mutate))
        self.client.invoke_model.assert_not_called()

    def test_excel_rejects_invalid_binary_xml_entities_and_external_links(self):
        for encoded in ['not base64',base64.b64encode(b'not a workbook').decode()]:
            with self.assertRaises(ServiceError):excel.read(encoded)
        for name,data in [('xl/externalLinks/link.xml',b'x'),('xl/vbaProject.bin',b'x'),('evil.xml',b'<!DOCTYPE x [<!ENTITY y "test">]>')]:
            out=BytesIO(base64.b64decode(self.encoded))
            with ZipFile(out,'a') as z:z.writestr(name,data)
            with self.assertRaises(ServiceError):excel.read(base64.b64encode(out.getvalue()).decode())

    def test_mysql_uses_same_model_and_rejects_catalog_drift(self):
        catalog=observations()['catalog'];config=policy_config()
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_EXCEL_SOURCES='[]',ONTOLOGY_DISCOVERY_ENABLED='true',ONTOLOGY_DISCOVERY_POLICY=json.dumps(config)), \
             patch.object(workflow.Collector,'catalog',return_value=catalog),patch.object(workflow.Collector,'profile',side_effect=lambda table:{'table':table['name']}), \
             patch.object(workflow.Collector,'relation',return_value={'method':'fixture','validation':'sampled_pass'}):
            result=workflow.run(self.registry,'default',AUTHOR,INFOS,'a','mysql','mysql')
            self.assertEqual(result['state'],'complete',result)
            with patch.object(workflow.Collector,'catalog',side_effect=[catalog,dict(catalog,fingerprint='drift')]):
                result=workflow.run(self.registry,'default',AUTHOR,INFOS,'a','drift','mysql')
                self.assertEqual(result['error_code'],'STALE_BINDING');self.assertIsNone(result['artifact'])

    def test_idempotency_is_bound_to_excel_source(self):
        self.run_job()
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_SOURCES='["a","b"]',ONTOLOGY_SEMANTIC_EXCEL_SOURCES='["a","b"]'):
            with self.assertRaises(ServiceError) as error:workflow.run(self.registry,'default',AUTHOR,{},'b','one','excel',workbook_base64=self.encoded)
            self.assertEqual(error.exception.code,'IDEMPOTENCY_CONFLICT')
        self.client.invoke_model.assert_called_once()

    def test_excel_bindings_cannot_execute_mysql_even_with_matching_database(self):
        from tests.test_registry_v2 import document
        from ontology.registry import validate_executable
        from ontology.planner.compiler import catalog_for
        from server.execution import QueryBudget
        doc=document();doc['entities'][0]['attributes']['engine']='excel'
        with self.assertRaises(ServiceError):validate_executable(doc,INFOS)
        with patch.object(workflow.Collector,'catalog') as catalog:
            with self.assertRaises(ServiceError):catalog_for({e['id']:e for e in doc['entities']},INFOS['a'],QueryBudget())
            catalog.assert_not_called()

    def test_storage_capacity_and_short_deadline_prevent_model_call(self):
        from server.execution import request_deadline
        token=request_deadline.set(time.monotonic()+1)
        try:
            job=self.run_job();self.assertEqual(job['error_code'],'BUDGET_EXCEEDED');self.client.invoke_model.assert_not_called()
        finally:request_deadline.reset(token)

    def test_source_filter_and_api_auth_input_contract(self):
        client=create_app().test_client()
        self.assertEqual(client.get('/v1/ontology/semantic/config').status_code,401)
        client=create_app(verifier=lambda _:READER).test_client()
        self.assertEqual(client.get('/v1/ontology/semantic/config').status_code,403)
        client=create_app(verifier=lambda _:AUTHOR).test_client()
        with patch('server.semantic_api.sources',return_value={}):
            config=client.get('/v1/ontology/semantic/config').json
            self.assertEqual((config['provider'],config['model_id']),('bedrock','fixture-claude'))
            self.assertEqual(config['sources'],[{'source_id':'a','input_kind':'excel','tables':[]}])
            bad=client.post('/v1/ontology/semantic/runs',json=dict(source_id='a',idempotency_key='bad',input_kind='excel',sql='SELECT 1'))
            self.assertEqual(bad.status_code,422)
            good=client.post('/v1/ontology/semantic/runs',json=dict(source_id='a',idempotency_key='http',input_kind='excel',workbook_base64=self.encoded))
            self.assertEqual(good.status_code,200);self.assertEqual(good.json['state'],'complete')
        outsider=Principal('outsider',frozenset({'b'}),True)
        self.assertEqual(workflow.list_runs(self.registry,'default',outsider)['runs'],[])
        with self.assertRaises(ServiceError):workflow.get_run(self.registry,'default',good.json['id'],outsider)


if __name__=='__main__':unittest.main()
