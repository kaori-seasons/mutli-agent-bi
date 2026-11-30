"""The synthetic schema behind real-model checks must stay internally consistent, or the evidence drawn from it is void."""
import json
import os
import re
import unittest
from unittest.mock import patch

from ontology.discovery.policy import load_policy, sensitive
from ontology.semantic import excel
from tests import semantic_fixtures as fixture


class SemanticFixtureTests(unittest.TestCase):
    def test_workbook_sheets_headers_and_cell_types_match_the_logical_schema(self):
        catalog, profiles, values, _ = excel.read(fixture.workbook_base64())
        self.assertEqual([t['name'] for t in catalog['tables']], ['sheet_%d' % index for index in range(1, 9)])
        for index, table in enumerate(catalog['tables']):
            logical = fixture.NAMES[index]
            self.assertEqual((table['label'], [c['label'] for c in table['columns']]), (fixture.LABELS[logical], fixture.HEADERS[logical]))
            self.assertEqual([c['name'] for c in table['columns']], ['c%d' % n for n in range(1, len(fixture.COLUMNS[logical]) + 1)])
        ordered = next(c for c in catalog['tables'][0]['columns'] if c['label'] == '下单日期')
        amount = next(c for c in catalog['tables'][0]['columns'] if c['label'] == '订单金额')
        self.assertEqual((ordered['dtype'], amount['dtype']), ('datetime', 'number'))
        self.assertEqual((len(values['sheet_1']), profiles[0]['rows']), (120, 120))

    def test_ddl_declares_the_same_columns_and_only_real_reference_foreign_keys(self):
        for statement, table in zip(fixture.ddl(), fixture.TABLES):
            declared = re.findall(r'^\s{2}([a-z_]+)\s+(?:VARCHAR|DATE|INT|DECIMAL)', statement, re.M)
            self.assertEqual(declared, fixture.COLUMNS[table['name']])
            self.assertIn("COMMENT='" + table['comment'].replace("'", "''") + "'", statement)
        declared = {(table, column) for statement in fixture.ddl() for table, column in re.findall(r'REFERENCES (\w+) \((\w+)\)', statement)}
        self.assertLessEqual(declared, {(right, column) for _, _, right, column in fixture.RELATIONS})

    def test_rows_honour_every_reference_relation_except_the_planted_orphan(self):
        data = fixture.rows()
        for left, left_column, right, right_column in sorted(fixture.RELATIONS):
            targets = {row[fixture.COLUMNS[right].index(right_column)] for row in data[right]}
            orphans = [row for row in data[left] if row[fixture.COLUMNS[left].index(left_column)] not in targets]
            planted = (left, left_column) == (fixture.ORPHAN[0], fixture.ORPHAN[2])
            self.assertEqual(orphans, [row for row in data[left] if row[0] == fixture.ORPHAN[1]] if planted else [])


class SemanticFixturePolicyTests(unittest.TestCase):
    def test_discovery_policy_is_accepted_by_the_real_policy_loader_and_hides_names_of_people(self):
        with patch.dict(os.environ, ONTOLOGY_DISCOVERY_ENABLED='true', ONTOLOGY_DISCOVERY_POLICY=json.dumps(fixture.discovery_policy('synthetic-mysql'))):
            policy = load_policy('synthetic-mysql')
        self.assertEqual(sorted(policy['tables']), sorted(fixture.NAMES))  # all eight tables fit the per-source limit
        hidden = {(table, column) for table in policy['tables'] for column in policy['tables'][table]['columns'] if sensitive(policy, table, column)}
        self.assertEqual(hidden, {('customers', 'customer_name'), ('suppliers', 'contact_name')})


if __name__ == '__main__': unittest.main()
