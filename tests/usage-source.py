#!/usr/bin/env python3
"""Synthetic source-reader boundaries; never repair or use private log fixtures."""
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/usage-report/scripts'))
import usage_store as store
import usage_report as report

SID = '11111111-1111-4111-8111-111111111111'


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.logs = self.root / 'logs'
        self.logs.mkdir()
        self.path = self.logs / (SID + '.jsonl')
        self.ts = store.now().isoformat()
        self.cfg = dict(device='test', state=str(self.root / 'state'),
                        worktree=str(self.root / 'data'), projects={},
                        roots=[dict(tool='Claude', path=str(self.logs))])

    def tearDown(self):
        self.tmp.cleanup()

    def assistant(self, ident='one', amount=100):
        return dict(type='assistant', sessionId=SID, timestamp=self.ts,
                    requestId=ident, message=dict(id=ident, model='test',
                    usage=dict(input_tokens=amount, output_tokens=5),
                    content=[dict(type='tool_use', id=ident, name='Read', input={})]))

    def auxiliary(self):
        return dict(type='cost-state', sessionId=SID, totalCostUSD=1.25,
                    totalAPIDuration=2, totalAPIDurationWithoutRetries=2,
                    totalToolDuration=3, totalLinesAdded=4, totalLinesRemoved=5,
                    totalDuration=6, startTime=1700000000000)

    def write(self, tail, middle=False):
        data = json.dumps(self.assistant()).encode() + b'\n' + tail
        if middle:
            data += b'\n' + json.dumps(self.assistant('two', 200)).encode() + b'\n'
        self.path.write_bytes(data)
        return data

    def test_complete_record_without_newline_is_not_pending(self):
        self.path.write_text(json.dumps(self.assistant()))
        snapshot, quality = store.scan(self.cfg)
        self.assertEqual(len(snapshot['records']), 1)
        self.assertFalse(quality['issues'])

    def test_verified_auxiliary_truncation_keeps_usage_and_observations(self):
        for middle in (False, True):
            with self.subTest(middle=middle):
                raw = self.write(json.dumps(self.auxiliary()).encode()[:-1], middle)
                snapshot, quality = store.scan(self.cfg)
                self.assertTrue(store.publish(self.cfg, snapshot, quality))
                self.assertEqual(len(snapshot['records']), 2 if middle else 1)
                self.assertEqual(len([e for e in snapshot['events'] if e['kind'] == 'call']), 2 if middle else 1)
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertIn('source_auxiliary_truncated', [i['code'] for i in quality['issues']])
                _, cached = store.scan(self.cfg)
                self.assertIn('source_auxiliary_truncated', [i['code'] for i in cached['issues']])

    def test_invalid_auxiliary_shapes_still_block(self):
        base = self.auxiliary()
        variants = []
        for changes in ({'usage': {'input_tokens': 999}}, {'type': 'assistant'},
                        {'sessionId': '22222222-2222-4222-8222-222222222222'},
                        {'totalCostUSD': float('nan')}, {'totalDuration': True},
                        {'totalLinesAdded': -1}, {'totalCostUSD': '1.25'}):
            variants.append(json.dumps(dict(base, **changes)).encode()[:-1])
        variants += [b'{"type":"cost-state"', json.dumps(base).encode()[:-2],
                     json.dumps(base).encode()[:-1] + b',"type":"cost-state"',
                     b'\0' * 20, b'{"message":"cost-state"', b'\xff', b'[]']
        for tail in variants:
            with self.subTest(tail=tail[:50]):
                self.write(tail)
                snapshot, quality = store.scan(self.cfg)
                self.assertFalse(store.publish(self.cfg, snapshot, quality))

    def test_unknown_usage_tail_preserves_previous_observation_and_blocks(self):
        self.path.write_text(json.dumps(self.assistant()) + '\n')
        first, quality = store.scan(self.cfg)
        store.publish(self.cfg, first, quality)
        self.write(json.dumps(self.assistant('two', 200)).encode()[:-1])
        snapshot, quality = store.scan(self.cfg)
        self.assertFalse(store.publish(self.cfg, snapshot, quality))
        self.assertEqual(snapshot['records'], first['records'])
        self.assertEqual(snapshot['events'], first['events'])

    def test_auxiliary_notice_does_not_disable_decrease_guard(self):
        self.path.write_text(json.dumps(self.assistant()) + '\n')
        store.scan(self.cfg)
        self.path.write_text(json.dumps(self.assistant(amount=50)) + '\n' + json.dumps(self.auxiliary())[:-1])
        snapshot, quality = store.scan(self.cfg)
        self.assertFalse(store.publish(self.cfg, snapshot, quality))
        self.assertIn('source_regression', [i['code'] for i in quality['issues']])

    def test_reader_retries_partial_tail_that_writer_completes(self):
        source = importlib.import_module('usage_source')
        full = json.dumps(self.assistant()).encode()
        self.path.write_bytes(full[:-1])
        with patch.object(source.time, 'sleep', side_effect=lambda _: self.path.write_bytes(full)):
            result = source.read_source(self.path, 'Claude')
        self.assertFalse(result['warnings'])
        self.assertEqual(len(result['rows']), 1)

    def test_reader_retries_replacement_then_uses_new_identity(self):
        source = importlib.import_module('usage_source')
        self.path.write_text(json.dumps(self.assistant()))
        original = source.read_attempt
        calls = []
        def racing(path):
            result = original(path)
            if not calls:
                other = self.root / 'replacement'
                other.write_text(json.dumps(self.assistant('new', 200)))
                other.replace(path)
            calls.append(True)
            return result
        with patch.object(source, 'read_attempt', side_effect=racing):
            result = source.read_source(self.path, 'Claude')
        self.assertFalse(result['warnings'])
        self.assertEqual(result['rows'][0][1]['requestId'], 'new')

    def test_collect_and_observations_share_one_read(self):
        source = importlib.import_module('usage_source')
        self.path.write_text(json.dumps(self.assistant()))
        with patch.object(source, 'read_attempt', wraps=source.read_attempt) as reader:
            snapshot, quality = store.scan(self.cfg)
        self.assertFalse(quality['issues'])
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(len(snapshot['records']), 1)
        self.assertEqual(len(snapshot['events']), 1)

    def test_persistent_read_race_is_bounded_and_preserves_prior_observations(self):
        source = importlib.import_module('usage_source')
        self.path.write_text(json.dumps(self.assistant()))
        previous, _ = store.scan(self.cfg)
        self.path.write_text(json.dumps(self.assistant('new', 200)))
        with patch.object(source, 'read_attempt', side_effect=OSError('writer race')) as reader, \
                patch.object(source.time, 'sleep'):
            current, quality = store.scan(self.cfg)
        self.assertEqual(reader.call_count, 9)  # Three bounded reads per extraction attempt.
        self.assertEqual(current['records'], previous['records'])
        self.assertEqual(current['events'], previous['events'])
        self.assertTrue(store.blocking_collection_issues(quality['issues']))


if __name__ == '__main__':
    unittest.main()
