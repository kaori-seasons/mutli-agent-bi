"""Opt-in repeated real-model domain inference on synthetic data; writes an evidence report and never prints credentials.

Excel mode always runs. MySQL mode needs the same disposable-instance guard as the test-suite (P0_MYSQL_TEST_*),
loads the synthetic schema there behind a SELECT-only reader and drops it afterwards. Model configuration is read
from the process environment only (ONTOLOGY_SEMANTIC_*). Nothing is handed off or published. The report is rewritten
after every group so a later failure cannot erase earlier evidence.
"""
import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))

from server.errors import ServiceError
from tests import semantic_fixtures as fixture

CONTEXT = '这是一家户外用品零售企业的数据。请区分交易、客户、商品、库存仓储、采购供应等业务域。'
SOURCES = dict(excel='synthetic-excel', mysql='synthetic-mysql')


def logical(kind, table, column=None):
    """Excel sheet_k / cN -> logical table / column. MySQL names are already logical."""
    name = fixture.NAMES[int(table.split('_')[1]) - 1] if kind == 'excel' else table
    if column is None: return name
    return fixture.COLUMNS[name][int(column[1:]) - 1] if kind == 'excel' else column


def partition(claims, kind):
    """Agreement with the reference grouping, ignoring what the model called its domains."""
    assigned = {logical(kind, table): domain['key'] for domain in claims['domains'] for table in domain['tables']}
    names = fixture.NAMES
    together = wrong_together = wrong_apart = 0
    for index, left in enumerate(names):
        for right in names[index + 1:]:
            same = assigned[left] == assigned[right]; expected = fixture.DOMAINS[left] == fixture.DOMAINS[right]
            together += same and expected; wrong_together += same and not expected; wrong_apart += expected and not same
    clusters = [[fixture.LABELS[name] for name in names if assigned[name] == domain['key']] for domain in claims['domains']]
    return dict(pairwise=dict(correctly_together=together, wrongly_together=wrong_together, wrongly_apart=wrong_apart),
                precision=round(together / (together + wrong_together), 3) if together + wrong_together else None,
                recall=round(together / (together + wrong_apart), 3) if together + wrong_apart else None,
                matches_reference=not wrong_together and not wrong_apart,
                domains=[dict(name=domain['name'], tables=labels) for domain, labels in zip(claims['domains'], clusters)], clusters=clusters)


def relations(claims, kind, evidence):
    rows = []
    for claim, proof in zip(claims['relations'], evidence):
        pair = (logical(kind, claim['left_table']), logical(kind, claim['left_table'], claim['left_columns'][0]),
                logical(kind, claim['right_table']), logical(kind, claim['right_table'], claim['right_columns'][0]))
        mirror = (pair[2], pair[3], pair[0], pair[1])
        status = ('multi-column' if len(claim['left_columns']) != 1 else 'matches_reference' if pair in fixture.RELATIONS
                  else 'reversed_direction' if mirror in fixture.RELATIONS else 'not_in_reference')
        rows.append(dict(left=pair[0] + '.' + pair[1], right=pair[2] + '.' + pair[3], reference=status,
                         validation=proof.get('validation'), orphan_count=proof.get('orphan_count')))
    return rows


def observe(job, kind, context, seconds, reason=None):
    artifact, row = job.get('artifact'), dict(state=job['state'], error_code=job.get('error_code'), failure_reason=reason, seconds=round(seconds, 1), business_context=bool(context))
    if artifact:
        claims = artifact['claims']
        row.update(model=artifact['model'], sql_calls=artifact['sql_calls'],
                   domains=[dict(key=d['key'], name=d['name'], parent_key=d['parent_key'], tables=d['tables'], confidence=d['confidence']) for d in claims['domains']],
                   concepts=[dict(table=logical(kind, c['table']), name=c['name'], domain_key=c['domain_key']) for c in claims['concepts']],
                   metrics=[dict(table=logical(kind, m['table']), name=m['name'], aggregation=m['aggregation'], column=logical(kind, m['table'], m['column']) if m['column'] else None) for m in claims['metrics']],
                   uncertainties=claims['uncertainties'], counts={name: len(claims[name]) for name in ('concepts', 'relations', 'metrics', 'uncertainties')},
                   partition=partition(claims, kind), relations=relations(claims, kind, artifact['relation_evidence']),
                   model_overflow={key: len(items) for key, items in artifact['document']['migration'].get('model_overflow', {}).items()})
    return row


