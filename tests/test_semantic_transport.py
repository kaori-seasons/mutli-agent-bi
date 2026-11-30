"""Real HTTP/RS256 and boto3 transport to a local model fixture; explicitly not real LLM accuracy."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import boto3
from botocore.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from werkzeug.serving import make_server
from main import create_app
from ontology.registry import Registry
from server import conf
from tests import test_p3_local_acceptance as acceptance
from tests.test_p3_local_acceptance import QuietHandler
from tests import test_p3_mysql as mysql_fixture
from tests.test_semantic_discovery import claims, response, workbook

OBSERVATIONS={}


class SemanticTransportTests(unittest.TestCase):
    token=acceptance.LocalAcceptanceTests.token
    http=acceptance.LocalAcceptanceTests.http

    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.path=Path(tmp.name)
        env=patch.dict(os.environ,ONTOLOGY_REGISTRY_PATH=str(self.path/'registry.sqlite3'),ONTOLOGY_REGISTRY_NAMESPACE='default',
            ONTOLOGY_SEMANTIC_ENABLED='true',ONTOLOGY_SEMANTIC_SOURCES='["a","file"]',ONTOLOGY_SEMANTIC_EXCEL_SOURCES='["file"]',ONTOLOGY_SEMANTIC_MODEL_ID='fixture-claude',
            ONTOLOGY_PLANNER_SOURCES='[]',ONTOLOGY_PLANNER_ROLLOUT_PERCENT='0',ONTOLOGY_QUERY_SOURCES='[]',ONTOLOGY_GOVERNANCE_SOURCES='[]',
            BACK_USER_POOL_REGION='us-east-1',BACK_USER_POOL_ID='us-east-1_localFixture',BACK_USER_CLIENT_ID='LocalFixtureClient',AUTH_ADMIN_GROUPS='local-admins',
            AUTH_SOURCE_GRANTS=json.dumps({'group:local-readers':['a','file'],'group:local-admins':['a','file']}))
        env.start();self.addCleanup(env.stop)
        self.key=rsa.generate_private_key(public_exponent=65537,key_size=2048);self.issuer='https://cognito-idp.us-east-1.amazonaws.com/us-east-1_localFixture'
        keys=patch('server.auth._jwks',return_value=SimpleNamespace(get_signing_key_from_jwt=lambda _:SimpleNamespace(key=self.key.public_key())))
        keys.start();self.addCleanup(keys.stop)
        self.sent=[];sent=self.sent;self.stop_reason='end_turn';owner=self
        class ModelHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                payload=json.loads(body['messages'][0]['content'][0]['text']);sent.append(payload)
                value=claims(payload['catalog'])
                if payload['catalog']['tables'][0]['engine']=='InnoDB':
                    value['relations']=[dict(left_table='orders',left_columns=['tenant_id','customer_id'],right_table='customers',right_columns=['tenant_id','id'],description='订单归属客户',rationale='复合键核验',confidence=.7)]
                data=response(value);data['stop_reason']=owner.stop_reason
                raw=json.dumps(data,ensure_ascii=False).encode()
                self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            def log_message(self,*a):pass
        self.model_server=ThreadingHTTPServer(('127.0.0.1',0),ModelHandler)
        self.start(self.model_server)
        native=boto3.client('bedrock-runtime',region_name='us-east-1',aws_access_key_id='LOCALFIXTUREONLY',aws_secret_access_key='local-fixture-only',
            endpoint_url='http://127.0.0.1:'+str(self.model_server.server_port),config=Config(connect_timeout=2,read_timeout=5,retries={'max_attempts':0}))
        self.addCleanup(native.close)
        client=patch('ontology.semantic.model.aws.get',return_value=native);client.start();self.addCleanup(client.stop)
        info=patch.dict(conf.mysql_info,{'a':getattr(self,'info',dict(source_id='a',db='unused'))},clear=True);info.start();self.addCleanup(info.stop)
        self.server=make_server('127.0.0.1',0,create_app(),threaded=True,request_handler=QuietHandler);self.start(self.server)
        self.base='http://127.0.0.1:'+str(self.server.server_port);self.registry=Registry()

    def start(self,server):
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def cleanup():server.shutdown();server.server_close();thread.join(timeout=5)
        self.addCleanup(cleanup)

    def generate(self,kind='excel',key='transport'):
        payload=dict(source_id='file' if kind=='excel' else 'a',input_kind=kind,idempotency_key=key)
        if kind=='excel':payload['workbook_base64']=workbook()
        status,job=self.http('/v1/ontology/semantic/runs',payload,subject='author',admin=True)
        self.assertEqual(status,200,job);self.assertEqual(job['state'],'complete',job)
        return job

    def promote(self,job):
        ids=[e['id'] for e in job['artifact']['document']['entities'] if e['kind'] in ('DataDomain','DomainMembership','BusinessConcept','Mapping')]
        payload=dict(expected_digest=job['digest'],entity_ids=ids,edits={},assignments={},expected_active=None,expected_generation=0,reason='核验域与映射')
        status,change=self.http('/v1/ontology/semantic/runs/'+job['id']+'/prepare-review',payload,subject='author',admin=True)
        self.assertEqual(status,201,change)
        review=dict(expected_digest=change['digest'],decision='approved',reason='独立业务复核')
        status,_=self.http('/v1/ontology/changesets/'+change['id']+'/review',review,subject='author',admin=True);self.assertEqual(status,403)
        status,result=self.http('/v1/ontology/changesets/'+change['id']+'/review',review,subject='reviewer',admin=True);self.assertEqual(status,200,result)
        status,result=self.http('/v1/ontology/releases',dict(changeset_id=change['id'],expected_digest=change['digest']),subject='author',admin=True);self.assertEqual(status,200,result)
        return change

    def test_excel_signed_http_native_model_transport_and_independent_review(self):
        for token in ('','forged',self.token(client_id='wrong')):
            status,_=self.http('/v1/ontology/semantic/config',token=token);self.assertEqual(status,401)
        status,_=self.http('/v1/ontology/semantic/config');self.assertEqual(status,403)
        self.assertEqual(len(self.sent),0)
        job=self.generate();self.promote(job)
        status,result=self.http('/v1/knowledge/search',dict(source_ids=['file'],question='交易域'))
        self.assertEqual(status,200,result);self.assertIn('DataDomain',json.dumps(result))
        self.assertNotIn('PRIVATE-CELL',json.dumps(self.sent));self.assertEqual(len(self.sent),1)
        OBSERVATIONS['excel']={'transport':'real_loopback_http_rs256_and_boto3','model':'local_response_fixture','candidate_only_until_human_review':True,'raw_cells_sent':False,'approved_domains_searchable':True,'rollout_percent':0}

    def test_model_truncation_over_real_transport_does_not_emit_partial_candidates(self):
        self.stop_reason='max_tokens'
        status,job=self.http('/v1/ontology/semantic/runs',dict(source_id='file',input_kind='excel',idempotency_key='truncated',workbook_base64=workbook()),subject='author',admin=True)
        self.assertEqual(status,200);self.assertEqual(job['error_code'],'SEMANTIC_MODEL_TRUNCATED');self.assertIsNone(job['artifact'])


@unittest.skipUnless(os.getenv('P0_MYSQL_TEST_PORT') and os.getenv('P0_MYSQL_TEST_ALLOW_CREATE')=='1','disposable MySQL fixture not enabled')
class SemanticMySQLTests(SemanticTransportTests):
    @classmethod
    def setUpClass(cls):
        mysql_fixture.PlannerMySQLTests.setUpClass();cls.addClassCleanup(mysql_fixture.PlannerMySQLTests.doClassCleanups)
        cls.info,cls.admin,cls.database=mysql_fixture.PlannerMySQLTests.info,mysql_fixture.PlannerMySQLTests.admin,mysql_fixture.PlannerMySQLTests.database

    def setUp(self):
        super().setUp()
        policy={'a':dict(sample_rows=20,tables={'customers':dict(columns=['tenant_id','id','region'],profile_columns=['id'],sensitive_columns=[]),
                'orders':dict(columns=['tenant_id','id','customer_id','amount'],profile_columns=['amount'],sensitive_columns=[])},relations=[])}
        env=patch.dict(os.environ,ONTOLOGY_DISCOVERY_ENABLED='true',ONTOLOGY_DISCOVERY_POLICY=json.dumps(policy));env.start();self.addCleanup(env.stop)

    def test_mysql_real_catalog_profiles_relation_counterexample_and_domain_publication(self):
        job=self.generate('mysql');artifact=job['artifact']
        self.assertEqual(artifact['sql_calls'],12)
        self.assertEqual(artifact['relation_evidence'][0]['validation'],'sampled_fail') # fixture has orphan customer 99
        self.assertEqual(artifact['relation_evidence'][0]['orphan_count'],1)
        self.assertEqual(len(artifact['catalog']['tables']),2);self.assertEqual(len(artifact['profiles']),2)
        self.promote(job)
        OBSERVATIONS['mysql']={'catalog_profile_relation_sql_calls':artifact['sql_calls'],'tables':2,'model_calls':1,'orphan_count':1,'unsafe_relation_blocked':True,'model':'local_response_fixture','rollout_percent':0}

    def test_mysql_drift_after_handoff_blocks_approval(self):
        job=self.generate('mysql');ids=[e['id'] for e in job['artifact']['document']['entities'] if e['kind']=='DataDomain']
        status,change=self.http('/v1/ontology/semantic/runs/'+job['id']+'/prepare-review',dict(expected_digest=job['digest'],entity_ids=ids,edits={},assignments={},expected_active=None,expected_generation=0,reason='核验'),subject='author',admin=True)
        self.assertEqual(status,201,change)
        with self.admin.cursor() as c:c.execute(f"ALTER TABLE {self.database}.orders COMMENT='changed'")
        try:
            status,result=self.http('/v1/ontology/changesets/'+change['id']+'/review',dict(expected_digest=change['digest'],decision='approved',reason='复核'),subject='reviewer',admin=True)
            self.assertEqual(status,409,result);self.assertEqual(result['error']['code'],'STALE_BINDING')
        finally:
            with self.admin.cursor() as c:c.execute(f"ALTER TABLE {self.database}.orders COMMENT=''")
