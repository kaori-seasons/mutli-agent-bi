"""Opt-in real model call with synthetic Excel only; no application DB or raw cells sent. Provider comes from the environment."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--env-file');parser.add_argument('--output',required=True);args=parser.parse_args()
    if args.env_file:
        values={}
        for line in Path(args.env_file).read_text().splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                key,value=line.strip().split('=',1);values[key]=value
        for k in ('MODEL_ID','ONTOLOGY_SEMANTIC_MODEL_ID','ONTOLOGY_SEMANTIC_PROVIDER','ONTOLOGY_SEMANTIC_BASE_URL','ONTOLOGY_SEMANTIC_API_KEY','DEFAULT_REGION','ACCESS_KEY','SECRET_ACCESS_KEY','AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN','AWS_PROFILE'):
            if values.get(k) and k not in os.environ:os.environ[k]=values[k]
    from ontology.semantic import model, workflow
    from ontology.registry import Registry
    from server.auth import Principal
    from server.errors import ServiceError
    from tests.test_semantic_discovery import workbook
    result=None;error=None;configured=model.provider()
    with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,ONTOLOGY_SEMANTIC_ENABLED='true',ONTOLOGY_SEMANTIC_SOURCES='["synthetic-excel"]',ONTOLOGY_SEMANTIC_EXCEL_SOURCES='["synthetic-excel"]',ONTOLOGY_PLANNER_ROLLOUT_PERCENT='0'):
        registry=Registry(Path(directory)/'registry.sqlite3')
        try:result=run(registry,'default',Principal('local-smoke',frozenset({'synthetic-excel'}),True),{},'synthetic-excel','one-real-call','excel',workbook_base64=workbook(),business_context='合成零售示例；请区分交易域和客户域。')
        except ServiceError as e:error=e.code
        artifact=result.get('artifact') if result else None
        report={'recorded_at':datetime.now(timezone.utc).isoformat(),'scope':'real_model_synthetic_excel_only','real_model_attempted':True,
                'state':result['state'] if result else 'failed','error_code':result.get('error_code') if result else error,
                'provider':artifact['model']['provider'] if artifact else configured,'prompt_version':model.PROMPT_VERSION,
                'model_evidence':artifact['model'] if artifact else None,
                'candidate_counts':dict(Counter(e['kind'] for e in artifact['document']['entities'])) if artifact else {},
                'claims':artifact['claims'] if artifact else None,'relation_evidence':artifact['relation_evidence'] if artifact else None,
                'candidate_only':bool(artifact) and all(e['availability']=='candidate' for e in artifact['document']['entities']),
                'active_release':registry.active('default')['release_id'],'rollout_percent':0,
                'limitations':['One synthetic workbook; not business semantic accuracy acceptance.','No real business rows, databases or Cognito contacted.','Raw spreadsheet cells excluded from model request.']}
    output=Path(args.output);output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:report[k] for k in ('state','error_code','candidate_counts','candidate_only')},ensure_ascii=False))
    return 0 if report['state']=='complete' else 1

if __name__=='__main__':raise SystemExit(main())