def summarize(rows):
    done = [row for row in rows if row['state'] == 'complete']
    mean = lambda values: round(statistics.mean(values), 3) if values else None
    proofs = [item for row in done for item in row['relations']]
    parts = [row['partition'] for row in done]
    tokens = [row['model']['output_tokens'] for row in done if row['model'].get('output_tokens') is not None]
    return dict(runs=len(rows), complete=len(done), failed=len(rows) - len(done), failure_codes=dict(Counter(row['error_code'] for row in rows if row['error_code'])),
                failure_reasons=dict(Counter(row['failure_reason'] for row in rows if row.get('failure_reason'))),
                partition_matches_reference=sum(part['matches_reference'] for part in parts),
                mean_pairwise_precision=mean([part['precision'] for part in parts if part['precision'] is not None]),
                mean_pairwise_recall=mean([part['recall'] for part in parts if part['recall'] is not None]),
                cluster_counts=dict(Counter(str(len(part['clusters'])) + ' domains' for part in parts)),
                distinct_partitions=len({json.dumps(part['clusters'], ensure_ascii=False) for part in parts}),
                relations=dict(proposed=len(proofs), by_reference=dict(Counter(item['reference'] for item in proofs)), by_evidence=dict(Counter(str(item['validation']) for item in proofs))),
                concepts_per_run=mean([row['counts']['concepts'] for row in done]), metrics_per_run=mean([row['counts']['metrics'] for row in done]),
                runs_cut_by_limits=sum(bool(row['model_overflow']) for row in done),
                cut_items={key: sum(row['model_overflow'].get(key, 0) for row in done) for key in sorted({key for row in done for key in row['model_overflow']})},
                seconds=dict(mean=mean([row['seconds'] for row in rows]), max=max((row['seconds'] for row in rows), default=None)),
                completion_tokens=dict(mean=mean(tokens), max=max(tokens, default=None)))


def compact(report):
    """Leave out per-run detail the summaries already count, so a committed record stays readable."""
    report = copy.deepcopy(report)
    for group in report['groups']:
        for row in group['runs']:
            for key in ('concepts', 'metrics'): row.pop(key, None)
            if len(row.get('uncertainties', [])) > 3: row['uncertainties'] = row['uncertainties'][:3] + ['… %d more' % (len(row['uncertainties']) - 3)]
    report['detail'] = 'compacted: per-run concept and metric lists omitted (the summaries count them); uncertainties cut to three'
    return report


class DisposableMySQL:
    """The synthetic schema in a throwaway database, reached only through a SELECT-only account."""
    def __init__(self):
        if not os.getenv('P0_MYSQL_TEST_PORT') or os.getenv('P0_MYSQL_TEST_ALLOW_CREATE') != '1' or not os.getenv('P0_MYSQL_TEST_PASSWORD'):
            raise SystemExit('MySQL mode needs a disposable local instance: P0_MYSQL_TEST_PORT, P0_MYSQL_TEST_ALLOW_CREATE=1 and P0_MYSQL_TEST_PASSWORD')
        import pymysql
        suffix = uuid4().hex[:10]; self.database, self.user = 'semantic_' + suffix, 'semantic_reader_' + suffix
        self.admin = pymysql.connect(host='127.0.0.1', port=int(os.environ['P0_MYSQL_TEST_PORT']), user='root', password=os.environ['P0_MYSQL_TEST_PASSWORD'], autocommit=True)
        try:
            with self.admin.cursor() as cursor:
                cursor.execute(f'CREATE DATABASE {self.database}')
                cursor.execute(f"CREATE USER '{self.user}'@'%' IDENTIFIED BY 'semantic-synthetic-reader'")
                cursor.execute(f"GRANT SELECT ON {self.database}.* TO '{self.user}'@'%'")
                cursor.execute(f'USE {self.database}')
                for statement in fixture.ddl(): cursor.execute(statement)
                for table, rows in fixture.rows().items():
                    columns = fixture.COLUMNS[table]
                    cursor.executemany(f'INSERT INTO {table} ({",".join(columns)}) VALUES ({",".join(["%s"] * len(columns))})', rows)
        except Exception:
            self.close(); raise
        self.info = dict(source_id=SOURCES['mysql'], db=self.database, host='127.0.0.1', port=int(os.environ['P0_MYSQL_TEST_PORT']), user=self.user, pwd='semantic-synthetic-reader')

    def close(self):
        try:
            with self.admin.cursor() as cursor:
                cursor.execute(f'DROP DATABASE IF EXISTS {self.database}')
                cursor.execute(f"DROP USER IF EXISTS '{self.user}'@'%'")
        finally:
            self.admin.close()


