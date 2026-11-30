"""OpenAI-compatible semantic transport over real loopback HTTP. Responses are explicit fixtures, not LLM evidence."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ontology.discovery.compiler import identities
from ontology.registry import Registry
from ontology.semantic import excel, model, workflow
from ontology.semantic.compiler import validate_claims
from ontology.v2 import digest
from server.errors import ServiceError
from tests.test_discovery_p2 import observations, policy_config
from tests.test_registry_v2 import AUTHOR, INFOS
from tests.test_semantic_discovery import claims, workbook

KEY = 'synthetic-key-only'


def envelope(answer, finish='stop'):
    """One chat.completion chunk shaped like the endpoints this adapter targets (reasoning channel included)."""
    content = answer if isinstance(answer, str) or answer is None else json.dumps(answer, ensure_ascii=False)
    return dict(id='chatcmpl-fixture', object='chat.completion', created=0, model='fixture-served-name',
                choices=[dict(index=0, finish_reason=finish, message=dict(role='assistant', content=content, reasoning_content='fixture reasoning'))],
                usage=dict(prompt_tokens=11, completion_tokens=22, total_tokens=33, reasoning_tokens=7))


def by_labels(value, catalog):
    """The same claims, citing every column by its display label instead of its physical name."""
    labels = {t['name']: {c['name']: c['label'] for c in t['columns']} for t in catalog['tables']}
    value = copy.deepcopy(value)
    for concept in value['concepts']:
        concept['columns'] = [labels[concept['table']][c] for c in concept['columns']]
    for relation in value['relations']:
        relation['left_columns'] = [labels[relation['left_table']][c] for c in relation['left_columns']]
        relation['right_columns'] = [labels[relation['right_table']][c] for c in relation['right_columns']]
    return value


class Endpoint(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), Handler)
        self.state = dict(status=200, raw=b'{}', delay=0, requests=[])


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body=self.rfile.read(int(self.headers.get('Content-Length',0)))
        self.server.state['requests'].append((self.command,self.path,dict(self.headers),body))
        time.sleep(self.server.state['delay'])
        answer=self.server.state['raw']
        raw=json.dumps(answer(json.loads(body)),ensure_ascii=False).encode() if callable(answer) else answer
        try:
            self.send_response(self.server.state['status'])
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            pass  # the client gave up first, which is the point of the delay

    def log_message(self, *args): pass


class OpenAICompatibleTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.server=Endpoint();thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        def stop():self.server.shutdown();self.server.server_close();thread.join(timeout=5)
        self.addCleanup(stop)
        env=patch.dict(os.environ,ONTOLOGY_REGISTRY_PATH=str(Path(temp.name)/'registry.sqlite3'),ONTOLOGY_REGISTRY_NAMESPACE='default',
            ONTOLOGY_SEMANTIC_ENABLED='true',ONTOLOGY_SEMANTIC_SOURCES='["a"]',ONTOLOGY_SEMANTIC_EXCEL_SOURCES='["a"]',
            ONTOLOGY_SEMANTIC_PROVIDER='openai_compatible',ONTOLOGY_SEMANTIC_MODEL_ID='fixture-minicpm',
            ONTOLOGY_SEMANTIC_BASE_URL='http://127.0.0.1:'+str(self.server.server_address[1])+'/v1/',ONTOLOGY_SEMANTIC_API_KEY=KEY,
            ONTOLOGY_QUERY_SOURCES='[]',ONTOLOGY_PLANNER_SOURCES='[]',ONTOLOGY_PLANNER_ROLLOUT_PERCENT='0',
            NO_PROXY='127.0.0.1,localhost',no_proxy='127.0.0.1,localhost')
        env.start();self.addCleanup(env.stop)
        # Another protocol must never fall back to building a Bedrock client.
        bedrock=patch('ontology.semantic.model.aws.get',side_effect=AssertionError('Bedrock client built for another provider'));bedrock.start();self.addCleanup(bedrock.stop)
        self.registry=Registry();self.encoded=workbook();self.catalog=excel.read(self.encoded)[0]
        self.reply(claims(self.catalog))

    def reply(self, answer, finish='stop'):
        self.server.state['raw']=(answer if isinstance(answer, bytes) else json.dumps(envelope(answer, finish), ensure_ascii=False).encode())

    def run_job(self, key='one', **kw):
        return workflow.run(self.registry, 'default', AUTHOR, {}, 'a', key, 'excel', workbook_base64=self.encoded, **kw)

    def test_excel_candidates_over_loopback_http_with_bearer_and_model_evidence(self):
        job=self.run_job();self.assertEqual(job['state'],'complete',job)
        method,path,headers,body=self.server.state['requests'][0]
        self.assertEqual((method,path),('POST','/v1/chat/completions'));self.assertEqual(headers['Authorization'],'Bearer '+KEY)
        request=json.loads(body)
        self.assertEqual(request['model'],'fixture-minicpm');self.assertEqual((request['max_tokens'],request['temperature'],request['stream']),(8192,0,False))
        self.assertNotIn('tools',request);self.assertNotIn('response_format',request)
        self.assertEqual([m['role'] for m in request['messages']],['system','user'])
        self.assertIn('一律填 name',request['messages'][0]['content']);self.assertIn('"key":"edu"',request['messages'][0]['content'])
        self.assertEqual(set(json.loads(request['messages'][1]['content'])),{'catalog','profiles','business_context'})
        self.assertNotIn(b'PRIVATE-CELL',body)
        evidence=job['artifact']['model']
        self.assertEqual(evidence['provider'],'openai_chat_completions');self.assertEqual((evidence['model_id'],evidence['served_model']),('fixture-minicpm','fixture-served-name'))
        self.assertEqual((evidence['input_tokens'],evidence['output_tokens'],evidence['reasoning_tokens'],evidence['model_calls']),(11,22,7,1))
        self.assertEqual((evidence['prompt_version'],evidence['temperature'],evidence['raw_rows_sent']),(model.PROMPT_VERSION,0,False))
        self.assertNotIn('fixture reasoning',json.dumps(job))  # the reasoning channel is neither parsed nor stored
        self.assertTrue(all(e['availability']=='candidate' for e in job['artifact']['document']['entities']))
        self.assertIsNone(self.registry.active('default')['release_id'])

    def test_fenced_answer_citing_header_labels_is_bound_to_the_physical_columns(self):
        answer=by_labels(claims(self.catalog),self.catalog)
        self.reply('```json\n'+json.dumps(answer,ensure_ascii=False)+'\n```')
        job=self.run_job();self.assertEqual(job['state'],'complete',job)
        tables={t['name']:t for t in self.catalog['tables']}
        self.assertEqual(job['artifact']['claims']['concepts'][0]['columns'],['c1','c2','c3'])
        ids=identities('default','a',self.catalog['database'])
        mapping=next(e for e in job['artifact']['document']['entities'] if e['kind']=='Mapping')
        self.assertEqual(mapping['attributes']['target_ids'],[ids('field','sheet_1',c['name']) for c in tables['sheet_1']['columns']])
        self.assertEqual(job['artifact']['relation_evidence'][0]['validation'],'workbook_pass')
        self.assertEqual(job['artifact']['model']['output_sha256'],digest(answer))  # provenance keeps what the model actually wrote

    def test_transport_failures_are_reported_apart_from_unusable_output(self):
        good=claims(self.catalog)
        looped=envelope('',finish='length')  # a thinking model spending its whole budget on reasoning
        misplaced=envelope(good);misplaced['choices'][0]['message']['content']='';misplaced['choices'][0]['message']['reasoning_content']=json.dumps(good)
        tooled=envelope(good);tooled['choices'][0]['message']['tool_calls']=[dict(type='function',function=dict(name='run_sql',arguments='{}'))]
        configuration,unavailable,failed,truncated='SEMANTIC_MODEL_CONFIGURATION','SEMANTIC_MODEL_UNAVAILABLE','SEMANTIC_MODEL_FAILED','SEMANTIC_MODEL_TRUNCATED'
        cases=[(401,configuration),(403,configuration),(429,unavailable),(500,unavailable),(302,unavailable),
               (200,truncated,looped),(200,failed,misplaced),(200,failed,tooled),(200,failed,b'not json'),(200,failed,b'x'*(256*1024+1)),
               (200,failed,'结果如下：\n```json\n'+json.dumps(good,ensure_ascii=False)+'\n```')]
        for index,case in enumerate(cases):
            status,expected=case[0],case[1];raw=case[2] if len(case)>2 else b'{"error":{"message":"SECRET UPSTREAM TEXT"}}'
            with self.subTest(status=status,expected=expected,kind=str(raw)[:20]):
                self.server.state.update(status=status,raw=raw if isinstance(raw,bytes) else json.dumps(raw,ensure_ascii=False).encode())
                before=len(self.server.state['requests'])
                job=self.run_job('case-'+str(index))
                self.assertEqual((job['state'],job['error_code'],job['artifact']),('failed',expected,None))
                self.assertNotIn('SECRET',json.dumps(job))
                self.assertEqual(len(self.server.state['requests']),before+1)  # a redirect is never followed with the key

    def test_unreachable_endpoint_and_read_timeout_are_unavailable(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0));closed=probe.getsockname()[1]
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_BASE_URL='http://127.0.0.1:'+str(closed)+'/v1'):
            job=self.run_job('closed');self.assertEqual((job['state'],job['error_code']),('failed','SEMANTIC_MODEL_UNAVAILABLE'))
        self.server.state['delay']=2
        with patch('ontology.semantic.model.remaining_seconds',return_value=1):
            with self.assertRaises(ServiceError) as error:model._openai('fixture-minicpm','system','user')
        self.assertEqual(error.exception.code,'SEMANTIC_MODEL_UNAVAILABLE')

    def test_configuration_fails_closed_before_any_request(self):
        for change in [{'ONTOLOGY_SEMANTIC_API_KEY':''},{'ONTOLOGY_SEMANTIC_API_KEY':'bad key\n'},{'ONTOLOGY_SEMANTIC_BASE_URL':'http://model.example/v1'},
                       {'ONTOLOGY_SEMANTIC_BASE_URL':'https://user:pass@model.example/v1'},{'ONTOLOGY_SEMANTIC_BASE_URL':'https://model.example/v1?api_key=x'},
                       {'ONTOLOGY_SEMANTIC_BASE_URL':'ftp://model.example/v1'},{'ONTOLOGY_SEMANTIC_BASE_URL':''},{'ONTOLOGY_SEMANTIC_PROVIDER':'openai'},
                       {'ONTOLOGY_SEMANTIC_MODEL_ID':'','MODEL_ID':'anthropic.claude-3-haiku-20240307-v1:0'}]:
            with self.subTest(change=change),patch.dict(os.environ,change):
                with self.assertRaises(ServiceError) as error:self.run_job()
                self.assertEqual(error.exception.code,'SEMANTIC_MODEL_CONFIGURATION')
        self.assertEqual(self.server.state['requests'],[])

    def test_replay_never_calls_the_model_twice_and_is_bound_to_the_provider(self):
        one=self.run_job();two=self.run_job()
        self.assertEqual(one['id'],two['id']);self.assertEqual(len(self.server.state['requests']),1)
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_PROVIDER='bedrock'):
            with self.assertRaises(ServiceError) as error:self.run_job()
            self.assertEqual(error.exception.code,'IDEMPOTENCY_CONFLICT')
        self.assertEqual(len(self.server.state['requests']),1)

    def test_temperature_is_sent_recorded_and_bound_to_the_replay_key(self):
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_TEMPERATURE='0.6'):
            job=self.run_job('warm');self.assertEqual(job['state'],'complete',job)
            self.assertEqual(json.loads(self.server.state['requests'][-1][3])['temperature'],0.6)
            self.assertEqual(job['artifact']['model']['temperature'],0.6)
        for index,bad in enumerate(('hot','1.5','-0.1','nan','')):
            with self.subTest(bad=bad),patch.dict(os.environ,ONTOLOGY_SEMANTIC_TEMPERATURE=bad):
                before=len(self.server.state['requests'])
                with self.assertRaises(ServiceError) as error:self.run_job('bad-%d'%index)
                self.assertEqual(error.exception.code,'SEMANTIC_MODEL_CONFIGURATION');self.assertEqual(len(self.server.state['requests']),before)
        # The same key under another temperature is a different inference, not a replay.
        with patch.dict(os.environ,ONTOLOGY_SEMANTIC_TEMPERATURE='0.6'):self.run_job('shared')
        with self.assertRaises(ServiceError) as error:self.run_job('shared')
        self.assertEqual(error.exception.code,'IDEMPOTENCY_CONFLICT')

    def test_mysql_input_uses_the_same_endpoint(self):
        catalog=observations()['catalog']
        env=patch.dict(os.environ,ONTOLOGY_SEMANTIC_EXCEL_SOURCES='[]',ONTOLOGY_DISCOVERY_ENABLED='true',ONTOLOGY_DISCOVERY_POLICY=json.dumps(policy_config()))
        # The fixture answers from the catalog it is shown, as a model would.
        self.server.state['raw']=lambda request:envelope(claims(json.loads(request['messages'][1]['content'])['catalog']))
        collected=patch.object(workflow.Collector,'catalog',return_value=catalog),patch.object(workflow.Collector,'profile',side_effect=lambda table:{'table':table['name']}), \
            patch.object(workflow.Collector,'relation',return_value={'method':'fixture','validation':'sampled_pass'})
        with env,collected[0],collected[1],collected[2]:
            job=workflow.run(self.registry,'default',AUTHOR,INFOS,'a','mysql','mysql',business_context='合成数据')
        self.assertEqual(job['state'],'complete',job)
        self.assertEqual(job['artifact']['model']['provider'],'openai_chat_completions')
        sent=json.loads(json.loads(self.server.state['requests'][0][3])['messages'][1]['content'])
        self.assertEqual([t['name'] for t in sent['catalog']['tables']],['parents','children']);self.assertEqual(sent['business_context'],'合成数据')

    def test_ambiguous_or_unknown_labels_are_not_resolved(self):
        def catalog(labels, commented=False):
            columns=[dict(name='c'+str(i),dtype='int') for i in range(1,len(labels)+1)]
            for column,label in zip(columns,labels):
                if label is not None:column['label']=label
                if commented:column['comment']='订单编号'
            return dict(source_id='a',database='d',tables=[dict(name='t',columns=columns)],relations=[])
        def value(columns):
            return dict(domains=[dict(key='d',name='域',definition='边界',parent_key=None,tables=['t'],rationale='依据',confidence=.5)],
                        concepts=[dict(key='k',name='概念',definition='含义',domain_key='d',table='t',columns=columns,rationale='依据',confidence=.5)],
                        relations=[],metrics=[],uncertainties=['待确认'])
        for labels,columns,expected,commented in [
                (['编号','编号'],['c1'],['c1'],False),   # a duplicated label leaves the physical name working
                (['编号','编号'],['编号'],None,False),    # ...but is itself ambiguous
                (['c2','名称'],['c1'],['c1'],False),      # a label equal to another column's name never shadows that name
                (['编号','名称'],['c1','编号'],None,False),  # one column cited twice under two spellings
                (['编号','名称'],['备注'],None,False),      # a label no column carries
                ([None,None],['订单编号'],None,True)]:     # a MySQL comment is documentation, never a reference
            with self.subTest(labels=labels,columns=columns):
                claim=value(columns)
                if expected is None:
                    with self.assertRaises(ServiceError):validate_claims(claim,catalog(labels,commented))
                else:self.assertEqual(validate_claims(claim,catalog(labels,commented))['concepts'][0]['columns'],expected)


if __name__=='__main__':unittest.main()
