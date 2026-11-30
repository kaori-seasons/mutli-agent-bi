"""Local engineering acceptance. Never loads .env or treats fixture responses as real LLM evidence."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
import unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);args=parser.parse_args()
    if not os.getenv('P0_MYSQL_TEST_PORT') or os.getenv('P0_MYSQL_TEST_ALLOW_CREATE')!='1':parser.error('requires a disposable local MySQL fixture; application .env is never loaded')
    suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'),top_level_dir=str(ROOT));result=unittest.TextTestRunner(verbosity=1).run(suite)
    from tests.test_semantic_transport import OBSERVATIONS
    files=sorted([*ROOT.glob('ontology/semantic/*.py'),ROOT/'ontology/registry.py',ROOT/'ontology/v2.py',ROOT/'ontology/planner/compiler.py',
                  ROOT/'server/semantic_api.py',ROOT/'server/ontology_api.py',ROOT/'main.py',ROOT/'components/Ontology/SemanticDiscovery.tsx',
                  ROOT/'components/Ontology/ReviewDesk.tsx',ROOT/'pages/ontology-discover.tsx',ROOT/'utils/server/ontologyProxy.ts',ROOT/'.env_template'])
    report={'recorded_at':datetime.now(timezone.utc).isoformat(),'scope':'local_synthetic_engineering',
            'local_gate':'passed' if result.wasSuccessful() and not result.skipped else 'failed','python':platform.python_version(),
            'tests':result.testsRun,'skipped':len(result.skipped),'failures':len(result.failures),'errors':len(result.errors),
            'failed_cases':[test.id() for test,_ in result.failures+result.errors],'measurements':OBSERVATIONS,
            'model_endpoint':'local_fixture_over_real_boto3_http','real_model_accuracy_gate':'not_evaluated',
            'source_sha256':{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
            'online_rollout_percent':0,'business_gate':'not_evaluated',
            'limitations':['Model responses are explicit fixtures, not evidence of real LLM domain accuracy.',
                'Local MySQL and RS256/JWKS fixtures; not live Cognito or production data.',
                'Real model smoke is a separate opt-in report; one synthetic call cannot establish business accuracy.']}
    path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'local_gate':report['local_gate'],'tests':result.testsRun,'output':str(path)}))
    return 0 if report['local_gate']=='passed' else 1

if __name__=='__main__':raise SystemExit(main())