CLAIM_FIELDS = dict(domains='key name definition parent_key tables', concepts='key name definition domain_key table columns',
                    relations='left_table left_columns right_table right_columns description',
                    metrics='name table column aggregation unit time_definition description', uncertainties='')
CLAIM_LIMITS = dict(domains=16, concepts=64, relations=4, metrics=16, uncertainties=32)


def diagnose(value):
    """Field-level view of a rejected answer: which sections overflowed, which fields were missing or unexpected."""
    if not isinstance(value, dict): return 'answer is not a JSON object'
    notes = []
    if set(value) != set(CLAIM_FIELDS): notes.append('top-level keys %s' % sorted(map(str, value)))
    for section, limit in CLAIM_LIMITS.items():
        items = value.get(section)
        if not isinstance(items, list): continue
        if len(items) > limit: notes.append('%s %d > %d' % (section, len(items), limit))
        expected = set(CLAIM_FIELDS[section].split()) | {'rationale', 'confidence'}
        shapes = Counter((tuple(sorted(expected - set(item))), tuple(sorted(set(item) - expected))) for item in items if isinstance(item, dict) and set(item) != expected)
        notes += ['%s x%d missing %s extra %s' % (section, count, list(missing), list(extra)) for (missing, extra), count in shapes.items()]
        if section == 'uncertainties':
            bad = sum(not isinstance(item, str) or not item.strip() for item in items)
            if bad: notes.append('uncertainties not all non-empty strings x%d' % bad)
    return '; '.join(notes) or 'no field-level difference found'


def infer(registry, kind, source, key, context, encoded, infos, env):
    """One real run through the product code path; records which contract rule rejected an answer, and how."""
    from ontology.semantic import workflow
    from server.auth import Principal
    began, reasons, validate = time.monotonic(), [], workflow.validate_claims
    def recording(value, catalog, *rest):
        try: return validate(value, catalog, *rest)  # same signature as the real validator, including its note collector
        except ServiceError as error:
            reasons.append(error.message + ': ' + diagnose(value)); raise
    request = dict(workbook_base64=encoded) if kind == 'excel' else {}
    with patch.dict(os.environ, env), patch.object(workflow, 'validate_claims', recording):
        job = workflow.run(registry, 'default', Principal('real-model-evaluation', frozenset({source}), True), infos, source, key, kind, business_context=context, **request)
    return job, time.monotonic() - began, reasons[0] if reasons else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--excel-runs', type=int, default=5, help='workbook-only runs with no business context')
    parser.add_argument('--excel-context-runs', type=int, default=0, help='workbook runs that also receive the business context')
    parser.add_argument('--mysql-runs', type=int, default=0, help='disposable MySQL runs with no business context')
    parser.add_argument('--mysql-context-runs', type=int, default=0)
    parser.add_argument('--compact', action='store_true', help='omit per-run concept and metric lists from the written report')
    args = parser.parse_args()
    from ontology.registry import Registry
    from ontology.semantic import model
    provider, model_id = model.provider(), model.configuration()  # fails closed before any request
    heat = model.temperature()
    planned = [mode for mode in [('excel', '', args.excel_runs), ('excel', CONTEXT, args.excel_context_runs),
                                 ('mysql', '', args.mysql_runs), ('mysql', CONTEXT, args.mysql_context_runs)] if mode[2] > 0]
    output = Path(args.output); output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(recorded_at=datetime.now(timezone.utc).isoformat(), scope='real_model_synthetic_domain_inference',
                  provider=provider, configured_model_id=model_id, prompt_version=model.PROMPT_VERSION, temperature=heat,
                  endpoint_host=urlsplit(os.getenv('ONTOLOGY_SEMANTIC_BASE_URL', '')).hostname, python=platform.python_version(),
                  fixture='tests/semantic_fixtures.py: eight synthetic retail tables; the reference grouping is one defensible answer, not the only one',
                  reference_partition={domain: [fixture.LABELS[name] for name in fixture.NAMES if fixture.DOMAINS[name] == domain] for domain in dict.fromkeys(fixture.DOMAINS.values())},
                  reference_relations=['%s.%s -> %s.%s' % relation for relation in sorted(fixture.RELATIONS)],
                  planned={kind + ('+context' if context else ''): count for kind, context, count in planned}, groups=[],
                  candidate_only=None, active_release=None, online_rollout_percent=0,
                  limitations=['Synthetic data with obvious table and header names; says nothing about real business schemas.',
                               'A few runs per mode at temperature 0; thinking models are not deterministic across identical requests.',
                               'Pairwise agreement measures the grouping only, not domain names, definitions or concept quality.',
                               'Fixture responses in the automated tests are separate evidence and are not counted here.'])
    def save():
        report['served_models'] = sorted({row['model'].get('served_model') for group in report['groups'] for row in group['runs'] if row.get('model') and row['model'].get('served_model')})
        output.write_text(json.dumps(compact(report) if args.compact else report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    save()
    encoded, database = fixture.workbook_base64(), None
    with tempfile.TemporaryDirectory() as directory:
        registry = Registry(Path(directory) / 'registry.sqlite3')
        try:
            if any(kind == 'mysql' for kind, _, _ in planned): database = DisposableMySQL()
            for kind, context, count in planned:
                source = SOURCES[kind]
                env = dict(ONTOLOGY_REGISTRY_PATH=str(Path(directory) / 'registry.sqlite3'), ONTOLOGY_REGISTRY_NAMESPACE='default',
                           ONTOLOGY_SEMANTIC_ENABLED='true', ONTOLOGY_QUERY_SOURCES='[]', ONTOLOGY_PLANNER_SOURCES='[]', ONTOLOGY_PLANNER_ROLLOUT_PERCENT='0',
                           ONTOLOGY_SEMANTIC_SOURCES=json.dumps([source]), ONTOLOGY_SEMANTIC_EXCEL_SOURCES=json.dumps([source] if kind == 'excel' else []),
                           ONTOLOGY_DISCOVERY_ENABLED='true', ONTOLOGY_DISCOVERY_POLICY=json.dumps(fixture.discovery_policy(SOURCES['mysql'])))
                infos = {} if kind == 'excel' else {source: database.info}
                rows = []
                for index in range(count):
                    job, seconds, reason = infer(registry, kind, source, '%s-%d-%s' % (kind, index, uuid4().hex[:8]), context, encoded, infos, env)
                    rows.append(observe(job, kind, context, seconds, reason))
                    print('%s%s run %d/%d: %s %s' % (kind, '+context' if context else '', index + 1, count, rows[-1]['state'], reason or rows[-1]['error_code'] or ''), flush=True)
                report['groups'].append(dict(input_kind=kind, business_context=context, summary=summarize(rows), runs=rows))
                save()
        finally:
            if database is not None: database.close()
            report['active_release'] = registry.active('default')['release_id']
            report['candidate_only'] = report['active_release'] is None
            save()
    for group in report['groups']:
        summary = group['summary']
        print('%s%s: %d/%d complete, %d match the reference grouping, mean pairwise precision %s recall %s, mean %.1fs' % (
            group['input_kind'], '+context' if group['business_context'] else '', summary['complete'], summary['runs'], summary['partition_matches_reference'],
            summary['mean_pairwise_precision'], summary['mean_pairwise_recall'], summary['seconds']['mean'] or 0))
    print('wrote', output)
    return 0 if all(group['summary']['complete'] == group['summary']['runs'] for group in report['groups']) else 1


if __name__ == '__main__': raise SystemExit(main())
